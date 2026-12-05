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


def test_native_operator_network_namespace_is_exclusive():
    import yaml

    overlay = ROOT / 'deploy/server/secret-store/compose.native-operator.yml'
    services = yaml.safe_load(overlay.read_text())['services']
    direct = {
        'native-startup-provision', 'native-startup-recover',
        'native-startup-compare', 'native-db-roles',
    }
    for name in direct:
        assert services[name]['networks'] == ['kaori_production']
        assert 'network_mode' not in services[name]
    proxy = services['native-startup-proxy-compare']
    assert proxy['network_mode'] == 'service:native-checkpoint-proxy'
    assert 'networks' not in proxy
    assert proxy['read_only'] is True
    assert proxy['cap_drop'] == ['ALL']
    assert proxy['security_opt'] == ['no-new-privileges:true']

def test_local_access_overlay_is_web_only_and_loopback_bound():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    local = (root / 'deploy/server/compose.local-access.yml').read_text()
    assert '127.0.0.1:${KAORI_LOCAL_WEB_PORT:' in local
    assert 'ports: !override' in local
    assert 'GUNICORN_CMD_ARGS:' in local and '--forwarded-allow-ips=' in local
    assert 'https://localhost:5000/health/ready' in local
    assert 'read_only: true' in local and 'create_host_path: false' in local
    assert '  redis:' not in local and '  postgres:' not in local and '  secret-store:' not in local
    preflight = (root / 'deploy/server/native-preflight.sh').read_text()
    assert 'unset KAORI_LOCAL_WEB_PORT KAORI_LOCAL_WEB_TLS_DIR' in preflight
    assert 'compose+=(-f "$SCRIPT_DIR/compose.local-access.yml")' in preflight


def test_external_runtime_reuses_local_access_overlay_without_publishing_infrastructure():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    preflight = (root / 'deploy/server/native-preflight.sh').read_text()
    external = preflight.split('select_external_runtime_model() {', 1)[1].split("cli_evidence 'External database configuration verified'", 1)[0]
    overlay = 'compose+=(-f "$SCRIPT_DIR/compose.local-access.yml")'
    assert overlay in external
    assert preflight.count(overlay) == 2
    assert preflight.index("fail 'Local HTTPS identity or trust differs'") < preflight.index('select_external_runtime_model() {')
    assert "Local HTTPS with External PostgreSQL is not admitted" not in preflight
