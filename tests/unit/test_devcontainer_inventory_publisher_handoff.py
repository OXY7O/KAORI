from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

NOW = datetime(2026, 12, 20, tzinfo=UTC)


@pytest.mark.parametrize('state', ['current', 'expired', 'unapproved'])
def test_current_review_is_derived_from_database_not_operator_input(monkeypatch, state):
    from scripts.devcontainer import inventory_publisher_handoff as handoff

    expires = NOW + timedelta(minutes=-1 if state == 'expired' else 5)
    found = SimpleNamespace(
        id=9,
        metadata_json={
            'requester_id': 6,
            'state': 'pending' if state == 'unapproved' else 'reviewed',
            'expires_at': expires.isoformat(),
        },
    )
    monkeypatch.setattr(handoff, 'load_latest_review', lambda connection: found)
    prepared = []
    monkeypatch.setattr(handoff, 'prepare_live_candidate', lambda **kwargs: prepared.append(kwargs) or {'public': True})
    args = dict(
        connection=2,
        provider=1,
        target='kaori-dev-fresh-vscode-' + 'a' * 16,
        source='a' * 40,
        image='sha256:' + 'b' * 64,
        cluster='cluster',
        public_pem='test',
        now=NOW,
    )
    if state != 'current':
        with pytest.raises(ValueError):
            handoff.current_candidate(**args)
        assert not prepared
        return
    assert handoff.current_candidate(**args) == {'requester': 6, 'candidate': {'public': True}}
    assert prepared == [{**args, 'requester': 6, 'review_event': 9}]


def test_dirty_worktree_is_rejected_before_any_publisher_preparation(tmp_path, monkeypatch):
    import subprocess

    from scripts.devcontainer import inventory_publisher_handoff as handoff

    def git(*args: str):
        subprocess.run(['git', *args], cwd=tmp_path, check=True, capture_output=True)

    git('init', '-q')
    source = tmp_path / 'editor.py'
    source.write_text('original\n')
    git('add', 'editor.py')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture')
    source.write_text('uncommitted\n')
    monkeypatch.setattr(handoff, 'ROOT', tmp_path)
    monkeypatch.setattr(handoff.runpy, 'run_path', lambda *_: pytest.fail('publisher preparation started'))
    assert handoff.local_handoff(2, review=False) == 43


@pytest.mark.parametrize('review', [False, True])
def test_unstageable_source_is_reported_before_asking_for_inventory_review(monkeypatch, capsys, review):
    import json

    from scripts.devcontainer import inventory_publisher_handoff as handoff

    installed, current = 'a' * 40, 'b' * 40
    cluster = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'
    monkeypatch.setattr(handoff, '_stage_source_clean', lambda: True)
    for stream in (handoff.sys.stdin, handoff.sys.stdout, handoff.sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    monkeypatch.setattr(handoff.runpy, 'run_path', lambda *_: {
        'preflight': lambda: ('local', '', 'c' * 32, current),
        'STATE_VOLUME': 'fixture-state',
        'prepare_operator': lambda *_: 'fixture-helper',
    })

    def output(command, **kwargs):
        if 'volume' in command:
            return 'portable-operator-state-v1'
        if 'run' in command:
            return json.dumps([installed, cluster])
        pytest.fail('live review or workspace inspection started before source compatibility')

    calls = []

    def run(command, **kwargs):
        if command[:2] == ['bash', '-c'] and command[-2:] == [installed, current]:
            calls.append(command)
            return SimpleNamespace(returncode=1)
        pytest.fail('unexpected command before source qualification')

    monkeypatch.setattr(handoff.subprocess, 'check_output', output)
    monkeypatch.setattr(handoff.subprocess, 'run', run)
    assert handoff.local_handoff(2, review=review) == 44
    assert len(calls) == 1
    assert 'PUBLISHER_HANDOFF=BLOCKED_PUBLISHER_STAGE_SOURCE' in capsys.readouterr().err


def test_pending_material_command_is_only_protected_one_shot(tmp_path):
    from scripts.devcontainer import inventory_publisher_handoff as handoff

    target = 'kaori-dev-fresh-vscode-' + 'a' * 16
    volume = 'kaori-dev-native-portable-state-v1'
    image, installed_image = 'sha256:'+'b'*64, 'sha256:'+'c'*64
    cluster = '12345678-1234-4234-8234-123456789abc'
    key = tmp_path / 'publisher.pem'
    args = handoff.pending_material_command(
        target=target, volume=volume, tool_image=image, installed_image=installed_image,
        installed='d'*40, tooling='e'*40, cluster=cluster, db_version=4, connection=2, key=key,
    )
    assert args[:3] == ['run', '--rm', '-i']
    assert args[args.index('--network')+1] == f'{target}_default'
    assert args[args.index('--user')+1] == '0:0'
    assert '--read-only' in args and '--pull' in args and '--privileged' not in args and '-p' not in args
    mounts = [args[index+1] for index, value in enumerate(args) if value == '--mount']
    assert len(mounts) == 4
    assert any(f'target=/kaori-publisher-target/{target},' in item and f'volume-subpath={target}' in item for item in mounts)
    assert sum('type=bind' in item for item in mounts) == 1
    assert f'source={key}' in mounts[-1] and mounts[-1].endswith(',readonly')
    assert not any('docker.sock' in item or '/workspace/kaori' in item for item in mounts)
    assert '--stage-editor-pending' in args and '--expected-connection' in args
    assert image in args and installed_image in args
    with pytest.raises(ValueError):
        handoff.pending_material_command(target=target, volume='foreign', tool_image=image,
                                         installed_image=installed_image, installed='d'*40, tooling='e'*40,
                                         cluster=cluster, db_version=4, connection=2, key=key)


def test_initial_setup_observation_has_no_mutable_editor_or_private_signer_mount():
    from scripts.devcontainer.inventory_publisher_handoff import setup_observation_command

    target = 'kaori-dev-fresh-vscode-' + 'a'*16
    image = 'sha256:'+'b'*64
    args = setup_observation_command(
        target=target, volume='kaori-dev-native-portable-state-v1', tool_image=image,
        installed_image='sha256:'+'c'*64, installed='d'*40, cluster='12345678-1234-4234-8234-123456789abc',
        db_version=4, preview_connection=2,
    )
    assert '--setup-only' in args and '--preview-connection' in args
    assert args[args.index('--user')+1] == '1000:1000'
    mounts = [args[i+1] for i, value in enumerate(args) if value == '--mount']
    assert len(mounts)==4 and all('type=volume' in mount and 'readonly' in mount for mount in mounts)
    assert not any('docker.sock' in mount or '/workspace/kaori' in mount or 'flask-signing' in mount for mount in mounts)
    assert all('root.key' not in mount and 'publisher.pem' not in mount for mount in mounts)


@pytest.mark.parametrize('name', ['_RECEIPT', '_SETUP_METADATA', '_PENDING_METADATA'])
def test_embedded_publisher_metadata_is_executable_python(name):
    from scripts.devcontainer import inventory_publisher_handoff as handoff

    # The real Docker invocation uses python -c on the resulting string, not the
    # containing module; importing that module alone cannot detect bad escapes.
    compile(getattr(handoff, name), name, 'exec')


def test_recovery_handoff_uses_same_restricted_installer_and_explicit_reconcile(tmp_path):
    from scripts.devcontainer import inventory_publisher_handoff as handoff

    args = handoff.pending_material_command(
        target='kaori-dev-fresh-vscode-' + 'a' * 16, volume='kaori-dev-native-portable-state-v1',
        tool_image='sha256:' + 'b' * 64, installed_image='sha256:' + 'c' * 64,
        installed='d' * 40, tooling='e' * 40, cluster='12345678-1234-4234-8234-123456789abc',
        db_version=4, connection=2, key=tmp_path / 'publisher.pem', reconcile=True,
    )
    assert '--stage-editor-pending' in args and '--reconcile-expired' in args
    assert '--prepare-authentication-budget' in args
    assert '--read-only' in args and '--privileged' not in args
    assert not any('docker.sock' in item for item in args)


@pytest.mark.parametrize('case', ['exact', 'host_only', 'app_drift', 'foreign_image', 'mutable', 'initial'])
def test_signed_pending_reconciliation_requires_exact_immutable_runtime(monkeypatch, case):
    from scripts.devcontainer import inventory_publisher_handoff as handoff

    runtime = 'a' * 40
    checked = runtime if case == 'exact' else 'b' * 40
    runtime_image = 'sha256:' + 'c' * 64
    monkeypatch.setattr(handoff, '_signed_pending_host_compatible',
                        lambda recorded, current: recorded == runtime and current == checked and case != 'app_drift')
    observed = runtime_image if case != 'foreign_image' else 'sha256:' + 'd' * 64
    read_only = case != 'mutable'
    valid = case in ('exact', 'host_only')
    args = {'signed': [runtime, runtime_image], 'current': checked, 'observed': observed, 'read_only': read_only,
            'live_revision': runtime, 'reconcile': case != 'initial'}
    if valid:
        assert handoff._qualify_signed_pending_runtime(**args) == runtime_image
    else:
        with pytest.raises(ValueError):
            handoff._qualify_signed_pending_runtime(**args)
