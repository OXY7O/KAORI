"""Private managed proof orchestration, without an installed controller caller.

Only an independently authorized controller may supply the protected permit,
current reserved attempt, canonical rollback-only DB selection reader and
separate role-specific login adapters. No grant, trust or execution approval.
The result is the original canonical public payload awaiting independent
attestation, not an installed artifact.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.secrets_pki.credential_evidence_publication import _prepare_exact_openbao_transit
from scripts.devcontainer.credential_evidence_intake import PublicationSelection
from scripts.devcontainer.managed_ssh_evidence_attempt import verify_managed_attempt
from scripts.devcontainer.managed_ssh_evidence_failure_context import mark_stage, preserve_success_stage
from scripts.devcontainer.managed_ssh_evidence_leases import _with_managed_evidence_children
from scripts.devcontainer.managed_ssh_evidence_plan import EvidenceRole, managed_evidence_plan
from scripts.devcontainer.managed_ssh_receipt_lineage import same_receipt_lineage


def _deny() -> SecretProviderError:
    return SecretProviderError('Managed SSH evidence preparation is unavailable or unqualified.')


def _prepare_managed_proof(
    *,
    original: PublicationSelection,
    raw_attempt: bytes,
    raw_install: bytes,
    pin: bytes,
    project: str,
    connection_id: int,
    source: str,
    image: str,
    identity_pins: tuple[str, str],
    nonce: str,
    qualify: Callable[[], PublicationSelection],
    reservation_current: Callable[[str], bool],
    transport: KV2HTTPTransport,
    login: Callable[[EvidenceRole], str],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    isolated_currentness: bool = False,
) -> bytes:
    try:
        last = clock()

        def verified(now):
            return verify_managed_attempt(
                raw_attempt,
                raw_install,
                pin,
                selection=original,
                project=project,
                connection_id=connection_id,
                source=source,
                image=image,
                sign_identity_sha256=identity_pins[0],
                inspect_identity_sha256=identity_pins[1],
                nonce=nonce,
                now=now,
            )

        mark_stage('attempt')
        attempt = verified(last)
        if attempt is None:
            raise _deny()
        mark_stage('plan')
        plan = managed_evidence_plan(original, project=project, connection_id=connection_id, now=last)

        @preserve_success_stage
        def current():
            nonlocal last
            mark_stage('attempt-current')
            now = clock()
            if now < last or verified(now) != attempt or reservation_current(attempt.evidence_ref) is not True:
                raise _deny()
            mark_stage('workspace-current')
            fresh = qualify()
            if (
                type(fresh) is not PublicationSelection
                or fresh.native != original.native
                or fresh.cohort_ref != original.cohort_ref
                or fresh.issuer_evidence_ref != original.issuer_evidence_ref
                or not same_receipt_lineage(fresh, original)
                or fresh.verification_key_hex != original.verification_key_hex
                or fresh.expires_at < original.expires_at
            ):
                raise _deny()
            mark_stage('attempt-current')
            observed = clock()
            if not now <= observed < attempt.expires_at or reservation_current(attempt.evidence_ref) is not True:
                raise _deny()
            last = observed
            return True

        def produce(sign_token, inspect_token, lease_current):
            selected = original.native
            return _prepare_exact_openbao_transit(
                selected.selector,
                deployment=selected.deployment,
                token=sign_token,
                inspection_token=inspect_token,
                credential_path=selected.path,
                issued_at=original.issued_at,
                expires_at=original.expires_at,
                clock=clock,
                managed_selection=original,
                managed_attempt=attempt,
                managed_project=project,
                managed_connection_id=connection_id,
                operation_current=lease_current,
                isolated_currentness=isolated_currentness,
            )

        current()
        payload = _with_managed_evidence_children(
            transport=transport,
            plan=plan,
            cluster=original.native.deployment.transit.cluster_id,
            deadline=attempt.expires_at,
            authority_current=current,
            login=login,
            produce=produce,
            clock=clock,
        )
        current()
        return payload
    except Exception:
        raise _deny() from None
