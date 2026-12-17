from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models.integration import IntegrationInstance
from app.models.secrets_pki_stored_certificates import (
    PKIStoredCertificateCollectionState,
    PKIStoredCertificateObservation,
)
from app.models.vault import VaultInstance
from app.secrets_pki import pki_validity_posture as posture
from app.security import credentials


@pytest.mark.parametrize(
    ('generation', 'expected_status', 'expected_count'),
    [('fresh', 'ready', 1), ('missing', 'incomplete', None), ('stale', 'incomplete', None)],
)
def test_retained_unapproved_mounts_do_not_consume_current_pki_scope_limit(
    monkeypatch, generation, expected_status, expected_count
):
    monkeypatch.setattr(credentials, 'encrypt_credential', lambda value: value)
    engine = create_engine('sqlite://')
    IntegrationInstance.metadata.create_all(
        engine,
        tables=[
            model.__table__
            for model in (
                IntegrationInstance,
                VaultInstance,
                PKIStoredCertificateCollectionState,
                PKIStoredCertificateObservation,
            )
        ],
    )
    now = datetime(2026, 12, 17, 12, tzinfo=UTC)
    with Session(engine) as session:
        monkeypatch.setattr(posture, 'db', SimpleNamespace(engine=engine, session=session))
        provider = IntegrationInstance(
            name='Fixture Vault',
            integration_type='secrets_pki',
            provider_key='vault',
            adapter_key='vault_http_v1',
            lifecycle_status='active',
            enabled=True,
            readiness_status='ready',
        )
        session.add(provider)
        session.flush()
        session.add(
            VaultInstance(
                integration_instance_id=provider.id,
                endpoint='https://vault.invalid',
                role_id='fixture',
                secret_id='fixture',
                namespace='current',
                pki_mounts=['pki'],
                pki_stored_certs_enabled=True,
            )
        )
        session.add_all(
            PKIStoredCertificateCollectionState(
                integration_instance_id=provider.id, provider_namespace='previous', mount=f'pki-old-{index}'
            )
            for index in range(posture._MAX_SCOPES + 1)
        )
        if generation != 'missing':
            observed = now - timedelta(days=2 if generation == 'stale' else 0)
            session.add(
                PKIStoredCertificateCollectionState(
                    integration_instance_id=provider.id,
                    provider_namespace='current',
                    mount='pki',
                    status='ready',
                    observed_stored_certificate_count=1,
                    last_observed_at=observed,
                    last_committed_at=observed,
                )
            )
            session.add(
                PKIStoredCertificateObservation(
                    integration_instance_id=provider.id,
                    provider_namespace='current',
                    mount='pki',
                    serial_hex='01',
                    fingerprint_sha256='a' * 64,
                    valid_from=now - timedelta(days=1),
                    valid_until=now + timedelta(days=2),
                    last_observed_at=observed,
                )
            )
        session.commit()
        result = posture.build_stored_pki_validity_posture(now=now)
        assert result['status'] == expected_status
        assert result['observed_stored_certificates'] == expected_count
        assert result['expires_within_7d'] == expected_count
    engine.dispose()
