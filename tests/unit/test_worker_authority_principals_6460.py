"""Protected deployment principal appointments and exact read-only proof binding."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import worker_authority_principals as svc

NOW = datetime(2026, 12, 26, tzinfo=UTC)
PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
CLUSTER = '12345678-1234-4321-8765-123456789abc'
SOURCE = 'b' * 40


def fixture():
    keys = {role: Ed25519PrivateKey.generate() for role in ('reviewer', 'observer', 'provenance')}
    plan = svc.PrincipalAppointment(
        PROJECT,
        CLUSTER,
        2,
        SOURCE,
        keys['reviewer'].public_key().public_bytes_raw(),
        keys['observer'].public_key().public_bytes_raw(),
        keys['provenance'].public_key().public_bytes_raw(),
        '1' * 64,
        '2' * 64,
        b'3' * 32,
        b'4' * 32,
    )
    return plan, keys


def test_role_ids_are_bound_to_real_public_keys_and_distinct_native_custody():
    plan, _ = fixture()
    policy = svc.authority_policy(plan)
    assert policy.project == PROJECT
    assert len({policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id, policy.custodian_id}) == 4
    assert min(policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id, policy.custodian_id) >= 2**32
    assert policy.review_root == plan.review_root and policy.runtime_root == plan.runtime_root
    other = replace(plan, observer_key=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
    assert svc.authority_policy(other).observer_id != policy.observer_id
    assert svc.authority_policy(other).reviewer_id == policy.reviewer_id
    assert svc.authority_policy(other).custodian_id == policy.custodian_id


@pytest.mark.parametrize(
    'defect', ['duplicate', 'custody_same', 'same_root', 'project', 'cluster', 'connection', 'source']
)
def test_appointment_refuses_invalid_or_ambiguous_principals(defect):
    p, _ = fixture()
    p = {
        'duplicate': replace(p, observer_key=p.reviewer_key),
        'custody_same': replace(p, measurement_identity_ref=p.review_identity_ref),
        'same_root': replace(p, runtime_root=p.review_root),
        'project': replace(p, project='other'),
        'cluster': replace(p, cluster='other'),
        'connection': replace(p, connection_id=True),
        'source': replace(p, source_revision='main'),
    }[defect]
    with pytest.raises(ValueError):
        svc.authority_policy(p)


@pytest.mark.parametrize(
    'defect',
    [
        None,
        'wrong-role',
        'wrong-content',
        'wrong-nonce',
        'wrong-appointment',
        'expired',
        'wrong-key',
        'wrong-action',
        'tampered',
    ],
)
def test_exact_role_proof(defect):
    p, keys = fixture()
    ref = sha256(b'fixed current ledger read').hexdigest()
    nonce = 'c' * 64
    statement = svc.role_statement(
        p,
        role='reviewer',
        operation='read-ledger',
        content_ref=ref,
        nonce=nonce,
        issued_at=NOW,
        expires_at=NOW + timedelta(seconds=30),
    )
    signature = keys['observer' if defect == 'wrong-key' else 'reviewer'].sign(statement)
    if defect == 'tampered':
        signature = b'0' * 64
    if defect == 'wrong-appointment':
        p = replace(p, connection_id=3)
    now = NOW + timedelta(seconds=31 if defect == 'expired' else 1)
    actual = svc.verify_role_proof(
        p,
        statement,
        signature,
        role='observer' if defect == 'wrong-role' else 'reviewer',
        operation='observe-worker' if defect == 'wrong-action' else 'read-ledger',
        content_ref='d' * 64 if defect == 'wrong-content' else ref,
        nonce='e' * 64 if defect == 'wrong-nonce' else nonce,
        now=now,
    )
    assert actual is (defect is None)


def test_appointment_is_create_only_and_bound_to_exact_approval(tmp_path):
    p, _ = fixture()
    path = tmp_path / 'appointment.json'
    native = (p.review_identity_ref, p.measurement_identity_ref, p.review_root, p.runtime_root)
    with pytest.raises(ValueError):
        svc.register_appointment(path, p, verified_native=native, approved_fingerprint='0' * 64)
    assert not path.exists()
    svc.register_appointment(path, p, verified_native=native, approved_fingerprint=svc.appointment_fingerprint(p))
    assert svc.parse_appointment(path.read_bytes()) == p
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises((ValueError, FileExistsError)):
        svc.register_appointment(path, p, verified_native=native, approved_fingerprint=svc.appointment_fingerprint(p))
    assert svc.parse_appointment(path.read_bytes()) == p


def test_authenticated_ledger_port_reads_only_current_registered_connection_and_rolls_back(monkeypatch):
    from types import SimpleNamespace

    from app.bootstrap import worker_authority_ledger_operator as transport
    from app.infrastructure_automation import remote_activation_request as activation
    from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
    from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent
    from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger

    now = NOW + timedelta(seconds=1)
    p, keys = fixture()
    native = (p.review_identity_ref, p.measurement_identity_ref, p.review_root, p.runtime_root)
    intent = SourceOnlyActivationIntent(
        2, 7, SOURCE_CANDIDATE_SHA, 'sha256:' + 'a' * 64, 'b' * 64, 'c' * 64, 'd' * 64, NOW + timedelta(minutes=1)
    )
    req = activation._record(intent, issued_at=NOW - timedelta(seconds=1), expires_at=intent.expires_at)
    ack = activation._ack_record(req, checker_id=9, acknowledged_at=NOW)
    ledger = RemoteRuntimeLedger(intent, req, ack, intent.expires_at)
    calls = []
    monkeypatch.setattr(transport, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(transport, 'begin_security_review_transaction', lambda: calls.append('begin'))
    monkeypatch.setattr(
        transport,
        'db',
        SimpleNamespace(
            session=lambda: SimpleNamespace(
                in_transaction=lambda: False,
                new=set(),
                dirty=set(),
                deleted=set(),
                rollback=lambda: calls.append('rollback'),
            )
        ),
    )
    monkeypatch.setattr(
        transport, 'discover_current_runtime_ledger', lambda *, connection_id: (calls.append(connection_id), ledger)[1]
    )
    nonce = 'e' * 64
    statement = svc.role_statement(
        p,
        role='reviewer',
        operation='read-ledger',
        content_ref=transport.ledger_read_ref(p),
        nonce=nonce,
        issued_at=NOW,
        expires_at=NOW + timedelta(seconds=30),
    )
    sig = keys['reviewer'].sign(statement)
    params: dict[str, Any] = dict(
        project=p.project,
        cluster=p.cluster,
        connection_id=2,
        verified_native=native,
        nonce=nonce,
        statement=statement,
        signature=sig,
        clock=lambda: now,
    )
    raw = transport.read_bound_ledger(**params)
    assert raw is not None
    assert transport.decode_bound_ledger(raw, appointment=p, nonce=nonce, now=now) == ledger
    assert transport.decode_bound_ledger(raw, appointment=p, nonce='f' * 64, now=now) is None
    assert transport.decode_bound_ledger(raw, appointment=p, nonce=nonce, now=NOW + timedelta(minutes=2)) is None
    assert calls == ['begin', 2, 'rollback']
    calls.clear()
    assert transport.read_bound_ledger(**{**params, 'signature': keys['observer'].sign(statement)}) is None
    assert calls == []


def test_authenticates_exact_registry_and_observation_payloads():
    from scripts.devcontainer.worker_authority_observation import (
        ObservedDeploymentWorker,
        VerifiedRegistryWorker,
        WorkerRelease,
    )

    p, keys = fixture()
    release = WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64, 'b' * 40, 'sha256:' + 'c' * 64, 'linux/amd64'
    )
    proof = VerifiedRegistryWorker(release, 'd' * 64, NOW, NOW + timedelta(minutes=2))
    worker = ObservedDeploymentWorker(
        release,
        PROJECT,
        'automation@fixture',
        'e' * 64,
        release.source_revision,
        NOW,
        [],
        {'automation-worker': {'Id': 'e' * 64}},
    )
    selector = {'connection_id': 2, 'request_fingerprint': 'f' * 64}

    def signed(role, operation, ref, nonce):
        msg = svc.role_statement(
            p,
            role=role,
            operation=operation,
            content_ref=ref,
            nonce=nonce,
            issued_at=NOW,
            expires_at=NOW + timedelta(seconds=30),
        )
        return svc.RoleProof(msg, keys[role].sign(msg), nonce)

    obs = signed('observer', 'observe-worker', svc.observer_content_ref(selector, worker), '1' * 64)
    reg = signed('provenance', 'verify-registry', svc.registry_content_ref(proof), '2' * 64)
    callbacks = svc.authenticated_evidence_ports(
        p,
        observer_proof=obs,
        observer_nonce='1' * 64,
        registry_proofs=(reg,),
        registry_nonces=('2' * 64,),
        clock=lambda: NOW,
    )
    policy = svc.authority_policy(p)
    assert callbacks.observer(policy, selector, worker)
    assert callbacks.provenance(policy, proof)
    assert not callbacks.observer(policy, {**selector, 'connection_id': 3}, worker)
    assert not callbacks.provenance(policy, replace(proof, evidence_ref='9' * 64))
    assert not callbacks.observer(replace(policy, observer_id=999), selector, worker)


def test_appointment_job_is_networkless_and_mounts_only_public_custody_and_new_private_state():
    from scripts.devcontainer.portable_worker_principal_setup import principal_job

    args = principal_job(
        project=PROJECT,
        cluster=CLUSTER,
        source=SOURCE,
        native_source='a' * 40,
        image='sha256:' + 'f' * 64,
        connection_id=2,
        checkout='/workspace/source',
    )
    assert args[args.index('--network') + 1] == 'none'
    assert '--read-only' in args and '--cap-drop' in args and '--pull' in args and 'never' in args
    mounts = [args[i + 1] for i, v in enumerate(args) if v == '--mount']
    assert all('docker.sock' not in item and '/identities/' not in item and 'postgres' not in item for item in mounts)
    assert len([m for m in mounts if 'worker-custody-provision' in m]) == 2
    assert all(m.endswith(',readonly') for m in mounts if 'worker-custody-provision' in m)
    assert len([m for m in mounts if 'worker-deployment-principals' in m and 'readonly' not in m]) == 1


def test_create_only_local_role_identity_compartments(tmp_path):
    from cryptography.hazmat.primitives import serialization

    from scripts.devcontainer.worker_principal_install import create_role_appointment

    native = ('1' * 64, '2' * 64, b'3' * 32, b'4' * 32)
    p = create_role_appointment(
        tmp_path, project=PROJECT, cluster=CLUSTER, connection_id=2, source_revision=SOURCE, verified_native=native
    )
    assert svc.parse_appointment((tmp_path / 'registration' / 'appointment.json').read_bytes()) == p
    for role in ('reviewer', 'observer', 'provenance'):
        f = tmp_path / role / 'identity.pem'
        assert f.stat().st_mode & 0o777 == 0o600
        private = serialization.load_pem_private_key(f.read_bytes(), password=None)
        assert isinstance(private, Ed25519PrivateKey)
        assert private.public_key().public_bytes_raw() == getattr(p, role + '_key')
    with pytest.raises(ValueError):
        create_role_appointment(
            tmp_path, project=PROJECT, cluster=CLUSTER, connection_id=2, source_revision=SOURCE, verified_native=native
        )
