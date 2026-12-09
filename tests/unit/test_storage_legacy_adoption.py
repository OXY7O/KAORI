"""Legacy adoption copies only an exact independently declared active target."""

import pytest
from flask import Flask

from app.artifact_storage.legacy_adoption import legacy_adoption_presentation, legacy_adoption_values


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_explicit_env_adoption_is_complete_and_metadata_never_contains_keys(monkeypatch, domain):
    app = Flask(__name__)
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    for peer in ('report', 'archive'):
        prefix = peer.upper()
        config = {
            'STORAGE_BACKEND': 's3',
            'S3_ENDPOINT_URL': 'https://storage.example.invalid',
            'S3_BUCKET': peer + '-bucket',
            'S3_REGION': 'us-east-1',
            'S3_PREFIX': peer,
            'S3_FORCE_PATH_STYLE': True,
            'S3_CREDENTIAL_SOURCE': 'env',
            'S3_ACCESS_KEY_ID': peer + '-synthetic-access',
            'S3_SECRET_ACCESS_KEY': peer + '-synthetic-secret',
        }
        for key, value in config.items():
            name = f'{prefix}_{key}'
            app.config[name] = value
            monkeypatch.setenv(name, 'true' if value is True else value)
        monkeypatch.delenv(f'{prefix}_S3_DATABASE_REVISION', raising=False)
    with app.app_context():
        metadata = legacy_adoption_presentation(domain)
        assert metadata['legacy_adoption_available'] is True
        assert 'access_key_id' not in metadata and 'secret_access_key' not in metadata
        values = legacy_adoption_values(domain)
        assert values['revision'] == ''
        assert values['bucket'] == domain + '-bucket'
        assert values['access_key_id'] == domain + '-synthetic-access'
        assert values['secret_access_key'] == domain + '-synthetic-secret'
        monkeypatch.delenv(f'{domain.upper()}_S3_SECRET_ACCESS_KEY')
        assert legacy_adoption_presentation(domain) == {}
        with pytest.raises(ValueError):
            legacy_adoption_values(domain)
