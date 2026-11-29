"""Candidate atomic Report S3 credential payload for KV v2 (#5532).

Pure in-memory schema validation, not a provider read, grant, source
selection or consumer activation. Archive ownership remains independent.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError

SCHEMA = 'kaori.secrets.kv2.report_s3_credentials.v1'


@dataclass(frozen=True, slots=True, repr=False)
class ReportS3CredentialMaterial:
    """Memory-only pair. Never serialize, log or persist this object."""

    access_key_id: str = field(repr=False)
    secret_access_key: str = field(repr=False)


def _qualified_field(value: object, *, maximum: int) -> bool:
    return type(value) is str and 1 <= len(value) <= maximum and all(33 <= ord(char) <= 126 for char in value)


def qualify_report_s3_credential_payload(payload: object) -> ReportS3CredentialMaterial:
    """Reject incomplete or ambiguous pairs; never consult ENV or SDK discovery.

    Bounds are candidate consumer policy, not a provider authorization.
    The separately admitted caller must verify exact current native version,
    provider identity, scoped read custody and explicit source ownership.
    """
    if (
        type(payload) is not dict
        or set(payload) != {'schema', 'access_key_id', 'secret_access_key'}
        or payload['schema'] != SCHEMA
        or not _qualified_field(payload['access_key_id'], maximum=256)
        or not _qualified_field(payload['secret_access_key'], maximum=1024)
    ):
        raise SecretProviderError('Exact Report S3 credential material could not be qualified.')
    return ReportS3CredentialMaterial(payload['access_key_id'], payload['secret_access_key'])
