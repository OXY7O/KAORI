"""Exact existing workspace/proxy rebind, no credential generation or host access."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
ROOT = '/home/owner/projects/KAORI/Application'
IMAGE = 'sha256:' + 'b' * 64
PROVIDER = 'sha256:' + 'c' * 64
STATE = 'kaori-dev-native-portable-state-v1'
MAILBOX = '/run/kaori/combined-native-owner-review'
SUBPATH = PROJECT + '/combined-independent-witness/owner-review-public'


@pytest.fixture
def existing():
    permit = SimpleNamespace(project=PROJECT, workspace_image=IMAGE, provider_image=PROVIDER)
    model = {
        'name': PROJECT,
        'services': {
            'workspace': {
                'image': IMAGE,
                'pull_policy': 'never',
                'user': 'vscode',
                'networks': {'default': None},
                'env_file': [{'path': ROOT + '/.env', 'required': True}],
                'volumes': [
                    {'type': 'bind', 'source': ROOT, 'target': '/workspace/kaori', 'bind': {'create_host_path': False}},
                    {
                        'type': 'volume',
                        'source': 'authority',
                        'target': '/run/kaori/issuer-authority',
                        'read_only': True,
                        'volume': {'nocopy': True},
                    },
                    {
                        'type': 'volume',
                        'source': 'portable',
                        'target': MAILBOX,
                        'read_only': True,
                        'volume': {'nocopy': True, 'subpath': SUBPATH},
                    },
                ],
            }
        },
        'networks': {'default': {'name': PROJECT + '_default', 'external': True}},
        'volumes': {
            'authority': {'name': PROJECT + '-issuer-authority', 'external': True},
            'portable': {'name': STATE, 'external': True},
        },
    }
    mounts = [
        {'Type': 'bind', 'Source': '/old/verified/alias', 'Destination': '/workspace/kaori', 'RW': True},
        {
            'Type': 'volume',
            'Name': PROJECT + '-issuer-authority',
            'Destination': '/run/kaori/issuer-authority',
            'RW': False,
        },
    ]
    host_mounts = [
        {'Type': 'bind', 'Target': '/workspace/kaori', 'Source': '/old/verified/alias'},
        {
            'Type': 'volume',
            'Target': '/run/kaori/issuer-authority',
            'Source': PROJECT + '-issuer-authority',
            'ReadOnly': True,
            'VolumeOptions': {'NoCopy': True},
        },
    ]
    return permit, model, mounts, host_mounts


def test_rebind_model_exact_existing_images_mounts_and_proxy_only(existing):
    from scripts.devcontainer import managed_workspace_rebind as rebind

    permit, model, mounts, host_mounts = existing
    result = rebind.rebind_model(model, permit, mounts, host_mounts, host_root=ROOT, existing_user='vscode')
    assert set(result['services']) == {'workspace', 'native-issuer-owner-proxy', 'native-issuer-checker-proxy'}
    assert result['services']['workspace'] == model['services']['workspace']
    for role in ('owner', 'checker'):
        proxy = result['services']['native-issuer-' + role + '-proxy']
        assert proxy['image'] == PROVIDER and proxy['pull_policy'] == 'never'
        assert proxy['network_mode'] == 'service:workspace'
        assert proxy['user'] == 'openbao' and proxy['read_only'] is True
        assert proxy['volumes'] == [
            {
                'type': 'volume',
                'source': 'portable',
                'target': '/run/kaori/issuer-' + role + '-proxy',
                'read_only': True,
                'volume': {'nocopy': True, 'subpath': PROJECT + '/proxy-identities/issuer-' + role},
            }
        ]
        assert proxy['cap_drop'] == ['ALL'] and proxy['security_opt'] == ['no-new-privileges:true']
    assert rebind.rebind_compose_args('/tmp/exact.json', PROJECT)[-3:] == [
        'workspace',
        'native-issuer-owner-proxy',
        'native-issuer-checker-proxy',
    ]
    assert '--remove-orphans' not in rebind.rebind_compose_args('/tmp/exact.json', PROJECT)


@pytest.mark.parametrize(
    'fault',
    [
        'image',
        'build',
        'mailbox-rw',
        'foreign-volume',
        'lost-mount',
        'changed-subpath',
        'extra-mount',
        'foreign-network',
        'arbitrary-service',
    ],
)
def test_rebind_model_rejects_change_beyond_exact_mailbox(existing, fault):
    from scripts.devcontainer import managed_workspace_rebind as rebind

    permit, model, mounts, host_mounts = existing
    model = deepcopy(model)
    w = model['services']['workspace']
    if fault == 'image':
        w['image'] = PROVIDER
    elif fault == 'build':
        w['build'] = {'context': '.'}
    elif fault == 'mailbox-rw':
        w['volumes'][-1]['read_only'] = False
    elif fault == 'foreign-volume':
        model['volumes']['authority']['name'] = 'foreign'
    elif fault == 'lost-mount':
        w['volumes'].pop(1)
    elif fault == 'changed-subpath':
        w['volumes'][1]['volume']['subpath'] = 'foreign'
    elif fault == 'extra-mount':
        w['volumes'].append({'type': 'bind', 'source': '/foreign', 'target': '/extra'})
    elif fault == 'foreign-network':
        model['networks']['default']['name'] = 'foreign'
    elif fault == 'arbitrary-service':
        model['services']['other'] = {'image': PROVIDER}
    with pytest.raises(ValueError):
        rebind.rebind_model(model, permit, mounts, host_mounts, host_root=ROOT, existing_user='vscode')


@pytest.mark.parametrize('fault', ['', 'possession', 'other', 'volume', 'callback', 'before'])
def test_rebind_transaction_checks_actual_cohort_and_preserves_other_runtime(fault):
    from scripts.devcontainer import managed_workspace_rebind as rebind
    from scripts.devcontainer.managed_issuer_host_controller import RuntimeBinding

    old = RuntimeBinding('1' * 64, '2' * 64, '3' * 64, '4' * 64)
    new = RuntimeBinding('5' * 64, '6' * 64, '7' * 64, '8' * 64 if fault == 'possession' else '4' * 64)
    observed = [new if fault == 'before' else old]
    inventory = [
        {
            'workspace': (old.workspace,),
            'native-issuer-owner-proxy': (old.owner_proxy,),
            'native-issuer-checker-proxy': (old.checker_proxy,),
            'native-issuer-possession-proxy': (old.possession_proxy,),
            'db': ('9' * 64,),
        }
    ]
    volumes = [{'existing'}]
    calls = []

    def commit():
        calls.append(True)
        observed[0] = new
        inventory[0] = {
            'workspace': (new.workspace,),
            'native-issuer-owner-proxy': (new.owner_proxy,),
            'native-issuer-checker-proxy': (new.checker_proxy,),
            'native-issuer-possession-proxy': (new.possession_proxy,),
            'db': ('a' * 64 if fault == 'other' else '9' * 64,),
        }
        if fault == 'volume':
            volumes[0] = set()
        return old if fault == 'callback' else new

    args = dict(
        before=old,
        read_runtime=lambda: observed[0],
        read_inventory=lambda: inventory[0],
        read_volumes=lambda: volumes[0],
        commit=commit,
    )
    if fault and fault != 'ssh-unavailable-stale':
        with pytest.raises(ValueError):
            rebind.execute_cohort(**args)
    else:
        assert rebind.execute_cohort(**args) == new
    assert calls == ([] if fault == 'before' else [True])


@pytest.mark.parametrize(
    'field,value',
    [
        ('command', ['foreign']),
        ('entrypoint', ['foreign']),
        ('environment', {'FOREIGN': 'yes'}),
        ('ports', [{'target': 5443, 'published': '9999'}]),
    ],
)
def test_rebind_refuses_mutable_editor_config_even_with_exact_mounts(existing, field, value):
    from scripts.devcontainer import managed_workspace_rebind as rebind

    permit, model, mounts, host_mounts = existing
    tampered = deepcopy(model)
    tampered['services']['workspace'][field] = value
    with pytest.raises(ValueError):
        rebind.qualified_editor_model(
            tampered, model, permit, mounts, host_mounts, host_root=ROOT, existing_user='vscode'
        )
    assert (
        rebind.qualified_editor_model(
            model, deepcopy(model), permit, mounts, host_mounts, host_root=ROOT, existing_user='vscode'
        )['services']['workspace']
        == model['services']['workspace']
    )


def test_editor_readback_mode_does_not_write_mutable_generated_file(monkeypatch, capsys):
    import json

    from scripts.devcontainer import portable_docker

    model = {'name': PROJECT, 'services': {'workspace': {'image': IMAGE}}}
    writes = []
    monkeypatch.setattr(portable_docker, 'write_editor', writes.append)
    portable_docker.emit_editor_model(model, '2')
    assert json.loads(capsys.readouterr().out) == model and writes == []
    portable_docker.emit_editor_model(model, '1')
    assert writes == [model]
    with pytest.raises(ValueError):
        portable_docker.emit_editor_model(model, 'foreign')


@pytest.mark.parametrize(
    'fault', ['', 'issuer-busy', 'ssh-busy', 'pending-after-stop', 'native-active', 'commit-failed',
              'ssh-unavailable-stale', 'ssh-unavailable-live', 'ssh-busy-after-commit']
)
def test_installed_rebind_quiesces_exact_existing_units_before_single_commit(existing, monkeypatch, tmp_path, fault):
    from dataclasses import asdict
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer import managed_workspace_rebind as rebind
    from scripts.devcontainer import managed_workspace_rebind_installer as installer
    from scripts.devcontainer.managed_issuer_host_controller import RuntimeBinding

    permit, model, mounts, host_mounts = existing
    permit.source_sha = 'd' * 40
    permit.expires_at = datetime.now(UTC) + timedelta(hours=1)
    permit.evidence_ref = 'e' * 64
    old = RuntimeBinding('1' * 64, '2' * 64, '3' * 64, '4' * 64)
    new = RuntimeBinding('5' * 64, '6' * 64, '7' * 64, '4' * 64)
    current = [old]
    state = ['active']
    controls = []
    composed = []
    suffix = PROJECT[-16:]
    units = ('kaori-managed-issuer-' + suffix + '.service', 'kaori-managed-ssh-evidence-' + suffix + '.service')
    native = 'kaori-managed-native-source-owner-' + suffix + '.service'

    class Host:
        def __init__(self):
            self.permit, self.pin = permit, b'0' * 32
            self.context, self.directory = 'fixture', tmp_path

        def runtime(self):
            return current[0]

        def qualify(self):
            return 'QUALIFIED'

        def prepared_idle(self):
            return fault != 'issuer-busy' and not (fault == 'pending-after-stop' and state[0] == 'inactive')

        def report_status(self, value):
            assert value == 'ATTENTION_REQUIRED'

        def invoke(self, args):
            assert args[0] == 'ps'
            return b''

    class SSH:
        def runtime(self):
            return current[0]

        def observe(self):
            if fault.startswith('ssh-unavailable'):
                raise ValueError('publication selection unavailable')
            return {'request': {} if fault == 'ssh-busy' or (
                fault == 'ssh-busy-after-commit' and current[0] == new
            ) else None}

        def status(self, observation, value):
            assert observation['request'] is None and value == 'attention'

        def rebind_idle(self):
            if fault == 'ssh-unavailable-live':
                raise ValueError('live request')
            return {'state': 'inactive'}

    host = Host()

    def control(op, selected):
        assert selected == units
        controls.append(op)
        state[0] = 'inactive' if op == 'stop' else 'active'

    def compose(actual, plan):
        assert actual is host and state[0] == 'inactive'
        composed.append(plan)
        if fault == 'commit-failed':
            raise RuntimeError('synthetic partial attempt')
        current[0] = new

    def wire(actual, portable, packet, commit):
        assert actual is host
        answer = commit()
        return {
            'state': 'workspace_rebound',
            'binding': asdict(answer),
            'execution_authorized': False,
            'mutation_authorized': False,
        }

    monkeypatch.setattr(installer, 'HostService', Host)
    monkeypatch.setattr(installer, 'ROOT', tmp_path)
    monkeypatch.setattr(
        installer.subprocess,
        'check_output',
        lambda args, **kwargs: 'kaori/review/staging-uat\n' if args[1] == 'symbolic-ref' else '',
    )
    monkeypatch.setattr(installer.subprocess, 'run', lambda *a, **k: None)
    monkeypatch.setattr(installer, 'controller_activation_ready', lambda *a: True)
    monkeypatch.setattr(installer, 'read_existing_host_pin', lambda *a: host.pin)
    monkeypatch.setattr(installer, 'read_controller_permit', lambda *a, **k: permit)
    monkeypatch.setattr(installer, 'signed_permit', lambda *a: b'fixture')
    monkeypatch.setattr(installer, 'ssh_service', lambda *a: SSH())
    monkeypatch.setattr(
        installer,
        'active_state',
        lambda unit: ('active' if fault == 'native-active' else 'inactive') if unit == native else state[0],
    )
    monkeypatch.setattr(installer, 'control', control)
    monkeypatch.setattr(installer, 'compose_rebind', compose)
    monkeypatch.setattr(installer, 'invoke_locked_operator', wire)
    monkeypatch.setattr(
        installer.runpy,
        'run_path',
        lambda *a: {
            'ensure_canonical_editor_ingress': lambda *a: None,
            'preflight': lambda: ('fixture', 'socket', 'd' * 64, permit.source_sha),
        },
    )
    monkeypatch.setattr(
        rebind,
        'runtime',
        lambda *a: (
            current[0],
            {
                'Mounts': mounts,
                'HostConfig': {'Mounts': host_mounts},
                'Config': {'User': 'vscode'},
            },
        ),
    )
    monkeypatch.setattr(rebind, 'public_pin', lambda *a: host.pin)
    monkeypatch.setattr(rebind, 'editor_config', lambda *a: (model, 'f' * 64))
    monkeypatch.setattr(rebind, 'rebind_model', lambda *a, **k: model)
    monkeypatch.setattr(rebind, 'require_mailbox', lambda *a: None)
    if fault and fault != 'ssh-unavailable-stale':
        with pytest.raises(ValueError):
            installer.perform(host, approved_project=PROJECT, approved_source=permit.source_sha)
    else:
        installer.perform(host, approved_project=PROJECT, approved_source=permit.source_sha)
    if fault in ('issuer-busy', 'ssh-busy', 'native-active', 'ssh-unavailable-live'):
        assert controls == [] and composed == []
    elif fault == 'pending-after-stop':
        assert controls == ['stop', 'start'] and composed == []
    elif fault in ('commit-failed', 'ssh-busy-after-commit'):
        assert controls == ['stop'] and len(composed) == 1
    else:
        assert controls == ['stop', 'start'] and len(composed) == 1


@pytest.mark.parametrize(
    'fault', ['', 'unexpired', 'future', 'malformed', 'fresh-ready', 'wrong-scope', 'future-heartbeat']
)
def test_independent_rebind_idle_proof_distinguishes_expired_request_from_live_admission(fault):
    from datetime import UTC, datetime, timedelta

    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import managed_ssh_rebind_idle as idle

    now = datetime(2027, 1, 1, 7, 18, tzinfo=UTC)
    request = {
        'schema': 'kaori.local.managed_ssh_evidence_request.v1',
        'purpose': 'prepare-public-ssh-evidence',
        'state': 'requested',
        'connection_id': 2,
        'requested_at': (now - timedelta(hours=1)).isoformat(),
        'expires_at': (now - timedelta(minutes=50)).isoformat(),
    }
    status = {
        'schema': 'kaori.local.managed_ssh_controller_status.v1',
        'project': PROJECT,
        'connection_id': 2,
        'deployment_ref': 'd' * 64,
        'key_sha256': 'e' * 64,
        'plan_ref': 'f' * 64,
        'install_ref': '1' * 64,
        'source_sha': '2' * 40,
        'job_image': IMAGE,
        'status': 'idle',
        'observed_at': (now - timedelta(hours=1)).isoformat(),
    }
    if fault == 'unexpired':
        request['requested_at'] = (now - timedelta(minutes=1)).isoformat()
        request['expires_at'] = (now + timedelta(minutes=9)).isoformat()
    elif fault == 'future':
        request['requested_at'] = (now + timedelta(minutes=1)).isoformat()
        request['expires_at'] = (now + timedelta(minutes=9)).isoformat()
    elif fault == 'malformed':
        request.pop('expires_at')
    elif fault == 'fresh-ready':
        status['observed_at'] = now.isoformat()
        status['status'] = 'ready'
    elif fault == 'wrong-scope':
        status['project'] = 'foreign'
    elif fault == 'future-heartbeat':
        status['observed_at'] = (now + timedelta(seconds=1)).isoformat()
    kwargs = dict(events=[request], marker=canonical_statement(status), project=PROJECT, connection_id=2, now=now)
    if fault and fault != 'ssh-unavailable-stale':
        with pytest.raises(ValueError):
            idle.require_inactive(**kwargs)
    else:
        assert idle.require_inactive(**kwargs) == {'state': 'inactive'}


@pytest.mark.parametrize(('mode', 'locks', 'expected'), [
    ('editor-config-readback', True, 0),
    ('editor-config-readback', False, 1),
    ('editor-config', False, 0),
    ('config', False, 1),
])
def test_editor_readback_shell_guard_only_allows_sanitized_projection(tmp_path, mode, locks, expected):
    import os
    import subprocess
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'scripts/devcontainer/fresh-compose.sh'
    wrapper = tmp_path / 'fresh-compose.sh'
    wrapper.write_bytes(source.read_bytes())
    state = tmp_path / '.kaori-dev/fresh' / PROJECT
    state.mkdir(parents=True)
    (state / 'web-port').write_text('5443')
    (tmp_path / '.env').touch()
    for lock in (state / 'lifecycle.lock', state.parent / 'lifecycle.lock'):
        lock.touch()
    (tmp_path / 'fresh-common.sh').write_text("""
root="$HOME"
image=fixture
abort() { echo "$*" >&2; exit 1; }
fresh_context() { project="$1"; state="$HOME/.kaori-dev/fresh/$project"; }
require_native_target() { :; }
require_native_db_credentials() { :; }
docker_local() { printf 'SANITIZED_MODE=%s\n' "${KAORI_PORTABLE_EDITOR:-none}"; }
""")
    command = 'exec 8>"$HOME/.kaori-dev/fresh/lifecycle.lock"; exec 9>"$HOME/.kaori-dev/fresh/$KAORI_PORTABLE_PROJECT/lifecycle.lock"; ' if locks else ''
    command += 'exec bash "$1" "$KAORI_PORTABLE_PROJECT" "$2"'
    run = subprocess.run(
        ['bash', '-c', command, '_', str(wrapper), mode],
        env={**os.environ, 'HOME': str(tmp_path), 'KAORI_PORTABLE_PROJECT': PROJECT, 'KAORI_PORTABLE_EDITOR': '2'},
        capture_output=True, text=True,
    )
    assert run.returncode == expected
    if not expected:
        assert run.stdout.strip() == ('SANITIZED_MODE=2' if locks else 'SANITIZED_MODE=1')
    else:
        assert 'SANITIZED_MODE' not in run.stdout


@pytest.mark.parametrize('fault', ['', 'writer-in-flight', 'marker-changed'])
def test_maintenance_idle_read_serializes_existing_request_writer(monkeypatch, tmp_path, fault):
    from datetime import UTC, datetime

    from app.extensions.db import db
    from app.infrastructure_automation import managed_ssh_evidence_status as status
    from app.infrastructure_automation import security_review
    from app.infrastructure_automation.kubernetes import inventory_document
    from scripts.devcontainer import managed_ssh_rebind_idle as idle

    calls = []

    def barrier():
        calls.append('lock')
        if fault == 'writer-in-flight':
            raise ValueError('lock unavailable')

    def get(*args, **kwargs):
        calls.append('connection')
        return SimpleNamespace(environment='development')

    def scalars(*args, **kwargs):
        calls.append('audit')
        return []

    def marker(*args):
        calls.append('marker')
        return b'changed' if fault == 'marker-changed' and calls.count('marker') == 2 else None

    monkeypatch.setattr(idle.subprocess, 'check_output', lambda args, **kwargs: 'a' * 40 if args[1] == 'rev-parse' else '')
    monkeypatch.setattr(security_review, 'begin_security_review_transaction', barrier)
    monkeypatch.setattr(inventory_document, 'is_source_only_inventory_preparation', lambda _: True)
    monkeypatch.setattr(db.session, 'get', get)
    monkeypatch.setattr(db.session, 'scalars', scalars)
    monkeypatch.setattr(db.session, 'rollback', lambda: calls.append('rollback'))
    monkeypatch.setattr(status, 'controller_marker', marker)
    monkeypatch.setattr(status, 'DIRECTORY', tmp_path)
    packet = {'schema': 'kaori.automation.managed_ssh_rebind_idle.v1',
              'project': PROJECT, 'source': 'a' * 40, 'connection_id': 2}
    if fault:
        with pytest.raises(ValueError):
            idle.observe(packet, now=datetime.now(UTC))
    else:
        assert idle.observe(packet, now=datetime.now(UTC)) == {'state': 'inactive'}
    if fault == 'writer-in-flight':
        assert calls == ['lock', 'rollback']
    else:
        assert calls == ['lock', 'connection', 'audit', 'marker', 'marker', 'rollback']
