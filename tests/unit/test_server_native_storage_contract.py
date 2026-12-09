"""Source contracts for bounded native server storage delivery."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
STORE = ROOT / 'deploy/server/secret-store'


def test_storage_operator_default_is_verify_and_independent():
    services = yaml.safe_load((STORE / 'compose.native-storage.yml').read_text())['services']
    job = services['native-storage']
    assert job['profiles'] == ['operator-bootstrap']
    assert job['command'] == ['verify']
    assert job['user'] == 'postgres'
    assert len(job['env_file']) == 2
    assert job['read_only'] is True
    assert all(mount['read_only'] for mount in job['volumes'])
    assert all(mount['bind']['create_host_path'] is False for mount in job['volumes'])
    assert 'env_file' not in services['postgres']


def test_storage_reuses_reviewed_sql_and_fresh_guard():
    script = (STORE / 'native-storage.sh').read_text()
    prepare = script.split('if [ "$action" = prepare ]; then', 1)[1].split('fi\npsql', 1)[0]
    assert 'KAORI_BUNDLED_FRESH_BOOTSTRAP' in prepare
    assert 'prepare-storage-database.sql' in prepare
    assert 'provision-storage-schema.sql' in prepare
    assert 'verify-storage-schema.sql' in script
    assert 'verify-storage-transport.sql' in script
    assert 'PGSSLMODE=verify-full' in script
    assert 'PGSSLMODE=disable' in script
    init = (STORE / 'init-native-postgres-tls.sh').read_text()
    assert 'KAORI_BUNDLED_FRESH_BOOTSTRAP' in init
    assert 'host all kaori_secret_store all reject' in init
    assert 'ssl_min_protocol_version' in init
