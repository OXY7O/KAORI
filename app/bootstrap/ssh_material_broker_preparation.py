"""Read-only exact broker deployment intent before a fresh measurement.

A protected deployment caller owns the canonical transaction and supplies only
the public enrollment key. This is not an installation, token, material read,
grant, source admission, or authorization to run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.bootstrap.ssh_material_broker import material_broker_install_fingerprint
from app.extensions.db import db
from app.infrastructure_automation.credential_evidence import (
    _qualify_credential_evidence_selection,
    resolve_source_only_credential_evidence,
)
from app.infrastructure_automation.remote_credential_transition import _review_member
from app.infrastructure_automation.remote_preflight_facts import _qualified_targets
from app.infrastructure_automation.remote_runtime_preparation import (
    _AcknowledgementScope,
    _qualified_transaction,
    _read_current_ledger,
)
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy
from app.models.secrets_pki import SecretProviderRepresentation
from app.secrets_pki.native_credential_reader import NativeCredentialSelection, _paths


@dataclass(frozen=True, slots=True)
class MaterialBrokerInstallIntent:
    install_fingerprint: str
    public_key_sha256: str
    request_fingerprint: str
    acknowledgement_fingerprint: str
    member_fingerprints: tuple[str, ...]
    expires_at: datetime
    deployment_authorized: bool = field(default=False, init=False)
    execution_authorized: bool = field(default=False, init=False)


def prepare_material_broker_install(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    project: str,
    public_key: rsa.RSAPublicKey,
) -> MaterialBrokerInstallIntent | None:
    """Read the same exact disabled prerequisites twice under canonical locks."""
    try:
        if not _qualified_transaction() or not isinstance(public_key, rsa.RSAPublicKey):
            return None
        ack_scope: _AcknowledgementScope = {
            'connection_id': connection_id,
            'maker_id': maker_id,
            'checker_id': checker_id,
            'request_fingerprint': request_fingerprint,
        }

        def collect(now: datetime):
            current = _read_current_ledger(ack_scope, now=now)
            if current is None:
                return None
            scope, ledger = current
            targets = _qualified_targets(scope.targets)
            selection = None
            members = []
            evidence_refs = []
            policies = set()
            expires = ledger.expires_at
            for alias in sorted(targets):
                member = _review_member(
                    actor_id=maker_id,
                    checker_id=checker_id,
                    connection_id=connection_id,
                    member=targets[alias],
                    now=now,
                )
                if member is None:
                    return None
                for policy_id in (member.local_policy_id, member.remote_policy_id):
                    if policy_id in policies:
                        return None
                    policies.add(policy_id)
                policy = db.session.get(
                    ScopeAccessPolicy, member.remote_policy_id, populate_existing=True, with_for_update=True
                )
                target = db.session.get(
                    AutomationCredentialScopeTarget,
                    member.remote_policy_id,
                    populate_existing=True,
                    with_for_update=True,
                )
                if (
                    policy is None
                    or target is None
                    or policy.principal_user_id != maker_id
                    or policy.current_revision != member.remote_revision
                ):
                    return None
                typed = resolve_source_only_credential_evidence(policy, target, now=now, remote_candidate=True)
                issuer = _qualify_credential_evidence_selection(policy, target, now=now)
                representation = db.session.get(
                    SecretProviderRepresentation,
                    target.secret_representation_id,
                    populate_existing=True,
                    with_for_update=True,
                )
                if (
                    typed is None
                    or issuer is None
                    or representation is None
                    or representation.path_sha256 != issuer.selector.credential.path_sha256
                ):
                    return None
                selected = NativeCredentialSelection(issuer.selector, issuer.deployment, representation.path)
                _paths(selected)
                if selection is None:
                    selection = selected
                elif selection != selected:
                    return None
                expires = min(expires, member.expires_at, typed.expires_at, issuer.deployment.expires_at)
                members.append(member.fingerprint)
                evidence_refs.append(typed.evidence_ref)
            if selection is None or expires <= now:
                return None
            ack = ledger.acknowledgement.get('acknowledgement_fingerprint')
            if type(ack) is not str or re.fullmatch(r'[a-f0-9]{64}', ack) is None:
                return None
            intent = MaterialBrokerInstallIntent(
                material_broker_install_fingerprint(selection, project=project, public_key=public_key),
                sha256(
                    public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
                ).hexdigest(),
                request_fingerprint,
                ack,
                tuple(members),
                expires,
            )
            return current, selection, intent, tuple(evidence_refs)

        first = collect(datetime.now(UTC))
        if first is None:
            return None
        final = collect(datetime.now(UTC))
        if final is None or first != final or final[2].expires_at <= datetime.now(UTC):
            return None
        return final[2]
    except Exception:
        return None
