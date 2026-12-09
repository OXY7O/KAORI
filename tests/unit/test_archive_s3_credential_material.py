"""Independent Report and Archive payload contracts (#5609)."""

import pytest

from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    SCHEMA as ARCHIVE_SCHEMA,
)
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    qualify_archive_s3_credential_payload,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA as REPORT_SCHEMA,
)
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    qualify_report_s3_credential_payload,
)


def _payload(schema: str) -> dict[str, str]:
    return {'schema': schema, 'access_key_id': 'synthetic-access', 'secret_access_key': 'synthetic-secret'}


def test_independent_schema_and_redacted_repr() -> None:
    archive = qualify_archive_s3_credential_payload(_payload(ARCHIVE_SCHEMA))
    report = qualify_report_s3_credential_payload(_payload(REPORT_SCHEMA))
    assert archive.access_key_id == report.access_key_id == 'synthetic-access'
    assert archive.secret_access_key == report.secret_access_key == 'synthetic-secret'
    assert 'synthetic-' not in repr(archive)
    assert 'synthetic-' not in repr(report)
    with pytest.raises(SecretProviderError, match='Exact Archive S3 credential'):
        qualify_archive_s3_credential_payload(_payload(REPORT_SCHEMA))
    with pytest.raises(SecretProviderError, match='Exact Report S3 credential'):
        qualify_report_s3_credential_payload(_payload(ARCHIVE_SCHEMA))


@pytest.mark.parametrize('invalid', [None, '', ' ', 'a\nb', 'é', 1, 'x' * 1025])
def test_archive_invalid_secret_denied(invalid: object, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('ARCHIVE_S3_SECRET_ACCESS_KEY', 'synthetic-env')
    payload: dict[str, object] = dict(_payload(ARCHIVE_SCHEMA))
    payload['secret_access_key'] = invalid
    with pytest.raises(SecretProviderError, match='Exact Archive S3 credential'):
        qualify_archive_s3_credential_payload(payload)


def test_archive_missing_extra_and_oversize_key_denied() -> None:
    missing = _payload(ARCHIVE_SCHEMA)
    missing.pop('secret_access_key')
    extra = {**_payload(ARCHIVE_SCHEMA), 'extra': 'synthetic-extra'}
    oversize = {**_payload(ARCHIVE_SCHEMA), 'access_key_id': 'x' * 257}
    for payload in (missing, extra, oversize):
        with pytest.raises(SecretProviderError, match='Exact Archive S3 credential'):
            qualify_archive_s3_credential_payload(payload)
