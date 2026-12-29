"""Exact v4 native launch and independent capture replay; no live Docker targets."""

from dataclasses import asdict, replace
from datetime import timedelta
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_admission_4800 import _fixture
from test_remote_combined_technical_result_4800 import _binding
from test_remote_technical_signed_handoff_4800 import _NOW, _TARGETS

from app.infrastructure_automation.remote_combined_technical_admission import verify_combined_attempt_admission
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedStagedAttempt,
    _record,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    verify_lifecycle_observation,
)
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedKeyOffer,
    combined_key_offer_statement,
)
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer import worker_combined_technical_launch as service
from scripts.devcontainer.worker_authority_observation import selected_ee_release
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment
from scripts.devcontainer.worker_result_launch import launch_contract
from scripts.devcontainer.worker_result_network import GateBinding, expected_readback
from tests.integrations.test_worker_result_launch_5562 import inspection


def _key():
    return Ed25519PrivateKey.generate().public_key().public_bytes_raw()


@pytest.fixture
def prepared():
    release = selected_ee_release()
    binding = replace(_binding(), ee_digest=release.manifest_digest)
    observer = Ed25519PrivateKey.generate()
    appointment = PrincipalAppointment(
        'kaori-dev-fresh-vscode-' + 'a' * 16,
        str(uuid4()),
        binding.connection_id,
        'a' * 40,
        _key(),
        observer.public_key().public_bytes_raw(),
        _key(),
        'e' * 64,
        'f' * 64,
        _key(),
        _key(),
    )
    binding, evidence, *_ = _fixture(
        binding, observer=observer, observer_ref=service.observer_authority_ref(appointment)
    )
    profile, policy = combined_technical_source_policy_blobs()
    authority = CombinedControllerAuthority(
        CombinedTechnicalSourceReview(
            TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
        ),
        evidence,
        _key(),
        '8' * 64,
        appointment.reviewer_key,
        '9' * 64,
    )
    consumed = verify_combined_attempt_admission(
        binding=binding, targets=_TARGETS, evidence=evidence, consumed_at=_NOW + timedelta(seconds=1)
    )
    attempt = CombinedStagedAttempt(
        binding.job_public_id, payload_fingerprint(_record(binding, consumed, authority)), consumed
    )
    reservation = CombinedLaunchReservation(str(uuid4()), 'a' * 64)
    spec = service.combined_launch_contract(
        binding,
        project=appointment.project,
        checkout='/workspace/kaori',
        reservation=reservation,
        broker_pin='b' * 64,
        namespace='container:' + 'c' * 64,
        image_id=release.config_digest,
        image_env=('PATH=/usr/bin',),
    )
    gate = GateBinding(appointment.project, 'e' * 64, 'f' * 64, '172.30.0.2', 'sha256:' + '1' * 64, reservation.nonce)
    gate_row = {
        'Id': 'c' * 64,
        'Image': gate.image,
        'State': {'Running': True},
        'Config': {
            'Labels': {'kaori.result.egress-nonce': reservation.nonce},
            'User': '0:0',
            'Entrypoint': ['/bin/sh'],
            'Cmd': ['-c', 'exec sleep 210'],
            'Env': ['TZ=UTC'],
        },
        'HostConfig': {
            'Privileged': False,
            'ReadonlyRootfs': True,
            'CapDrop': ['ALL'],
            'CapAdd': ['CAP_NET_ADMIN'],
            'SecurityOpt': ['no-new-privileges:true'],
            'PidMode': '',
            'NetworkMode': gate.network_id,
        },
        'NetworkSettings': {'Networks': {appointment.project + '_default': {'NetworkID': gate.network_id}}},
        'Mounts': [],
    }
    start = _NOW + timedelta(seconds=2)
    now = _NOW + timedelta(seconds=3)
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw()
    offer = CombinedKeyOffer(
        public, key.sign(combined_key_offer_statement(binding, reservation.task_id, public, start, consumed.expires_at))
    )
    before = {
        'schema': 'kaori.automation.combined_closed_launch_capture.v1',
        'observed_at': (start - timedelta(milliseconds=500)).isoformat(),
        'binding': spec.binding_fingerprint,
        'gate': asdict(gate),
        'worker_row': inspection(spec),
        'gate_row': gate_row,
        'rules': expected_readback(()),
    }
    running_row = inspection(spec)
    running_row['State'].update(Status='running', Running=True, Pid=101)
    running = {
        **before,
        'schema': 'kaori.automation.combined_running_closed_capture.v1',
        'observed_at': now.isoformat(),
        'worker_row': running_row,
    }
    capture = {'schema': 'kaori.automation.combined_closed_offer_capture.v1', 'created': before, 'running': running}
    args = dict(
        binding=binding,
        targets=_TARGETS,
        authority=authority,
        attempt=attempt,
        appointment=appointment,
        observer=observer,
        spec=spec,
        gate=gate,
    )
    return args, reservation, offer, start, capture, now


def test_combined_launch_distinct_fixed_command_mounts_and_source_pin(prepared):
    args, reservation, _offer, _start, capture, _now = prepared
    spec, binding = args['spec'], args['binding']
    command = service.combined_create_args(binding, spec)
    assert 'scripts.devcontainer.worker_combined_technical_runtime' in command
    assert 'scripts.devcontainer.worker_result_runtime' not in command
    assert service.SOURCE_MOUNT in {m.target for m in spec.mounts}
    assert '/run/kaori/remote-preflight-source' not in {m.target for m in spec.mounts}
    assert service.AUTHORITY_MOUNT in {m.target for m in spec.mounts}
    authority_mount = next(m for m in spec.mounts if m.target == service.AUTHORITY_MOUNT)
    assert '/worker-combined-technical/attempts/' in authority_mount.cli()
    assert '/authority' in authority_mount.cli()
    assert 'kaori.result.operation=automation_kubespray_combined_technical_preflight' in command
    assert all('readonly' in m.cli() for m in spec.mounts)
    assert not any(
        x in ' '.join(command)
        for x in ('docker.sock', 'postgresql-runtime', '/reviewer/identity.pem', '/observer/identity.pem')
    )
    assert service.qualify_combined_container(spec, capture['created']['worker_row'], 'd' * 64, phase='created')
    old = launch_contract(
        project=spec.project,
        connection_id=spec.connection_id,
        checkout=spec.checkout,
        task_id=spec.task_id,
        launch_nonce=spec.launch_nonce,
        broker_pin=spec.broker_pin,
        namespace=spec.namespace,
        image_id=spec.image_id,
        image_env=spec.image_env,
    )
    assert not service.qualify_combined_container(spec, inspection(old), 'd' * 64, phase='created')
    assert not service.qualify_combined_container(old, inspection(old), 'd' * 64, phase='created')
    with pytest.raises(ValueError):
        service.combined_launch_contract(
            replace(binding, ee_digest='sha256:' + '0' * 64),
            project=spec.project,
            checkout=spec.checkout,
            reservation=reservation,
            broker_pin=spec.broker_pin,
            namespace=spec.namespace,
            image_id=spec.image_id,
            image_env=spec.image_env,
        )


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'old-schema',
        'worker-drift',
        'running-drift',
        'reversed-capture',
        'foreign-mount',
        'gate-drift',
        'gate-open',
        'stale-capture',
        'foreign-offer',
        'wrong-signer',
        'wrong-appointment',
        'foreign-binding',
    ],
)
def test_combined_observer_signs_only_exact_closed_native_capture(prepared, fault):
    args, reservation, offer, start, capture, now = prepared
    if fault == 'old-schema':
        capture['schema'] = 'kaori.automation.result_closed_launch_capture.v1'
    elif fault == 'worker-drift':
        capture['created']['worker_row']['HostConfig']['ReadonlyRootfs'] = False
    elif fault == 'running-drift':
        capture['running']['worker_row']['State']['Pid'] = 0
    elif fault == 'reversed-capture':
        capture['created']['observed_at'] = (start + timedelta(milliseconds=500)).isoformat()
    elif fault == 'foreign-mount':
        args['spec'] = replace(args['spec'], mounts=args['spec'].mounts[:-1])
    elif fault == 'gate-drift':
        capture['running']['gate_row']['HostConfig']['CapAdd'] = ['CAP_SYS_ADMIN']
    elif fault == 'gate-open':
        capture['running']['rules'] = expected_readback(
            (('172.30.0.2', 8200), ('192.168.1.2', 22), ('192.168.1.3', 22), ('192.168.1.4', 22)),
            cutoff=(now + timedelta(seconds=30)).replace(microsecond=0),
            timeout_seconds=29,
        )
    elif fault == 'stale-capture':
        capture['running']['observed_at'] = (now - timedelta(seconds=31)).isoformat()
    elif fault == 'foreign-offer':
        offer = replace(offer, signature=b'x' * 64)
    elif fault == 'wrong-signer':
        args['observer'] = Ed25519PrivateKey.generate()
    elif fault == 'wrong-appointment':
        args['appointment'] = replace(args['appointment'], source_revision='b' * 40)
    elif fault == 'foreign-binding':
        capture['running']['binding'] = '0' * 64
    proof = service.sign_combined_created(
        **args, identifier='d' * 64, reservation=reservation, offer=offer, started_at=start, capture=capture, now=now
    )
    assert (proof is not None) == (fault is None)
    if proof:
        assert verify_lifecycle_observation(
            args['binding'], args['attempt'], proof, reservation, args['authority'], phase='created', now=now
        )


@pytest.mark.parametrize(
    'fault', [None, 'wrong-worker', 'gate-present', 'remote-claim', 'old-capture', 'tampered-original']
)
def test_combined_observer_removal_after_expiry_requires_exact_fresh_absence(prepared, fault):
    args, reservation, offer, start, capture, now = prepared
    created = service.sign_combined_created(
        **args, identifier='d' * 64, reservation=reservation, offer=offer, started_at=start, capture=capture, now=now
    )
    assert created is not None
    now = args['attempt'].consumed.expires_at + timedelta(seconds=2)
    removed = {
        'schema': 'kaori.automation.combined_removed_capture.v1',
        'observed_at': now.isoformat(),
        'binding': args['spec'].binding_fingerprint,
        'worker_id': 'd' * 64,
        'gate_id': 'c' * 64,
        'worker_rows': [],
        'gate_rows': [],
        'remote_cessation_verified': False,
    }
    if fault == 'wrong-worker':
        removed['worker_id'] = '0' * 64
    elif fault == 'gate-present':
        removed['gate_rows'] = ['c' * 64]
    elif fault == 'remote-claim':
        removed['remote_cessation_verified'] = True
    elif fault == 'old-capture':
        now += timedelta(seconds=31)
    elif fault == 'tampered-original':
        capture['running']['rules'] = {}
    proof = service.sign_combined_removed(**args, created=created, created_capture=capture, removed=removed, now=now)
    assert (proof is not None) == (fault is None)
    if proof:
        assert verify_lifecycle_observation(
            args['binding'],
            args['attempt'],
            proof,
            reservation,
            args['authority'],
            phase='removed',
            now=now,
            original=created,
        )


@pytest.mark.parametrize('fault', [None, 'worker-second', 'provider-second', 'kernel-second', 'gate-second'])
def test_closed_capture_batches_two_independent_snapshots(prepared, monkeypatch, fault):
    """The protected host still reads worker, gate, provider and kernel twice."""
    import json
    from copy import deepcopy

    from scripts.devcontainer import worker_result_network as network_service

    args, _, _, _, captures, _ = prepared
    spec, binding = args['spec'], args['gate']
    worker_id = 'd' * 64
    gate_id = spec.namespace.removeprefix('container:')
    counters = {'network': 0, 'worker': 0, 'gate': 0, 'provider': 0, 'rules': 0, 'calls': 0}
    mode = 'created'

    def read_row(identifier):
        if identifier == worker_id:
            counters['worker'] += 1
            row = deepcopy(captures['created' if mode == 'created' else 'running']['worker_row'])
            if mode == 'running' and fault == 'worker-second' and counters['worker'] == 2:
                row['State']['Pid'] = 0
            return row
        if identifier == gate_id:
            counters['gate'] += 1
            row = deepcopy(captures['created']['gate_row'])
            if mode == 'running' and fault == 'gate-second' and counters['gate'] == 2:
                row['HostConfig']['ReadonlyRootfs'] = False
            return row
        assert identifier == binding.provider_id
        counters['provider'] += 1
        address = binding.provider_address
        if mode == 'running' and fault == 'provider-second' and counters['provider'] == 2:
            address = '172.30.0.99'
        return {
            'Id': identifier,
            'Config': {
                'Labels': {'com.docker.compose.project': binding.project, 'com.docker.compose.service': 'secret-store'}
            },
            'State': {'Running': True},
            'NetworkSettings': {
                'Networks': {binding.project + '_default': {'NetworkID': binding.network_id, 'IPAddress': address}}
            },
        }

    def docker(*argv, **_):
        counters['calls'] += 1
        if argv[:2] == ('network', 'inspect'):
            counters['network'] += 1
            assert argv[2:] == (binding.network_id,)
            return json.dumps(
                [
                    {
                        'Id': binding.network_id,
                        'Name': binding.project + '_default',
                        'Driver': 'bridge',
                        'Scope': 'local',
                        'Labels': {'com.docker.compose.project': binding.project},
                    }
                ]
            )
        if argv[:2] == ('container', 'inspect'):
            return json.dumps([read_row(identifier) for identifier in argv[2:]])
        assert argv[:3] == ('exec', gate_id, 'nft')
        counters['rules'] += 1
        result = expected_readback(())
        if mode == 'running' and fault == 'kernel-second' and counters['rules'] == 2:
            result = {}
        return json.dumps(result)

    monkeypatch.setattr(network_service, '_docker', docker)
    gate = network_service.ResultNetworkGate(binding)
    gate.identifier = gate_id
    created = service.capture_combined_created(spec, gate, worker_id)
    mode = 'running'
    counters = dict.fromkeys(counters, 0)
    if fault is not None:
        with pytest.raises(ValueError):
            service.capture_combined_opened(spec, gate, worker_id, created=created)
        return
    opened = service.capture_combined_opened(spec, gate, worker_id, created=created)
    assert opened['running']['worker_row']['State']['Running'] is True
    assert counters == {'network': 2, 'worker': 2, 'gate': 2, 'provider': 2, 'rules': 2, 'calls': 6}


def test_fresh_collect_mode_cannot_substitute_closed_worker(prepared):
    args, reservation, *_ = prepared
    spec, binding = args['spec'], args['binding']
    closed = service.combined_launch_contract(
        binding,
        project=spec.project,
        checkout=spec.checkout,
        reservation=reservation,
        broker_pin=spec.broker_pin,
        namespace=spec.namespace,
        image_id=spec.image_id,
        image_env=spec.image_env,
        split_receipt=True,
    )
    full = service.combined_launch_contract(
        binding,
        project=spec.project,
        checkout=spec.checkout,
        reservation=reservation,
        broker_pin=spec.broker_pin,
        namespace=spec.namespace,
        image_id=spec.image_id,
        image_env=spec.image_env,
        split_receipt=True,
        split_collect=True,
    )
    assert full.command[-1] == 'split-collect-v1'
    assert closed.command[-1] == 'split-receipt-v1'
    assert service.qualify_combined_container(full, inspection(full), 'd' * 64, phase='created')
    assert not service.qualify_combined_container(full, inspection(closed), 'd' * 64, phase='created')
    assert not service.qualify_combined_container(closed, inspection(full), 'd' * 64, phase='created')
    with pytest.raises(ValueError):
        service.combined_launch_contract(
            binding,
            project=spec.project,
            checkout=spec.checkout,
            reservation=reservation,
            broker_pin=spec.broker_pin,
            namespace=spec.namespace,
            image_id=spec.image_id,
            image_env=spec.image_env,
            split_collect=True,
        )


@pytest.mark.parametrize('fault', [None, 'before-binding', 'before-gate', 'after-binding', 'after-gate'])
def test_active_proof_binding_and_gate_overlap_both_sides(fault):
    from threading import Event
    from types import SimpleNamespace

    from scripts.devcontainer.worker_combined_technical_native_worker import CombinedNativeWorker

    worker = object.__new__(CombinedNativeWorker)
    hosts = object()
    nonce = 'a' * 64
    proof = object()
    calls = []
    phase = 'before'
    events = [Event(), Event()]

    def binding():
        calls.append((phase, 'binding'))
        events[0].set()
        assert events[1].wait(1)
        return fault != phase + '-binding'

    def gate(observed):
        assert observed is hosts
        calls.append((phase, 'gate'))
        events[1].set()
        assert events[0].wait(1)
        return fault != phase + '-gate'

    def read(value):
        nonlocal phase, events
        assert value == nonce and all(event.is_set() for event in events)
        calls.append(('proof', 'read'))
        phase = 'after'
        events = [Event(), Event()]
        return proof

    worker.current = binding
    worker.gate = SimpleNamespace(verify_active=gate)
    value = worker._read_active_proof(hosts, nonce, read)
    assert value is (proof if fault is None else None)
    assert set(calls[:2]) == {('before', 'binding'), ('before', 'gate')}
    if fault and fault.startswith('before'):
        assert len(calls) == 2
    else:
        assert calls[2] == ('proof', 'read')
        assert set(calls[3:]) == {('after', 'binding'), ('after', 'gate')}


@pytest.mark.parametrize('fault', [None, 'missing', 'duplicate', 'foreign', 'labels', 'driver', 'options'])
def test_public_volume_lookup_batches_all_exact_names(fault):
    import json

    from scripts.devcontainer import worker_combined_technical_native_worker as worker

    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    labels = {
        project + '-remote-combined-technical-source': {
            'org.kaori.remote-combined-technical-source.project': project,
            'org.kaori.remote-combined-technical-source.revision': worker.TECHNICAL_CANDIDATE_SHA,
        },
        project + '-issuer-authority': {'org.kaori.issuer-authority.project': project},
        project + '-automation-worker-authority': {
            'org.kaori.automation-worker-authority.project': project,
            'org.kaori.automation-worker-authority.purpose': 'independent-review',
        },
        worker.VOLUME: {},
    }
    rows = [
        {'Name': name, 'Driver': 'local', 'Scope': 'local', 'Options': None, 'Labels': v} for name, v in labels.items()
    ]
    if fault == 'missing':
        rows.pop()
    elif fault == 'duplicate':
        rows[-1] = rows[0]
    elif fault == 'foreign':
        rows[-1]['Name'] = 'other'
    elif fault == 'labels':
        rows[0]['Labels'] = {}
    elif fault == 'driver':
        rows[0]['Driver'] = 'other'
    elif fault == 'options':
        rows[0]['Options'] = {'device': 'unexpected'}

    calls = []

    def docker(*args):
        calls.append(args)
        assert args == ('volume', 'inspect', *labels)
        return json.dumps(list(reversed(rows)))

    assert worker.qualify_public_volumes(project, docker=docker) is (fault is None)
    assert calls == [('volume', 'inspect', *labels)]
