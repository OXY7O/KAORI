import json

import pytest

from scripts.devcontainer import portable_docker

IMAGE = 'sha256:' + '1' * 64
CHECKOUT = '/home/dev/kaori'
STATE = 'kaori_portable_state'
TARGET = 'kaori-dev-fresh-vscode-' + 'a' * 16


def _workspace():
    return {
        'build': {'context': CHECKOUT, 'target': 'development-editor'},
        'volumes': [
            {'type': 'bind', 'source': CHECKOUT, 'target': '/workspace/kaori'},
            {'type': 'volume', 'source': 'kaori_instance_data', 'target': '/workspace/kaori/instance'},
            {'type': 'volume', 'source': 'kaori_node_modules', 'target': '/workspace/kaori/node_modules'},
            *(
                {'type': 'volume', 'source': STATE, 'target': destination, 'read_only': True,
                 'volume': {'nocopy': True, 'subpath': f'{TARGET}/{relative}'}}
                for destination, relative in {
                    '/run/kaori/startup/flask-signing.json': 'startup/flask-signing.json',
                    '/run/kaori/startup/integration-keyring.json': 'startup/integration-keyring.json',
                    '/run/kaori/startup/resolver-signing.json': 'startup/resolver-signing.json',
                    '/run/kaori/startup/postgresql-runtime.json': 'startup/postgresql-runtime.json',
                    '/run/kaori/startup/redis-clients.json': 'startup/redis-clients.json',
                    '/run/kaori/openbao-ca.crt': 'public-ca.crt',
                    '/workspace/kaori/app/static/vendor': 'frontend/vendor',
                    '/workspace/kaori/app/static/fonts': 'frontend/fonts',
                }.items()
            ),
        ],
        'environment': {'NOT_FOR_THE_FRAGMENT': 'synthetic-sensitive-value'},
    }


def test_transition_uses_the_image_and_keeps_existing_target_mounts():
    workspace = _workspace()
    result = portable_docker.render_publisher_workspace_base(workspace, checkout=CHECKOUT, target=TARGET, image=IMAGE)
    assert f'image: "{IMAGE}"' in result
    assert 'build: !reset null' in result
    assert 'pull_policy: never' in result
    preserved = json.loads(result.split('volumes: !override ', 1)[1])
    assert preserved == workspace['volumes'][1:]
    assert CHECKOUT not in result
    assert 'synthetic-sensitive-value' not in result


@pytest.mark.parametrize('drift', ['checkout', 'missing', 'unexpected', 'foreign-state', 'writable', 'noncanonical', 'bad-pin'])
def test_transition_refuses_mount_or_image_drift(drift):
    workspace = _workspace()
    image = IMAGE
    volumes = workspace['volumes']
    if drift == 'checkout':
        volumes[0]['source'] = '/another/checkout'
    elif drift == 'missing':
        volumes.pop()
    elif drift == 'unexpected':
        volumes.append({'type': 'bind', 'source': CHECKOUT, 'target': '/workspace/kaori/app'})
    elif drift == 'foreign-state':
        volumes[-1]['volume']['subpath'] = 'another-installation/frontend/fonts'
    elif drift == 'writable':
        volumes[-1]['read_only'] = False
    elif drift == 'noncanonical':
        volumes[-1]['target'] = '/workspace/kaori/app/static/../app.py'
    else:
        image = 'local:latest'
    with pytest.raises(ValueError):
        portable_docker.render_publisher_workspace_base(workspace, checkout=CHECKOUT, target=TARGET, image=image)


def test_installer_dry_run_uses_only_canonical_compose_config(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    workspace = _workspace()
    model = {'name': TARGET, 'services': {'workspace': workspace}}
    calls = []
    command = ['docker', 'compose', '--project-name', TARGET, '-f', '/canonical/base.yml']

    def config(argv, **kwargs):
        calls.append(argv)
        assert kwargs == {'capture_output': True, 'text': True, 'check': False}
        return SimpleNamespace(returncode=0, stdout=json.dumps(model))

    def verified_model(full, project, source, host_root, *, issuer_authority, budget_overlap):
        assert (project, source, host_root, issuer_authority, budget_overlap) == (TARGET, CHECKOUT, CHECKOUT, True, False)
        assert full == model
        return full

    monkeypatch.setattr(portable_docker.subprocess, 'run', config)
    monkeypatch.setattr(portable_docker, 'workspace_model', verified_model)
    result = portable_docker.plan_immutable_workspace(
        command, TARGET, CHECKOUT, CHECKOUT, IMAGE, issuer_authority=True,
    )
    assert calls == [[*command, 'config', '--no-env-resolution', '--format', 'json']]
    assert 'volumes: !override' in result
    assert 'synthetic-sensitive-value' not in result
    assert subprocess.run is config


def test_installer_plan_pins_protected_review_inputs_and_starts_https_without_editor(monkeypatch):
    from types import SimpleNamespace

    workspace = _workspace()
    model = {'name': TARGET, 'services': {'workspace': workspace}}
    monkeypatch.setattr(portable_docker, 'workspace_model', lambda *_, **__: model)
    monkeypatch.setattr(
        portable_docker.subprocess, 'run',
        lambda *_, **__: SimpleNamespace(returncode=0, stdout=json.dumps(model)),
    )
    result = portable_docker.plan_immutable_workspace(
        ['docker', 'compose'], TARGET, CHECKOUT, CHECKOUT, IMAGE, issuer_authority=False,
    )
    lines = result.splitlines()
    mounts = json.loads(next(line.split('!override ', 1)[1] for line in lines if 'volumes:' in line))
    assert mounts[-1] == {
        'type': 'volume', 'source': STATE, 'target': '/run/kaori/local-review', 'read_only': True,
        'volume': {'nocopy': True, 'subpath': f'{TARGET}/publisher-web-review'},
    }
    command = json.loads(next(line.split('!override ', 1)[1] for line in lines if 'command:' in line))
    assert command == [
        'python', '-B', '.vscode/automation-review.py', '--app', 'run:app', 'run', '--host=0.0.0.0',
        '--port=5000', '--no-reload', '--no-debugger', '--cert=/run/kaori/local-review/localhost.crt',
        '--key=/run/kaori/local-review/localhost.key',
    ]
    assert 'ports: !override ["127.0.0.1:5443:5000"]' in result
    assert '    user: "1000:1000"' in result
    assert '    read_only: true' in result
    assert '      KAORI_LOCAL_REVIEW_IMMUTABLE: "1"' in result


@pytest.mark.parametrize('variant', ['exact', 'wrong_image', 'wrong_source', 'test_image', 'bad_projection'])
def test_cutover_only_recreates_the_workspace_after_exact_image_checks(tmp_path, monkeypatch, variant):
    from types import SimpleNamespace

    revision = 'b' * 40
    workspace = _workspace()
    model = {'name': TARGET, 'services': {'workspace': workspace}}
    command = ['docker', 'compose', '--project-name', TARGET]
    fragment = tmp_path / 'workspace.yml'
    operations = []

    def run(argv, **_kwargs):
        if argv[:3] == ['docker', 'image', 'inspect']:
            image_meta = {
                'Id': IMAGE if variant != 'wrong_image' else 'sha256:' + 'f' * 64,
                'Config': {'Labels': {
                    'org.opencontainers.image.revision': revision if variant != 'wrong_source' else 'c' * 40,
                    'io.kaori.purpose': 'isolated-worktree-qualification' if variant == 'test_image' else '',
                }},
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps([image_meta]))
        assert argv == [*command, 'config', '--no-env-resolution', '--format', 'json']
        return SimpleNamespace(returncode=1 if variant == 'bad_projection' else 0, stdout=json.dumps(model))

    def apply(argv):
        operations.append(argv)
        assert fragment.is_file() and 'KAORI_LOCAL_REVIEW_IMMUTABLE' in fragment.read_text()
        return 0

    monkeypatch.setattr(portable_docker.subprocess, 'run', run)
    monkeypatch.setattr(portable_docker.subprocess, 'call', apply)
    monkeypatch.setattr(portable_docker, 'workspace_model', lambda *_a, **_kw: model)
    kwargs = dict(issuer_authority=False, revision=revision, fragment=fragment)
    if variant != 'exact':
        with pytest.raises(ValueError):
            portable_docker.apply_publisher_workspace(command, TARGET, CHECKOUT, CHECKOUT, IMAGE, **kwargs)
        assert not operations and not fragment.exists()
        return
    assert portable_docker.apply_publisher_workspace(command, TARGET, CHECKOUT, CHECKOUT, IMAGE, **kwargs) == 0
    assert operations == [[
        *command, '-f', str(fragment), 'up', '-d', '--no-deps', '--no-build', '--pull', 'never',
        '--force-recreate', 'workspace',
    ]]


def test_host_operator_switch_only_accepts_a_local_exact_image():
    import runpy
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    args = runpy.run_path(str(root / '.devcontainer/initialize-portable.py'))['operator_args']
    exact = args('/var/run/docker.sock', 'a' * 64, 'fixture-operator', 'publisher-web-switch', workspace_image=IMAGE)
    assert exact[-4:] == [TARGET, 'a' * 64, 'publisher-web-switch', IMAGE]
    assert exact[exact.index('--network') + 1] == 'none'
    assert '--interactive' in exact and '--tty' in exact
    for action, candidate in (('publisher-web-switch', 'latest'), ('publish-stage', IMAGE), ('start', IMAGE)):
        with pytest.raises(RuntimeError):
            args('/var/run/docker.sock', 'a' * 64, 'fixture-operator', action, workspace_image=candidate)


@pytest.mark.parametrize('purpose', ['', 'isolated-transition-review'])
def test_portable_preflight_shares_apply_image_admission_and_cannot_start_services(monkeypatch, purpose):
    from types import SimpleNamespace

    revision = 'b' * 40
    monkeypatch.setenv('KAORI_PORTABLE_PROJECT', TARGET)
    monkeypatch.setenv('KAORI_PORTABLE_SOURCE', CHECKOUT)
    inspected = []

    def run(argv, **_kwargs):
        inspected.append(argv)
        assert argv == ['docker', 'image', 'inspect', IMAGE]
        labels = {'org.opencontainers.image.revision': revision, 'io.kaori.purpose': purpose}
        return SimpleNamespace(returncode=0, stdout=json.dumps([{'Id': IMAGE, 'Config': {'Labels': labels}}]))

    monkeypatch.setattr(portable_docker.subprocess, 'run', run)
    monkeypatch.setattr(portable_docker.subprocess, 'call', lambda *_: pytest.fail('preflight is read-only'))
    command = ['publisher-workspace-image-check', IMAGE, revision]
    if purpose:
        with pytest.raises(ValueError, match='admitted source'):
            portable_docker.main(command)
    else:
        assert portable_docker.main(command) == 0
    assert inspected == [['docker', 'image', 'inspect', IMAGE]]


def test_local_https_projection_restores_inventory_review_but_not_remote_execution():
    result = portable_docker.render_publisher_workspace_base(
        _workspace(), checkout=CHECKOUT, target=TARGET, image=IMAGE, https_runtime=True,
    )
    assert '      KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW: "1"' in result
    assert '      KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW: "0"' in result
    assert '      KAORI_LOCAL_INVENTORY_PARSER_REVIEW: "1"' in result
    read_only = portable_docker.render_publisher_workspace_base(
        _workspace(), checkout=CHECKOUT, target=TARGET, image=IMAGE,
    )
    assert 'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW' not in read_only


def test_inventory_parser_worker_is_local_only_and_cannot_run_automation():
    from pathlib import Path

    import yaml

    compose = Path(__file__).resolve().parents[2] / '.devcontainer' / 'compose.fresh-native.yml'
    # Loader is only checking static keys; Compose applies its merge tags at runtime.
    services = yaml.safe_load(compose.read_text().replace('!override', '').replace('!reset', ''))['services']
    worker = services['automation-worker']
    assert worker['profiles'] == ['local-automation']
    assert worker['environment']['KAORI_LOCAL_INVENTORY_PARSER_REVIEW'] == '1'
    assert worker['environment']['AUTOMATION_EXECUTION_ENABLED'] == 'false'
    assert all(
        'KAORI_LOCAL_INVENTORY_PARSER_REVIEW' not in (service.get('environment') or {})
        for name, service in services.items() if name != 'automation-worker'
    )


def test_native_transition_image_fragment_pins_only_migrator_and_application():
    fragment = portable_docker.render_native_transition_image_fragment(IMAGE, 'migrate')
    assert fragment == (
        'services:\n  db-bootstrap:\n    image: ' + IMAGE
        + '\n    build: !reset null\n'
    )
    fragment = portable_docker.render_native_transition_image_fragment(IMAGE, 'workspace')
    assert fragment == (
        'services:\n  workspace:\n    image: ' + IMAGE
        + '\n    build: !reset null\n'
    )
    with pytest.raises(portable_docker.TransportRefusal):
        portable_docker.render_native_transition_image_fragment(IMAGE, 'secret-store')
    with pytest.raises(portable_docker.TransportRefusal):
        portable_docker.render_native_transition_image_fragment('latest', 'migrate')


@pytest.mark.parametrize('case', ['missing', 'existing', 'invalid', 'scope_drift'])
def test_workspace_review_bundle_is_prepared_before_signing_and_never_overwritten(tmp_path, monkeypatch, case):
    state = tmp_path / TARGET
    state.mkdir(mode=0o700)
    material = {'localhost.crt': b'cert', 'localhost.key': b'key', 'inventory.env': b'scope'}
    path = state / 'publisher-web-review'
    collected = []
    verified = []
    if case == 'existing':
        path.mkdir(mode=0o700)
        for name, data in material.items():
            (path / name).write_bytes(data)
            (path / name).chmod(0o600)

    def collect(workspace):
        assert workspace == 'a' * 64
        collected.append(workspace)
        return material

    def verify(project, image, relative, fingerprint, provider):
        assert (project, image, fingerprint, provider) == (TARGET, IMAGE, 'b' * 64, 1)
        candidate = state / relative
        assert all((candidate / name).read_bytes() == data for name, data in material.items())
        assert all((candidate / name).stat().st_mode & 0o777 == 0o600 for name in material)
        verified.append(relative)
        if case in ('invalid', 'scope_drift'):
            raise portable_docker.TransportRefusal('protected bundle refused')

    monkeypatch.setattr(portable_docker, 'PARENT', tmp_path)
    monkeypatch.setattr(portable_docker, 'collect_existing_publisher_review_material', collect)
    monkeypatch.setattr(portable_docker, 'verify_protected_publisher_review_material', verify)
    if case in ('invalid', 'scope_drift'):
        with pytest.raises(portable_docker.TransportRefusal):
            portable_docker.prepare_publisher_review_material(TARGET, IMAGE, 'a' * 64, 'b' * 64, 1)
        assert not path.exists()
        assert not list(state.iterdir())
    else:
        portable_docker.prepare_publisher_review_material(TARGET, IMAGE, 'a' * 64, 'b' * 64, 1)
        assert path.is_dir()
        assert len(collected) == (0 if case == 'existing' else 1)
        assert verified[-1] == 'publisher-web-review'


def test_signed_decision_qualification_prepares_all_switch_prerequisites():
    from pathlib import Path

    lifecycle = (Path(__file__).resolve().parents[2] / 'scripts/devcontainer/lifecycle.sh').read_text()
    review = lifecycle.split('\n  inventory-publisher-workspace-review-decision)', 1)[1].split(
        '\n  inventory-publisher-workspace-stage-decision)', 1
    )[0]
    for check in ('publisher_workspace_review_prerequisites', 'publisher-workspace-plan'):
        assert check in review
        assert review.index(check) < review.index("printf '%s %s %s %s %s %s")

def test_publisher_transition_preserves_fixed_worker_authority_mount_only():
    workspace = _workspace()
    fragment = portable_docker.worker_review_attachment_fragment(TARGET)
    mount, = fragment['services']['workspace']['volumes']
    workspace['volumes'].append(mount)
    result = portable_docker.render_publisher_workspace_base(workspace, checkout=CHECKOUT, target=TARGET, image=IMAGE)
    assert mount in json.loads(result.split('volumes: !override ', 1)[1])
    workspace['volumes'].append(fragment['services']['automation-worker']['volumes'][1])
    with pytest.raises(ValueError):
        portable_docker.render_publisher_workspace_base(workspace, checkout=CHECKOUT, target=TARGET, image=IMAGE)
