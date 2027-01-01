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
    if fault:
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
    'fault', ['', 'issuer-busy', 'ssh-busy', 'pending-after-stop', 'native-active', 'commit-failed']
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
            return {'request': {} if fault == 'ssh-busy' else None}

        def status(self, observation, value):
            assert observation['request'] is None and value == 'attention'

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
    if fault:
        with pytest.raises(ValueError):
            installer.perform(host, approved_project=PROJECT, approved_source=permit.source_sha)
    else:
        installer.perform(host, approved_project=PROJECT, approved_source=permit.source_sha)
    if fault in ('issuer-busy', 'ssh-busy', 'native-active'):
        assert controls == [] and composed == []
    elif fault == 'pending-after-stop':
        assert controls == ['stop', 'start'] and composed == []
    elif fault == 'commit-failed':
        assert controls == ['stop'] and len(composed) == 1
    else:
        assert controls == ['stop', 'start'] and len(composed) == 1
