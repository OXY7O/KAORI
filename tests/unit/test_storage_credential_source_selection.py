"""Source selection rejects inconsistent database cutover declarations."""

import pytest

from app.config.storage_helpers import select_storage_credential_source


@pytest.mark.parametrize('domain', ['REPORT', 'ARCHIVE'])
@pytest.mark.parametrize(
    'configured,declared,configured_revision,declared_revision,expected',
    [
        ('database', 'database', 'a' * 32, 'a' * 32, 'database'),
        ('database', 'env', 'a' * 32, '', 'unsupported'),
        ('env', 'database', '', 'a' * 32, 'unsupported'),
        ('database', 'openbao', 'a' * 32, '', 'unsupported'),
        ('openbao', 'database', '', 'a' * 32, 'unsupported'),
        ('database', 'database', 'a' * 32, 'b' * 32, 'unsupported'),
        ('database', 'database', '', '', 'unsupported'),
        ('database', 'database', 'A' * 32, 'A' * 32, 'unsupported'),
        ('env', 'env', 'a' * 32, '', 'unsupported'),
        ('env', 'env', '', 'a' * 32, 'unsupported'),
        ('env', 'env', '', '', 'env'),
        ('openbao', 'openbao', '', '', 'openbao'),
        ('unknown', 'unknown', '', '', 'unsupported'),
    ],
)
def test_database_source_and_revision_agree(
    domain, configured, declared, configured_revision, declared_revision, expected
) -> None:
    source = f'{domain}_S3_CREDENTIAL_SOURCE'
    revision = f'{domain}_S3_DATABASE_REVISION'
    assert (
        select_storage_credential_source(
            domain,
            {source: configured, revision: configured_revision},
            {source: declared, revision: declared_revision},
        )
        == expected
    )


def test_legacy_selection_preserves_authority() -> None:
    assert select_storage_credential_source('report', {'REPORT_S3_CREDENTIAL_SOURCE': 'openbao'}, {}) == 'openbao'
    assert select_storage_credential_source('archive', {}, {'ARCHIVE_S3_CREDENTIAL_SOURCE': 'openbao'}) == 'openbao'
    assert select_storage_credential_source('archive', {}, {}) == 'env'
    assert select_storage_credential_source('report', {}, {}) == 'env'
    assert select_storage_credential_source('unknown', {}, {}) == 'unsupported'
