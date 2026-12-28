"""Combined operation's protected native material delivery boundary.

Only the exact current v4 admission, start, replacement and material marker
may produce a reviewer-authorized fresh nonce. The underlying native broker
still enforces the fixed version and self-retires its temporary issuer/child.
No live caller, installer, new credential grant or task registration.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.bootstrap.ssh_material_broker import (
    acquire_material_broker_issuer,
    material_broker_plan,
    read_material_with_issuer,
)
from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.ephemeral_ssh import SSHMaterialTarget
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedWorkerStartEvidence,
)
from app.infrastructure_automation.remote_combined_technical_material import (
    CombinedMaterialPlan,
    CombinedMaterialUseReceipt,
    _receipt,
    _record,
    combined_material_plan_wire,
    current_combined_material_use,
    qualify_combined_material_plan,
)
from app.infrastructure_automation.remote_combined_technical_replacement import CombinedCredentialReplacementEvidence
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp

_HEX = re.compile(r'[a-f0-9]{64}')
_PROJECT = re.compile(r'kaori-dev-fresh-vscode-[a-f0-9]{16}')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedMaterialReadProof:
    statement: bytes
    signature: bytes


def _payload(
    *,
    binding,
    targets,
    plan,
    receipt,
    replacement,
    project,
    broker_public_sha256,
    nonce,
    issued_at: datetime,
    expires_at: datetime,
) -> dict:
    if (
        type(receipt) is not CombinedMaterialUseReceipt
        or not qualify_combined_material_plan(plan, binding=binding, targets=targets, proof=replacement, now=issued_at)
        or receipt != _receipt(_record(binding, plan), plan)
        or receipt.job_public_id != binding.job_public_id
        or receipt.plan_fingerprint != sha256(combined_material_plan_wire(plan)).hexdigest()
        or type(project) is not str
        or _PROJECT.fullmatch(project) is None
        or type(broker_public_sha256) is not str
        or _HEX.fullmatch(broker_public_sha256) is None
        or type(nonce) is not str
        or _HEX.fullmatch(nonce) is None
        or issued_at.utcoffset() != timedelta(0)
        or expires_at.utcoffset() != timedelta(0)
        or not timedelta(0) < expires_at - issued_at <= timedelta(seconds=60)
        or expires_at > receipt.expires_at
    ):
        raise ValueError('Combined technical material authorization refused')
    return {
        'schema': 'kaori.automation.combined_technical_material_read.v1',
        'purpose': 'combined_technical_material_read',
        'binding': binding.statement(),
        'start_fingerprint': receipt.start_fingerprint,
        'replacement_fingerprint': receipt.replacement_fingerprint,
        'material_use_fingerprint': receipt.fingerprint,
        'plan_fingerprint': receipt.plan_fingerprint,
        'project': project,
        'broker_public_sha256': broker_public_sha256,
        'provider_cluster': plan.native.deployment.transit.cluster_id,
        'nonce': nonce,
        'issued_at': issued_at.isoformat(),
        'expires_at': expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def authorize_combined_material_read(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    start: CombinedWorkerStartEvidence,
    reviewer_key: Ed25519PrivateKey,
    project: str,
    broker_public_sha256: str,
    nonce: str,
    now: datetime,
) -> CombinedMaterialReadProof | None:
    """Independent reviewer signs only the current committed combined-use marker."""
    try:
        authority = read_current()
        if (
            authority is None
            or type(authority.replacement_evidence) is not CombinedCredentialReplacementEvidence
            or reviewer_key.public_key().public_bytes_raw() != authority.evidence.checker_key
        ):
            return None
        current = current_combined_material_use(
            binding=binding, targets=targets, read_current=read_current, start=start, now=now
        )
        if current is None:
            return None
        plan, receipt = current
        body = _payload(
            binding=binding,
            targets=targets,
            plan=plan,
            receipt=receipt,
            replacement=authority.replacement_evidence,
            project=project,
            broker_public_sha256=broker_public_sha256,
            nonce=nonce,
            issued_at=now,
            expires_at=min(receipt.expires_at, now + timedelta(seconds=60)),
        )
        statement = canonical_statement(body)
        signature = reviewer_key.sign(statement)
        if read_current() != authority:
            return None
        return CombinedMaterialReadProof(statement, signature)
    except Exception:
        return None


def verify_combined_material_read_proof(
    proof: CombinedMaterialReadProof,
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    plan: CombinedMaterialPlan,
    receipt: CombinedMaterialUseReceipt,
    replacement: CombinedCredentialReplacementEvidence,
    reviewer_key: bytes,
    project: str,
    broker_public_sha256: str,
    nonce: str,
    now: datetime,
) -> bool:
    try:
        if (
            type(proof) is not CombinedMaterialReadProof
            or type(proof.statement) is not bytes
            or not 0 < len(proof.statement) <= 16384
            or type(proof.signature) is not bytes
            or len(proof.signature) != 64
            or type(reviewer_key) is not bytes
            or len(reviewer_key) != 32
            or not qualify_combined_material_plan(plan, binding=binding, targets=targets, proof=replacement, now=now)
        ):
            return False
        body = json.loads(proof.statement)
        if type(body) is not dict or canonical_statement(body) != proof.statement:
            return False
        issued, expires = _timestamp(body['issued_at']), _timestamp(body['expires_at'])
        expected = _payload(
            binding=binding,
            targets=targets,
            plan=plan,
            receipt=receipt,
            replacement=replacement,
            project=project,
            broker_public_sha256=broker_public_sha256,
            nonce=nonce,
            issued_at=issued,
            expires_at=expires,
        )
        return canonical_statement(expected) == proof.statement and verify_statement(
            proof.statement,
            issued_at=issued,
            expires_at=expires,
            signature=proof.signature,
            verification_key=Ed25519PublicKey.from_public_bytes(reviewer_key),
            now=now,
        )
    except Exception:
        return False


def collect_combined_worker_material(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    plan: CombinedMaterialPlan,
    receipt: CombinedMaterialUseReceipt,
    replacement: CombinedCredentialReplacementEvidence,
    reviewer_key: bytes,
    project: str,
    broker_public_sha256: str,
    current_authorization: Callable[[str], CombinedMaterialReadProof | None],
    clock: Callable[[], datetime],
) -> tuple[SSHMaterialTarget, ...] | None:
    """Private disposable worker; no application or result transport carries material.

    The caller must be the independently isolated and attested deployment
    worker, and each challenge must go through the protected current owner.
    Existing physical broker enrollment is not an operation-specific permit.
    """
    try:
        if os.geteuid() == 0 or os.getppid() != 1 or os.getpid() == 1:
            return None

        def current() -> bool:
            requested = clock()
            nonce = secrets.token_hex(32)
            proof = current_authorization(nonce)
            observed = clock()
            return (
                observed >= requested
                and proof is not None
                and verify_combined_material_read_proof(
                    proof,
                    binding=binding,
                    targets=targets,
                    plan=plan,
                    receipt=receipt,
                    replacement=replacement,
                    reviewer_key=reviewer_key,
                    project=project,
                    broker_public_sha256=broker_public_sha256,
                    nonce=nonce,
                    now=observed,
                )
            )

        if not current():
            return None
        native = plan.native
        broker = material_broker_plan(native, project=project)
        transport, issuer = acquire_material_broker_issuer(
            broker, cluster_id=native.deployment.transit.cluster_id, expected_public_sha256=broker_public_sha256
        )
        material = read_material_with_issuer(
            native,
            project=project,
            transport=transport,
            issuer_token=issuer,
            deadline=plan.expires_at,
            authority_current=current,
        )
        if not current():
            return None
        return tuple(
            SSHMaterialTarget(h.alias, h.address, h.port, h.public_key, h.host_key_digest, material) for h in plan.hosts
        )
    except Exception:
        return None
