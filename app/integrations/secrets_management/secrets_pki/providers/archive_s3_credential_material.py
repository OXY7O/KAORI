"""Independent Archive S3 payload qualification; no runtime activation (#5609)."""

from dataclasses import dataclass, field

from app.integrations.secrets_management.secrets_pki.providers.s3_credential_material import qualify_s3_pair

SCHEMA = 'kaori.secrets.kv2.archive_s3_credentials.v1'


@dataclass(frozen=True, slots=True, repr=False)
class ArchiveS3CredentialMaterial:
    """Memory-only independent Archive pair; never serialize or persist."""

    access_key_id: str = field(repr=False)
    secret_access_key: str = field(repr=False)


def qualify_archive_s3_credential_payload(payload: object) -> ArchiveS3CredentialMaterial:
    """Reject Report schema, incomplete pairs and ambient credential fallback."""
    return ArchiveS3CredentialMaterial(
        *qualify_s3_pair(
            payload,
            schema=SCHEMA,
            error_message='Exact Archive S3 credential material could not be qualified.',
        )
    )
