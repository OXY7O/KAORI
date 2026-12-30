"""Canonical rollback-only workspace readback of one installed public artifact."""

from __future__ import annotations

import re
from datetime import datetime

from app.extensions.db import db
from app.infrastructure_automation.credential_evidence import (
    resolve_combined_remote_draft_credential_evidence,
    resolve_source_only_credential_evidence,
)
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_PLAYBOOK
from app.infrastructure_automation.remote_preflight_source import REMOTE_PLAYBOOK
from scripts.devcontainer.credential_evidence_intake import (
    PublicationSelection,
    _current_draft_rows,
    cohort_reference,
    qualify_current_publication_selection,
)
from scripts.devcontainer.managed_ssh_receipt_lineage import same_receipt_lineage


def _deny() -> ValueError:
    return ValueError('Managed SSH evidence readback is unavailable or unqualified.')


def readback_managed_evidence(original: PublicationSelection, *, connection_id: int, digest: str, now: datetime) -> int:
    """One transaction, six exact current draft resolutions, no grant or write."""
    try:
        if (
            type(original) is not PublicationSelection
            or type(digest) is not str
            or re.fullmatch(r'[a-f0-9]{64}', digest) is None
        ):
            raise _deny()
        fresh = qualify_current_publication_selection(connection_id=connection_id, now=now, managed=True)
        if (
            fresh.native != original.native
            or fresh.cohort_ref != original.cohort_ref
            or fresh.issuer_evidence_ref != original.issuer_evidence_ref
            or not same_receipt_lineage(fresh, original)
            or fresh.verification_key_hex != original.verification_key_hex
            or not original.issued_at <= now < original.expires_at <= fresh.expires_at
        ):
            raise _deny()
        _, rows = _current_draft_rows(connection_id=connection_id, now=now)
        if len(rows) != 6 or cohort_reference(rows, connection_id=connection_id) != original.cohort_ref:
            raise _deny()
        for policy, target, _ in rows:
            evidence = (
                resolve_combined_remote_draft_credential_evidence(policy, target, now=now)
                if target.operation_key == TECHNICAL_PLAYBOOK
                else resolve_source_only_credential_evidence(
                    policy, target, now=now, remote_candidate=target.operation_key == REMOTE_PLAYBOOK
                )
            )
            if evidence is None or evidence.evidence_ref != digest or evidence.expires_at != original.expires_at:
                raise _deny()
        return len(rows)
    except Exception:
        raise _deny() from None
    finally:
        db.session.rollback()
