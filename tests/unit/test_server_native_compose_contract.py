"""Review-only native delivery overlay structural boundaries."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_native_overlay_replaces_shared_env_and_scopes_migrator():
    overlay = (ROOT / 'deploy/server/compose.native-startup.yml').read_text()
    assert 'KAORI_SECRETS_ENV_FILE' not in overlay
    assert overlay.count('KAORI_POSTGRES_MIGRATION_ENV_FILE') == 2
    assert overlay.count('KAORI_POSTGRES_ADMIN_ENV_FILE') == 1
    assert overlay.count('KAORI_REDIS_ENV_FILE') == 1
    assert overlay.count('read_only: true') == 6
    assert 'create_host_path: false' in overlay
    assert '--requirepass' not in overlay
    assert '--aclfile' in overlay
    assert 'bootstrap-admin", "--prompt-password' in overlay


def test_native_migration_included_in_production_image():
    dockerfile = (ROOT / 'Dockerfile').read_text()
    production = dockerfile.split('FROM base AS production', 1)[1]
    assert 'scripts/server_native_migrate.py' in production
