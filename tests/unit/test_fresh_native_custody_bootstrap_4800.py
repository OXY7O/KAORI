from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts import worker_custody_recovery as recovery
from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import provision_native_startup as native
from scripts.devcontainer.technical_custody_public import qualify_public_handoff

NOW = datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
CLUSTER = '11111111-1111-4111-8111-111111111111'
SOURCE = 'b' * 40
IMAGE = 'sha256:' + 'c' * 64


@pytest.fixture(scope='module')
def keys():
    return [rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for _ in range(10)]


def packet(keys, *, runtime=False, technical=False):
    required = recovery.purposes(runtime, technical)
    plan = recovery.exact_plan(PROJECT, CLUSTER, keys, runtime=runtime, technical=technical)
    return recovery.canonical(
        {
            'schema': recovery.schema(runtime, technical),
            'project': PROJECT,
            'cluster': CLUSTER,
            'source': SOURCE,
            'image': IMAGE,
            'plan_fingerprint': plan.fingerprint,
            'issued_at': NOW.isoformat(),
            'expires_at': (NOW + timedelta(minutes=15)).isoformat(),
            **{
                p + '_public_key': k.public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                ).decode('ascii')
                for p, k in zip(required, keys, strict=True)
            },
        }
    )


@pytest.fixture
def setup(keys, monkeypatch):
    binding = cohort.FreshCustodyBinding(PROJECT, CLUSTER, SOURCE, IMAGE)
    raws = (packet(keys[:2]), packet(keys[2:4], runtime=True), packet(keys[4:], technical=True))
    state = dict(binding=binding, raws=raws, now=NOW + timedelta(seconds=1), approval=None)
    ports = cohort.FreshCustodyReadPorts(
        lambda: state['binding'], lambda: state['raws'], lambda: state['now'], lambda: state['approval']
    )

    class Transport:
        endpoint = native.bootstrap.ENDPOINT
        namespace = ''

    transport = Transport()
    calls = []
    absent = dict(mounts={}, auth={}, policies=set())
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', PROJECT)
    monkeypatch.delenv('KAORI_SERVER_NATIVE_TARGET', raising=False)
    monkeypatch.setattr(native, '_require_current_cluster', lambda trans, cluster_id: None)
    monkeypatch.setattr(
        native.bootstrap,
        '_read_metadata',
        lambda trans, root, path: absent['mounts'] if path.endswith('/mounts') else absent['auth'],
    )
    monkeypatch.setattr(
        native.bootstrap,
        '_data',
        lambda trans, root, path: (
            {'policies': ['root']} if path.endswith('/lookup-self') else {} if path in absent['policies'] else None
        ),
    )

    def provision(**kwargs):
        plan = kwargs['plan']
        assert kwargs['authority_current'](plan.fingerprint)
        calls.append(plan)
        return {item.purpose: sha256(item.purpose.encode()).hexdigest() for item in plan.purposes}

    monkeypatch.setattr(native, 'provision_worker_custody', provision)
    return binding, raws, state, ports, transport, calls, absent


def prepare(setup):
    binding, _, state, ports, _, _, _ = setup
    result = cohort.prepare_fresh_custody_cohort(binding=binding, ports=ports)
    state['approval'] = result.fingerprint
    return result


def test_exact_cohort_uses_all_ten_independent_purposes(setup):
    value = prepare(setup)
    assert tuple(len(item.plan.purposes) for item in value.intakes) == (2, 2, 6)
    assert len({item.public_sha256 for intake in value.intakes for item in intake.plan.purposes}) == 10
    assert len(value.fingerprint) == 64
    assert not setup[5]


@pytest.mark.parametrize(
    'fault', ['wrong-order', 'cross-group-key-reuse', 'foreign-scope', 'missing-intake', 'expired']
)
def test_whole_cohort_refuses_before_provider_access(setup, keys, fault):
    binding, raws, state, ports, _, calls, _ = setup
    if fault == 'wrong-order':
        state['raws'] = (raws[1], raws[0], raws[2])
    elif fault == 'cross-group-key-reuse':
        state['raws'] = (raws[0], packet([keys[0], keys[3]], runtime=True), raws[2])
    elif fault == 'foreign-scope':
        state['binding'] = replace(binding, source='f' * 40)
    elif fault == 'missing-intake':
        state['raws'] = raws[:2]
    elif fault == 'expired':
        state['now'] = NOW + timedelta(minutes=15)
    with pytest.raises(ValueError):
        cohort.prepare_fresh_custody_cohort(binding=binding, ports=ports)
    assert not calls


@pytest.mark.parametrize(
    'fault', ['missing-approval', 'changed-approval', 'third-mount-exists', 'third-policy-exists', 'third-auth-exists']
)
def test_all_native_creates_refused_before_first_write(setup, fault):
    value = prepare(setup)
    _, _, state, ports, transport, calls, absent = setup
    if fault == 'missing-approval':
        state['approval'] = None
    elif fault == 'changed-approval':
        state['approval'] = 'f' * 64
    elif fault == 'third-mount-exists':
        absent['mounts'][value.intakes[2].plan.transit_mount + '/'] = {}
    elif fault == 'third-policy-exists':
        absent['policies'].add('/v1/sys/policies/acl/' + value.intakes[2].plan.purposes[-1].policy)
    elif fault == 'third-auth-exists':
        absent['auth'][value.intakes[2].plan.purposes[-1].enrollment.mount + '/'] = {}
    with pytest.raises(ValueError):
        cohort.provision_fresh_custody_cohort(value, transport=transport, root='fixture-root', ports=ports)
    assert not calls


def test_pending_pins_are_not_final_receipts_without_independent_retirement(setup):
    value = prepare(setup)
    binding, raws, _, ports, transport, calls, _ = setup
    pending = cohort.provision_fresh_custody_cohort(value, transport=transport, root='fixture-root', ports=ports)
    assert calls == [item.plan for item in value.intakes]
    assert pending.cohort_fingerprint == value.fingerprint
    assert not hasattr(pending, 'public_handoffs')

    def native_pin(purpose):
        return sha256(purpose.encode()).hexdigest()

    with pytest.raises(ValueError):
        cohort.finalize_fresh_custody(value, pending, read_retirement=lambda: True, read_native_pin=native_pin)
    wrong = cohort.FreshCustodyRetirement(binding, 'f' * 64, True, True, True)
    with pytest.raises(ValueError):
        cohort.finalize_fresh_custody(value, pending, read_retirement=lambda: wrong, read_native_pin=native_pin)
    retirement = replace(wrong, cohort_fingerprint=value.fingerprint)
    with pytest.raises(ValueError):
        cohort.finalize_fresh_custody(
            value, pending, read_retirement=lambda: retirement, read_native_pin=lambda p: 'f' * 64
        )
    handoffs = cohort.finalize_fresh_custody(
        value, pending, read_retirement=lambda: retirement, read_native_pin=native_pin
    )
    assert len(handoffs) == 3
    for index, raw in enumerate(handoffs):
        result = qualify_public_handoff(
            raws[index],
            raw,
            project=PROJECT,
            cluster=CLUSTER,
            source=SOURCE,
            image=IMAGE,
            runtime=index == 1,
            technical=index == 2,
        )
        assert len(result.roots) == (2, 2, 6)[index]
