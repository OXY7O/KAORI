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
