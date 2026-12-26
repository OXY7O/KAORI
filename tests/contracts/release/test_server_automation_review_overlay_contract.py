from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def test_server_automation_delivery_is_explicit_and_inert():
    path = ROOT / 'deploy/server/compose.automation-review.yml'
    overlay = yaml.safe_load(path.read_text())
    assert set(overlay['services']) == {'web', 'automation-worker'}
    web, worker = (overlay['services'][name] for name in ('web', 'automation-worker'))
    assert worker['profiles'] == ['automation-review']
    assert worker['environment']['APP_ENV'] == 'production'
    assert worker['environment']['AUTOMATION_EXECUTION_ENABLED'] == 'false'
    assert worker['environment']['KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW'] == '0'
    assert worker['environment']['KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW'] == '0'
    assert worker['read_only'] is True
    assert worker['user'] == 'kaori'
    assert worker['cap_drop'] == ['ALL']
    assert '--queues=automation' in worker['command']
    assert '@sha256:' in worker['image']
    assert 'ports' not in worker and 'build' not in worker
    assert 'privileged' not in worker and 'devices' not in worker
    (mount,) = web['volumes']
    assert mount in worker['volumes']
    assert mount['target'] == '/run/kaori/issuer-authority'
    assert mount['read_only'] is True and mount['bind']['create_host_path'] is False
    assert all(item.get('read_only') is True for item in worker['volumes'])
    scripts = (ROOT / 'deploy/server').glob('*.sh')
    assert not any(path.name in script.read_text() for script in scripts)
