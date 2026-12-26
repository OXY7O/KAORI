"""Source-only first-cluster registration transaction (#4801).

No route, worker, trust resolver, or provider transport calls this candidate.
The future independently controlled adapter must qualify the exact origin,
CA, read-only credential, signer and three-node API observation before calling.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.extensions.db import db
from app.infrastructure_automation.kubernetes.provision_admission_readback import (
    _read_bound_plan_inventory,
    read_claim_bound_api_identity,
)
from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding
from app.infrastructure_automation.kubernetes.provision_launch_claim import _lock_committed_provision_claim
from app.infrastructure_automation.kubernetes.provision_launch_coordinator import (
    CommittedProvisionEvidence,
    _current_provision_launch_binding,
)
from app.infrastructure_automation.kubernetes.provision_source import ProvisionSourceCandidate
from app.infrastructure_automation.kubernetes.verification import ExpectedPilotNode, verify_preregistration_identity
from app.infrastructure_automation.kubernetes.verification_evidence import (
    stage_preregistration_consumption_audit,
)
from app.infrastructure_automation.kubernetes.verification_target import canonical_pilot_target
from app.kubernetes.cluster.service import _stage_cluster_registration, parse_kubeconfig

_HEX = re.compile(r'[a-f0-9]{64}')
_NONPRODUCTION = frozenset({'development', 'testing', 'laboratory', 'sandbox'})


@dataclass(frozen=True, slots=True, repr=False)
class PreregistrationAuthority:
    """Exact data supplied by a separately qualified, not-yet-wired trust adapter."""

    identity: tuple[tuple[str, str], ...]
    verification_key: bytes
    name: str
    environment: str
    origin: str
    kubeconfig: str


@dataclass(frozen=True, slots=True, repr=False)
class PreregistrationObservation:
    """An independent read-only observation, not a Runner result or a permit."""

    authority: PreregistrationAuthority
    statement: bytes
    signature: bytes
    nodes: tuple[ExpectedPilotNode, ...]
    node_identity_fingerprint: str
    observed_at: datetime


class _RegistrationDenied(ValueError):
    """Rollback before returning a sanitized denial."""


def _identity(authority: PreregistrationAuthority) -> dict[str, str]:
    if type(authority) is not PreregistrationAuthority or type(authority.identity) is not tuple:
        raise _RegistrationDenied
    identity = dict(authority.identity)
    if len(authority.identity) != 5 or set(identity) != {'runtime', 'origin', 'ca', 'namespace', 'credential'}:
        raise _RegistrationDenied
    return identity


def _matches_observation(observation: PreregistrationObservation, now: datetime) -> bool:
    if type(observation) is not PreregistrationObservation:
        return False
    authority = observation.authority
    if (
        type(authority) is not PreregistrationAuthority
        or type(authority.name) is not str
        or not 0 < len(authority.name.strip()) <= 100
        or type(authority.environment) is not str
        or authority.environment not in _NONPRODUCTION
        or type(authority.origin) is not str
        or type(authority.kubeconfig) is not str
        or not 0 < len(authority.kubeconfig) <= 65536
        or type(authority.verification_key) is not bytes
        or len(authority.verification_key) != 32
        or type(observation.observed_at) is not datetime
        or observation.observed_at.tzinfo is not UTC
        or not timedelta(0) <= now - observation.observed_at <= timedelta(minutes=2)
        or type(observation.nodes) is not tuple
        or len(observation.nodes) != 3
        or any(type(node) is not ExpectedPilotNode for node in observation.nodes)
        or type(observation.node_identity_fingerprint) is not str
        or _HEX.fullmatch(observation.node_identity_fingerprint) is None
    ):
        return False
    origin = urlsplit(authority.origin)
    return (
        origin.scheme == 'https'
        and bool(origin.hostname)
        and origin.username is None
        and origin.password is None
        and not origin.query
        and not origin.fragment
        and origin.path in ('', '/')
        and parse_kubeconfig(authority.kubeconfig)['server'] == authority.origin
    )


def _commit_verified_registration(
    *,
    evidence: CommittedProvisionEvidence,
    task_id: str,
    provision_source: ProvisionSourceCandidate,
    observation: PreregistrationObservation,
    read_locked_authority: Callable[[ProvisionLaunchBinding], PreregistrationAuthority | None],
) -> str | None:
    """Commit canonical rows and one receipt, without provider I/O or Run completion.

    The injected adapter is deliberately unresolved: it must independently
    requalify the signer, origin, CA and exact read-only kubeconfig under its
    authority locks, not echo the observation or accept broker/Runner scope.
    It must not write, commit, or open transport. Only an independently
    reviewed adapter may ever wire this private candidate. A matching receipt
    and result are not execution permission or proof of full cluster health.
    """
    session = db.session()
    if (
        type(evidence) is not CommittedProvisionEvidence
        or evidence.execution_authorized is not False
        or session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or session.get_bind().dialect.name != 'postgresql'
    ):
        return None
    try:
        if not _matches_observation(observation, datetime.now(UTC)):
            return None
        authority = observation.authority
        identity = _identity(authority)
        verification_key = Ed25519PublicKey.from_public_bytes(authority.verification_key)
        receipt = read_claim_bound_api_identity(
            evidence,
            task_id=task_id,
            statement=observation.statement,
            signature=observation.signature,
            verification_key=verification_key,
            independently_resolved_identity=identity,
        )
        if receipt is None:
            return None
        binding = evidence.binding
        with session.begin() as transaction:
            session.execute(text("SET LOCAL lock_timeout = '1s'"))
            session.execute(text("SET LOCAL statement_timeout = '2s'"))
            if session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed':
                raise _RegistrationDenied
            current = _current_provision_launch_binding(
                run_public_id=binding.run_public_id,
                task_id=task_id,
                worker_fingerprint=binding.worker_fingerprint,
                provision_source=provision_source,
            )
            if current != (binding, evidence.grant.grant.approved_by):
                raise _RegistrationDenied
            inventory = _read_bound_plan_inventory(binding, now=datetime.now(UTC))
            if inventory is None or inventory.nodes != observation.nodes:
                raise _RegistrationDenied
            if not _lock_committed_provision_claim(
                claim=evidence.claim,
                current=binding,
                task_id=task_id,
                expected_grant=evidence.grant,
            ):
                raise _RegistrationDenied
            current_authority = read_locked_authority(binding)
            if (
                type(current_authority) is not PreregistrationAuthority
                or current_authority != authority
                or session.get_transaction() is not transaction
                or session.new
                or session.dirty
                or session.deleted
            ):
                raise _RegistrationDenied
            scope = {
                **identity,
                'plan': binding.plan_fingerprint,
                'run': binding.run_public_id,
                'claim': evidence.claim.fingerprint,
            }

            def receipt_current() -> bool:
                now = datetime.now(UTC)
                return (
                    _matches_observation(observation, now)
                    and verify_preregistration_identity(
                        observation.statement,
                        signature=observation.signature,
                        verification_key=verification_key,
                        current=scope,
                        now=now,
                    )
                    == receipt
                    and now < evidence.grant.grant.expires_at
                )

            if not receipt_current():
                raise _RegistrationDenied
            cluster = _stage_cluster_registration(
                name=authority.name,
                environment=authority.environment,
                kubeconfig=authority.kubeconfig,
                kube_verify_ssl=True,
                kube_allow_weak_tls=False,
            )
            session.flush()
            if canonical_pilot_target(cluster.kubernetes_connection, cluster_id=cluster.id) is None:
                raise _RegistrationDenied
            cluster_id = cluster.id
            stage_preregistration_consumption_audit(
                run_public_id=binding.run_public_id,
                actor_id=evidence.grant.grant.approved_by,
                receipt_fingerprint=receipt,
                cluster_id=cluster_id,
            )
            if not receipt_current() or not _lock_committed_provision_claim(
                claim=evidence.claim,
                current=binding,
                task_id=task_id,
                expected_grant=evidence.grant,
            ):
                raise _RegistrationDenied
        return cluster_id
    except (SQLAlchemyError, TypeError, ValueError, RuntimeError):
        return None
