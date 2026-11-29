"""Source regression for the opt-in isolated fresh OpenBao target (#5574)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_fresh_target_never_uses_default_project_or_volume() -> None:
    overlay = (ROOT / '.devcontainer/compose.fresh-openbao.yml').read_text(encoding='utf-8')
    common = (ROOT / 'scripts/devcontainer/fresh-common.sh').read_text(encoding='utf-8')
    wrapper = (ROOT / 'scripts/devcontainer/fresh-compose.sh').read_text(encoding='utf-8')
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    default = (ROOT / '.devcontainer/devcontainer.json').read_text(encoding='utf-8')
    assert 'kaori-dev-fresh-' in common
    assert 'env -i' in common
    assert 'name: ${KAORI_FRESH_PROJECT:?' in overlay
    assert overlay.count('ports: !reset []') == 2
    assert '127.0.0.1:' in overlay
    assert 'compose.fresh-openbao.yml' not in default
    assert 'compose.fresh-openbao.yml' in wrapper
    assert '--project-name "$project"' in wrapper
    assert 'project volume or network already exists' in installer
    assert 'fresh checkout must not contain existing ENV or local secrets' in installer
    assert 'prepare-postgres-env.py' in installer
    assert 'run --rm --no-deps db-first-run' in installer
    assert 'volume rm' not in installer
    assert 'down -v' not in installer
    assert 'bao operator init' not in installer


def test_fresh_postgres_reuses_guarded_storage_schema_and_transport() -> None:
    init = (ROOT / '.devcontainer/postgres-init/02-kaori-secret-store-fresh.sh').read_text(encoding='utf-8')
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    for name in ('prepare-storage-database.sql', 'provision-storage-schema.sql', 'verify-storage-schema.sql'):
        assert name in init
    assert 'KAORI_SECRET_STORE_FRESH' in init
    assert 'hostssl kaori_secret_store kaori_secret_store samenet scram-sha-256' in init
    assert 'host all kaori_secret_store all reject' in init
    assert 'sslmode=verify-full' in installer
    assert 'verify-storage-transport.sql' in installer
    assert 'PGSSLMODE=disable' in installer
    assert 'FRESH_OPENBAO_PREINIT=PASS' in installer


def test_four_scenario_lifecycle_preserves_native_and_migration_boundaries() -> None:
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text(encoding='utf-8')
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    assert 'recovery-prepared' in installer
    assert 'verify-internal-openbao-registration' in lifecycle
    assert 'db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only' in lifecycle
    assert 'git -C "$root" switch --detach "$target_sha"' in lifecycle
    assert 'upgrade-pending' in lifecycle
    assert 'worker-recreate-pending' in lifecycle
    assert 'pg_dump -U postgres -d kaori_secret_store' in lifecycle
    assert 'pg_restore -U postgres -d kaori_secret_store --role=kaori_secret_store_owner' in lifecycle
    assert 'source target before restoring its provider identity' in lifecycle
    assert 'recovery databases are not empty' in lifecycle
    assert 'checkpoint checksum mismatch' in lifecycle
    assert '--single-transaction --exit-on-error' in lifecycle
    assert 'grant_postgres_runtime.sql' in lifecycle
    assert 'bao operator init' not in lifecycle
    assert '--clean' not in lifecycle
    assert 'volume rm' not in lifecycle
