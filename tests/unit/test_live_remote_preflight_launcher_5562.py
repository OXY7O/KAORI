"""Exact live launcher admission, source and one-use enter/close contract."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from scripts.devcontainer import result_live_launcher as live


@pytest.fixture
def deployment():
    return live.LiveResultDeployment(
        'kaori-dev-fresh-vscode-' + 'a' * 16, 2, 'b' * 40, 'sha256:' + 'c' * 64, 'd' * 64, 'sha256:' + 'e' * 64
    )


def test_exact_plan_fingerprint(deployment):
    assert live.decode(deployment.encode()) == deployment
    for changed in (
        replace(deployment, connection_id=3),
        replace(deployment, source='a' * 40),
        replace(deployment, gate_image='sha256:' + 'f' * 64),
        replace(deployment, controller_image='sha256:' + '1' * 64),
    ):
        assert changed.fingerprint != deployment.fingerprint
    with pytest.raises(ValueError):
        live.decode(deployment.encode() + b' ')
    with pytest.raises(ValueError):
        replace(deployment, gate_image='fixture:latest').encode()


@pytest.mark.parametrize(
    'fail', ['none', 'missing_callback', 'pin_drift', 'unknown_commit', 'gate_close', 'artifact_failure', 'probe_close']
)
def test_live_factory_runs_only_after_delivery_callback_and_closes(monkeypatch, deployment, fail):
    from app.bootstrap.result_transaction_operator import OwnerOutcome
    from scripts.devcontainer import (
        result_controller_attempt,
        result_controller_binding,
        worker_evidence_launcher,
        worker_result_network,
    )

    trace = []
    controller = SimpleNamespace(
        transport=object(), current=lambda: True, close=lambda: trace.append('probe-close') or fail != 'probe_close'
    )
    monkeypatch.setattr(live, 'read_admitted_plan', lambda *_: deployment)

    def qualify(*_):
        trace.append('qualified')
        if fail == 'artifact_failure':
            raise ValueError

    monkeypatch.setattr(live, 'qualify_artifacts', qualify)
    pins = iter(['a' * 64, 'b' * 64 if fail == 'pin_drift' else 'a' * 64])
    monkeypatch.setattr(live, 'broker_pin', lambda *_: next(pins))
    monkeypatch.setattr(result_controller_binding, 'prepare_result_controller_binding', lambda *_: controller)
    monkeypatch.setattr(live, 'exact_gate_binding', lambda *_: object())

    class Gate:
        def __init__(self, *_):
            pass

        def __enter__(self):
            trace.append('gate-open')
            return self

        def __exit__(self, *_):
            trace.append('gate-close')
            if fail == 'gate_close':
                raise ValueError

    monkeypatch.setattr(worker_result_network, 'ResultNetworkGate', Gate)

    def prepare(*args, **kw):
        trace.append('attempt')
        assert kw['broker_pin'] == 'a' * 64
        return object()

    monkeypatch.setattr(result_controller_attempt, 'prepare_result_attempt', prepare)

    def deliver(*_, **kw):
        trace.append('registry-ready')
        if fail != 'missing_callback':
            kw['prepare_result']()
        return OwnerOutcome('commit-unknown' if fail == 'unknown_commit' else 'committed')

    monkeypatch.setattr(worker_evidence_launcher, 'main', deliver)
    if fail in ('missing_callback', 'pin_drift', 'gate_close', 'artifact_failure', 'probe_close'):
        with pytest.raises(ValueError):
            live.run(deployment.project, deployment.connection_id)
    else:
        assert live.run(deployment.project, deployment.connection_id) == (fail == 'none')
    if fail in ('none', 'unknown_commit', 'gate_close', 'probe_close'):
        assert trace == ['qualified', 'registry-ready', 'gate-open', 'attempt', 'gate-close', 'probe-close']
    elif fail == 'artifact_failure':
        assert trace == ['qualified', 'probe-close']
    else:
        assert trace == ['qualified', 'registry-ready', 'probe-close']


@pytest.mark.parametrize('wrong_name', [False, True])
def test_qualify_running_controller_resolves_exact_container_id(monkeypatch, deployment, wrong_name):
    import json
    from hashlib import sha256

    from scripts.devcontainer import result_controller_tooling, result_gate_artifact, worker_result_network

    deployment = replace(deployment, package_inventory_sha256=sha256(b'').hexdigest())
    workspace = 'sha256:' + '9' * 64
    name = 'kaori-portable-operator-' + deployment.project.rsplit('-', 1)[1]
    container_id = '8' * 64

    def inspect_image(ref):
        return {
            'Id': {
                'gate': deployment.gate_image,
                deployment.gate_image: deployment.gate_image,
                deployment.controller_image: deployment.controller_image,
                deployment.project + '-workspace:latest': workspace,
            }.get(ref, 'sha256:' + '7' * 64)
        }

    def docker(*args):
        if args == ('container', 'inspect', '--format', '{{.Id}}', name):
            return container_id
        if args == ('volume', 'inspect', deployment.project + '-issuer-authority'):
            return json.dumps(
                [
                    {
                        'Name': deployment.project + '-issuer-authority',
                        'Scope': 'local',
                        'Driver': 'local',
                        'Options': None,
                        'Labels': {'org.kaori.issuer-authority.project': deployment.project},
                    }
                ]
            )
        assert args == ('container', 'inspect', container_id)
        return json.dumps(
            [
                {
                    'Id': container_id,
                    'Name': '/' + ('other' if wrong_name else name),
                    'Image': deployment.controller_image,
                    'Mounts': [
                        {
                            'Type': 'volume',
                            'Name': deployment.project + '-issuer-authority',
                            'Destination': '/run/kaori/issuer-authority',
                            'Driver': 'local',
                            'RW': False,
                        }
                    ],
                }
            ]
        )

    monkeypatch.setattr(result_gate_artifact, '_inspect', inspect_image)
    monkeypatch.setattr(result_gate_artifact, 'qualify_gate_image', lambda *_: True)
    monkeypatch.setattr(result_controller_tooling, 'qualify_image', lambda *_: True)
    monkeypatch.setattr(live.subprocess, 'check_output', lambda *_, **__: b'')
    from app.security import authority_files

    monkeypatch.setattr(authority_files, 'read_authority_file', lambda *_: b'a' * 64)
    monkeypatch.setattr(worker_result_network, '_docker', docker)
    if wrong_name:
        with pytest.raises(ValueError):
            live.qualify_artifacts(deployment, SimpleNamespace(image=workspace))
    else:
        live.qualify_artifacts(deployment, SimpleNamespace(image=workspace))


@pytest.mark.parametrize('wrong_name', [False, True])
def test_exact_gate_resolves_network_id_before_inspection(monkeypatch, deployment, wrong_name):
    import json

    from scripts.devcontainer import worker_result_network

    name = deployment.project + '_default'
    network_id, provider_id = '9' * 64, '8' * 64

    def docker(*args):
        if args[0] == 'ps':
            return provider_id
        if args == ('network', 'inspect', '--format', '{{.Id}}', name):
            return network_id
        if args == ('network', 'inspect', network_id):
            return json.dumps([{'Id': network_id, 'Name': 'other' if wrong_name else name}])
        assert args == ('container', 'inspect', provider_id)
        return json.dumps([{'Id': provider_id, 'NetworkSettings': {'Networks': {name: {'IPAddress': '172.18.0.2'}}}}])

    monkeypatch.setattr(worker_result_network, '_docker', docker)
    monkeypatch.setattr(worker_result_network.GateBinding, 'verify_provider', lambda self: self.validate())
    if wrong_name:
        with pytest.raises(ValueError):
            live.exact_gate_binding(deployment)
    else:
        binding = live.exact_gate_binding(deployment)
        assert binding.network_id == network_id and binding.provider_id == provider_id


@pytest.mark.parametrize(
    'change', ['none', 'wrong_name', 'wrong_label', 'wrong_driver', 'wrong_scope', 'options', 'missing']
)
def test_public_issuer_volume_must_preexist_and_match_project(change, deployment):
    from scripts.devcontainer.result_live_launcher import qualify_public_issuer_volume

    name = deployment.project + '-issuer-authority'
    row = {
        'Name': name,
        'Driver': 'local',
        'Scope': 'local',
        'Options': None,
        'Labels': {'org.kaori.issuer-authority.project': deployment.project},
    }
    if change == 'wrong_name':
        row['Name'] = 'foreign'
    elif change == 'wrong_label':
        row['Labels']['org.kaori.issuer-authority.project'] = 'foreign'
    elif change == 'wrong_driver':
        row['Driver'] = 'foreign'
    elif change == 'wrong_scope':
        row['Scope'] = 'global'
    elif change == 'options':
        row['Options'] = {'device': '/foreign'}
    rows = [] if change == 'missing' else [row]
    assert qualify_public_issuer_volume(deployment.project, rows) == (change == 'none')


@pytest.mark.parametrize('change', ['none', 'missing', 'writable', 'foreign', 'bind', 'duplicate'])
def test_live_controller_requires_exact_readonly_public_issuer_mount(change, deployment):
    from scripts.devcontainer.result_live_launcher import qualify_public_issuer_mount

    row = {
        'Type': 'volume',
        'Name': deployment.project + '-issuer-authority',
        'Destination': '/run/kaori/issuer-authority',
        'RW': False,
        'Driver': 'local',
    }
    if change == 'writable':
        row['RW'] = True
    elif change == 'foreign':
        row['Name'] = 'foreign'
    elif change == 'bind':
        row['Type'] = 'bind'
    rows = [] if change == 'missing' else [row, dict(row)] if change == 'duplicate' else [row]
    assert qualify_public_issuer_mount(deployment.project, rows) == (change == 'none')
