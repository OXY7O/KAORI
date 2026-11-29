"""Candidate atomic Report S3 credential payload for KV v2 (#5532).

Pure in-memory schema validation, not a provider read, grant, source
selection or consumer activation. Archive ownership remains independent.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.integrations.secrets_management.secrets_pki.providers.s3_credential_material import qualify_s3_pair

SCHEMA = 'kaori.secrets.kv2.report_s3_credentials.v1'


@dataclass(frozen=True, slots=True, repr=False)
class ReportS3CredentialMaterial:
    """Memory-only pair. Never serialize, log or persist this object."""

    access_key_id: str = field(repr=False)
    secret_access_key: str = field(repr=False)


def qualify_report_s3_credential_payload(payload: object) -> ReportS3CredentialMaterial:
    """Reject incomplete or ambiguous pairs; never consult ENV or SDK discovery.

    Bounds are candidate consumer policy, not a provider authorization.
    The separately admitted caller must verify exact current native version,
    provider identity, scoped read custody and explicit source ownership.
    """
    return ReportS3CredentialMaterial(
        *qualify_s3_pair(
            payload,
            schema=SCHEMA,
            error_message='Exact Report S3 credential material could not be qualified.',
        )
    )
