"""Pure exact signed attempt verifier, separate from installation.

No replay store, token acquisition, provider operation or publication. The
protected controller must independently re-read and reserve the nonce against
the committed cohort before running a producer; a verified object alone
cannot authorize a live operation.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.common.credential_version_proof import canonical_statement
from app.secrets_pki.issuer_authority import inspect_signed_authority
from scripts.devcontainer.credential_evidence_intake import PublicationSelection
from scripts.devcontainer.managed_ssh_evidence_attempt_types import VerifiedManagedAttempt
from scripts.devcontainer.managed_ssh_evidence_plan import (
    managed_evidence_plan,
    verify_managed_install_permit,
)


def verify_managed_attempt(
    raw: bytes,
    raw_install: bytes,
    pin: bytes,
    *,
    selection: PublicationSelection,
    project: str,
    connection_id: int,
    source: str,
    image: str,
    sign_identity_sha256: str,
    inspect_identity_sha256: str,
    nonce: str,
    now: datetime,
) -> VerifiedManagedAttempt | None:
    schema = 'kaori.local.managed_ssh_evidence_attempt.v1'
    try:
        if type(nonce) is not str or re.fullmatch(r'[a-f0-9]{64}', nonce) is None:
            return None
        plan = managed_evidence_plan(selection, project=project, connection_id=connection_id, now=now)
        installed = verify_managed_install_permit(
            raw_install,
            pin,
            selection=selection,
            plan=plan,
            source=source,
            image=image,
            sign_identity_sha256=sign_identity_sha256,
            inspect_identity_sha256=inspect_identity_sha256,
            now=now,
        )
        if installed is None:
            return None
        parsed = inspect_signed_authority(raw, pin, schema=schema, now=now)
        if parsed is None:
            return None
        payload, issued, expires, ref = parsed
        expected = {
            'schema': schema,
            'state': 'active',
            'purpose': 'prepare-typed-public-ssh-evidence',
            'project': project,
            'connection_id': connection_id,
            'plan_fingerprint': plan.fingerprint,
            'install_ref': installed.evidence_ref,
            'source_sha': source,
            'job_image': image,
            'cohort_ref': selection.cohort_ref,
            'issuer_evidence_ref': selection.issuer_evidence_ref,
            'issuer_revision': selection.native.selector.issuer_revision,
            'attempt_nonce': nonce,
            'issued_at': payload['issued_at'],
            'expires_at': payload['expires_at'],
        }
        if (
            canonical_statement(payload) != canonical_statement(expected)
            or not selection.native.deployment.issued_at
            <= issued
            <= now
            < expires
            <= min(selection.expires_at, installed.expires_at)
            or expires - issued > timedelta(seconds=90)
        ):
            return None
        return VerifiedManagedAttempt(
            ref,
            installed.evidence_ref,
            plan.fingerprint,
            selection.cohort_ref,
            selection.issuer_evidence_ref,
            nonce,
            issued,
            expires,
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
