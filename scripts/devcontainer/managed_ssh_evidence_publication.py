"""Private managed publication cycle, independent attestation and exact readback.

No installed scheduler or web route. Protected caller must provide canonical
DB qualification, the existing independently held deployment signer,
network-disconnected append-only installer and exact six-draft readback.
The controller neither approves grants nor changes trust/execution.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import (
    canonical_statement,
    provider_credential_version_statement,
    verify_statement,
)
from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.secrets_pki.issuer_authority import credential_evidence_name, inspect_signed_authority
from scripts.devcontainer.credential_evidence_intake import PublicationSelection
from scripts.devcontainer.managed_ssh_evidence_attempt import verify_managed_attempt
from scripts.devcontainer.managed_ssh_evidence_ledger import claim
from scripts.devcontainer.managed_ssh_evidence_plan import (
    EvidenceRole,
    managed_evidence_plan,
    verify_managed_install_permit,
)
from scripts.devcontainer.managed_ssh_evidence_producer import _prepare_managed_proof
from scripts.devcontainer.managed_ssh_receipt_lineage import same_receipt_lineage


def _deny() -> SecretProviderError:
    return SecretProviderError('Managed SSH evidence publication is unavailable or held.')


def qualify_public_payload(original: PublicationSelection, payload: bytes, *, now: datetime) -> dict:
    """Independently verify the exact original canonical bytes before attestation."""
    try:
        if type(payload) is not bytes or not 0 < len(payload) <= 16384 or type(original) is not PublicationSelection:
            raise _deny()
        native = original.native
        value = json.loads(payload)
        issuer_signature = bytes.fromhex(value['issuer_signature'])
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(original.verification_key_hex))
        statement = provider_credential_version_statement(
            native.selector, issued_at=original.issued_at, expires_at=original.expires_at
        )
        if (
            statement is None
            or sha256(public.public_bytes_raw()).hexdigest() != native.deployment.transit.key_sha256
            or not verify_statement(
                statement,
                issued_at=original.issued_at,
                expires_at=original.expires_at,
                signature=issuer_signature,
                verification_key=public,
                now=now,
            )
        ):
            raise _deny()
        expected = dict(
            schema='kaori.secrets.typed_credential_evidence.v1',
            state='active',
            deployment_evidence_ref=native.deployment.evidence_ref,
            issuer_evidence_ref=original.issuer_evidence_ref,
            key_sha256=native.deployment.transit.key_sha256,
            statement_sha256=sha256(statement).hexdigest(),
            issuer_signature=issuer_signature.hex(),
            source_owner_id=native.deployment.source_owner_id,
            checker_id=native.deployment.checker_id,
            issued_at=original.issued_at.astimezone(UTC).isoformat(),
            expires_at=original.expires_at.astimezone(UTC).isoformat(),
        )
        if payload != canonical_statement(expected):
            raise _deny()
        return expected
    except Exception:
        raise _deny() from None


def run_managed_publication(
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
    directory: Path,
    qualify: Callable[[], PublicationSelection],
    publication_ready: Callable[[], bool],
    attest: Callable[[bytes], bytes],
    finalize: Callable[[bytes, bytes], tuple[str, bytes]],
    publish: Callable[[str, bytes, bytes, bytes], str],
    readback: Callable[[str], int],
    transport: KV2HTTPTransport,
    login: Callable[[EvidenceRole], str],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Consume once; only independently attested exact artifact and 6/6 succeeds."""
    lease = None
    try:
        last = clock()
        verify_args = dict(
            selection=original,
            project=project,
            connection_id=connection_id,
            source=source,
            image=image,
            sign_identity_sha256=identity_pins[0],
            inspect_identity_sha256=identity_pins[1],
        )
        attempt = verify_managed_attempt(raw_attempt, raw_install, pin, nonce=nonce, now=last, **verify_args)
        if attempt is None:
            raise _deny()
        plan = managed_evidence_plan(original, project=project, connection_id=connection_id, now=last)

        def current():
            nonlocal last
            now = clock()
            if now < last or not original.issued_at <= now < original.expires_at:
                raise _deny()
            install = verify_managed_install_permit(
                raw_install,
                pin,
                selection=original,
                plan=plan,
                source=source,
                image=image,
                sign_identity_sha256=identity_pins[0],
                inspect_identity_sha256=identity_pins[1],
                now=now,
            )
            fresh = qualify()
            if (
                install is None
                or install.evidence_ref != attempt.install_ref
                or type(fresh) is not PublicationSelection
                or fresh.native != original.native
                or fresh.cohort_ref != original.cohort_ref
                or fresh.issuer_evidence_ref != original.issuer_evidence_ref
                or not same_receipt_lineage(fresh, original)
                or fresh.verification_key_hex != original.verification_key_hex
                or fresh.expires_at < original.expires_at
            ):
                raise _deny()
            last = clock()
            if not now <= last < min(original.expires_at, install.expires_at):
                raise _deny()
            return last

        current()
        if publication_ready() is not True:
            raise _deny()
        lease = claim(directory, attempt, now=current())
        payload = _prepare_managed_proof(
            original=original,
            raw_attempt=raw_attempt,
            raw_install=raw_install,
            pin=pin,
            project=project,
            connection_id=connection_id,
            source=source,
            image=image,
            identity_pins=identity_pins,
            nonce=nonce,
            qualify=qualify,
            reservation_current=lambda ref: lease.current(ref, now=clock()),
            transport=transport,
            login=login,
            clock=clock,
        )
        value = qualify_public_payload(original, payload, now=current())
        lease.proof_prepared(sha256(payload).hexdigest(), now=current())
        signature = attest(payload)
        if type(signature) is not bytes or len(signature) != 64:
            raise _deny()
        artifact = canonical_statement(dict(payload=value, signature=signature.hex()))
        now = current()
        if inspect_signed_authority(artifact, pin, schema=value['schema'], now=now) is None:
            raise _deny()
        name, validated = finalize(payload, signature)
        if type(name) is not str or validated != artifact:
            raise _deny()
        stem = credential_evidence_name(original.native.selector).removesuffix('.json')
        match = re.fullmatch(re.escape(stem) + r'(?:-([0-9]{4}))?\.json', name)
        if not match or credential_evidence_name(original.native.selector, int(match.group(1) or '0')) != name:
            raise _deny()
        current()
        digest = sha256(artifact).hexdigest()
        if publish(name, artifact, payload, signature) != digest:
            raise _deny()
        current()
        count = readback(digest)
        current()
        lease.complete(digest, readback=count)
        return digest
    except Exception:
        if lease is not None:
            try:
                lease.failed()
            except Exception:
                pass
        raise _deny() from None
