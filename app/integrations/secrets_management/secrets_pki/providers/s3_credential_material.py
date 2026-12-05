"""Shared payload-only S3 credential pair validation (#5532, #5609)."""

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError


def _qualified_field(value: object, *, maximum: int) -> bool:
    return type(value) is str and 1 <= len(value) <= maximum and all(33 <= ord(char) <= 126 for char in value)


def qualify_s3_pair(payload: object, *, schema: str, error_message: str) -> tuple[str, str]:
    """Validate a caller-selected exact schema without consulting ENV or SDK discovery."""
    if (
        type(payload) is not dict
        or set(payload) != {'schema', 'access_key_id', 'secret_access_key'}
        or payload['schema'] != schema
        or not _qualified_field(payload['access_key_id'], maximum=256)
        or not _qualified_field(payload['secret_access_key'], maximum=1024)
    ):
        raise SecretProviderError(error_message)
    return payload['access_key_id'], payload['secret_access_key']
