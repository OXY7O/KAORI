"""Protected worker-only material delivery from a committed use marker.

The independent owner must supply a fresh authenticated reader on every
check. The isolated worker holds its own scoped broker identity; neither
provider token nor SSH key crosses an application, result or audit transport.
No registered launch or production provider action.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap.remote_ssh_material_operator import MaterialReadPlan, MaterialUseReceipt, _encoded, _valid
from app.bootstrap.result_key_operator import ResultKeyContext, context_wire, valid_result_context
from app.bootstrap.ssh_material_broker import (
    acquire_material_broker_issuer,
    material_broker_plan,
    read_material_with_issuer,
)
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.ephemeral_ssh import SSHMaterialTarget
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    role_statement,
    verify_role_proof,
)


def _material_ref(context: ResultKeyContext, plan: MaterialReadPlan, receipt: MaterialUseReceipt) -> str:
    if (
        receipt.job_public_id != context.binding.job_public_id
        or receipt.expires_at != plan.expires_at
        or receipt.plan_fingerprint != sha256(_encoded(plan)).hexdigest()
    ):
        raise ValueError('Exact material-use receipt refused')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.material_use_authorization.v1',
                'context_sha256': sha256(context_wire(context)).hexdigest(),
                'plan_fingerprint': receipt.plan_fingerprint,
                'committed_use_fingerprint': receipt.fingerprint,
            }
        )
    ).hexdigest()


def authorize_material_read(
    p: PrincipalAppointment,
    key: Ed25519PrivateKey,
    context: ResultKeyContext,
    plan: MaterialReadPlan,
    receipt: MaterialUseReceipt,
    *,
    nonce: str,
    now: datetime,
) -> RoleProof | None:
    """Only the independently authenticated reviewer after committed marker readback."""
    try:
        if (
            key.public_key().public_bytes_raw() != p.reviewer_key
            or not valid_result_context(p, context, now=now)
            or not _valid(plan, context, now=now)
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='authorize-material-read',
            content_ref=_material_ref(context, plan, receipt),
            nonce=nonce,
            issued_at=now,
            expires_at=min(plan.expires_at, now + timedelta(seconds=60)),
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def collect_worker_material(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    plan: MaterialReadPlan,
    receipt: MaterialUseReceipt,
    *,
    expected_broker_public_sha256: str,
    current_authorization: Callable[[str], RoleProof | None],
    clock: Callable[[], datetime],
) -> tuple[SSHMaterialTarget, ...] | None:
    """Single attempt in an independently isolated worker, never in Flask/Celery.

    The callable is supplied by the protected deployment transport and must
    re-read the exact committed job/use marker; no self-asserted callback may
    be taken from a message or request. The broker issuer is self-retired
    with its child before the private key is returned in worker memory.
    """
    try:
        import os

        if os.geteuid() == 0 or os.getppid() != 1 or os.getpid() == 1:
            return None

        def current():
            now = clock()
            if not valid_result_context(p, context, now=now) or not _valid(plan, context, now=now):
                return False
            nonce = secrets.token_hex(32)
            proof = current_authorization(nonce)
            # The independent reviewer signs after receiving our nonce. Verify at
            # receipt time, not the earlier request time, and recheck both bounds.
            received_at = clock()
            return (
                received_at >= now
                and valid_result_context(p, context, now=received_at)
                and _valid(plan, context, now=received_at)
                and proof is not None
                and proof.nonce == nonce
                and verify_role_proof(
                    p,
                    proof.statement,
                    proof.signature,
                    role='reviewer',
                    operation='authorize-material-read',
                    content_ref=_material_ref(context, plan, receipt),
                    nonce=nonce,
                    now=received_at,
                )
            )

        if not current():
            return None
        native = plan.native
        if native.deployment.transit.cluster_id != p.cluster:
            return None
        broker = material_broker_plan(native, project=p.project)
        transport, issuer = acquire_material_broker_issuer(
            broker, cluster_id=p.cluster, expected_public_sha256=expected_broker_public_sha256
        )
        material = read_material_with_issuer(
            native,
            project=p.project,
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
