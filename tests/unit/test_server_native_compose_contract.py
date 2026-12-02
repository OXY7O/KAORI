"""Review-only native delivery overlay structural boundaries."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_native_overlay_replaces_shared_env_and_scopes_migrator():
    overlay = (ROOT / 'deploy/server/compose.native-startup.yml').read_text()
    assert 'KAORI_SECRETS_ENV_FILE' not in overlay
    assert overlay.count('KAORI_POSTGRES_MIGRATION_ENV_FILE') == 2
    assert overlay.count('KAORI_POSTGRES_ADMIN_ENV_FILE') == 1
    assert overlay.count('KAORI_REDIS_ENV_FILE') == 1
    assert overlay.count('read_only: true') == 8
    assert 'create_host_path: false' in overlay
    assert '--requirepass' not in overlay
    assert '--aclfile' in overlay
    assert 'bootstrap-admin", "--prompt-password' in overlay


def test_native_migration_included_in_production_image():
    dockerfile = (ROOT / 'Dockerfile').read_text()
    production = dockerfile.split('FROM base AS production', 1)[1]
    assert 'scripts/server_native_migrate.py' in production


def test_server_registration_is_explicit_internal_job():
    overlay = (ROOT / 'deploy/server/compose.native-startup.yml').read_text()
    job = overlay.split('  native-registration:', 1)[1]
    assert 'profiles: [operator-bootstrap]' in job
    assert 'KAORI_SERVER_NATIVE_TARGET:' in job
    assert 'KAORI_INTERNAL_SECRET_STORE_ENDPOINT: https://secret-store:8200' in job
    assert '"bootstrap-secret-store", "--plan"' in job
    assert 'KAORI_POSTGRES_ADMIN_ENV_FILE' not in job
    assert 'KAORI_POSTGRES_MIGRATION_ENV_FILE' not in job


def test_server_registration_requires_native_admission_and_never_enables_external(monkeypatch):
    from flask import Flask
    from app.integrations.secrets_management.secrets_pki.providers.openbao import service
    from app.security import native_server_startup

    app = Flask(__name__)
    app.config['APP_ENV'] = 'production'
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER', 'openbao')
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT', 'https://secret-store:8200')
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/run/kaori/operator-ca.crt')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', 'kaori-production')
    monkeypatch.setattr(native_server_startup, 'read_native_startup_material', lambda env: None)
    with app.app_context():
        assert not service.internal_provider_enabled()
        monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', 'kaori-app-isolated')
        assert service.internal_provider_enabled()
        assert not service.local_provider_enabled()
        external = service.OpenBaoConnectionInput(
            'External', 'external', 'https://elsewhere.invalid', 'cluster', 'role', 'id', 'secret',
        )
        import pytest
        with pytest.raises(ValueError):
            service._require_connection(external)
