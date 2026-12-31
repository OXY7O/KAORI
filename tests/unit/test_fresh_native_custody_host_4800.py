from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization

from scripts import worker_custody_recovery as recovery
from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_host as host
from scripts.devcontainer.portable_worker_custody_setup import RELATIVE, RUNTIME_RELATIVE, TECHNICAL_RELATIVE

PROJECT = 'kaori-dev-fresh-vscode-' + 'b' * 16
CLUSTER = '11111111-1111-4111-8111-111111111111'
SOURCE = 'c' * 40
IMAGE = 'sha256:' + 'd' * 64
CHECKOUT = '/home/fixture/KAORI'


@pytest.fixture
def installer(tmp_path, monkeypatch):
    binding = cohort.FreshCustodyBinding(PROJECT, CLUSTER, SOURCE, IMAGE)
    state = tmp_path / PROJECT
    state.mkdir(mode=0o700)
    monkeypatch.setattr(host, 'PARENT', tmp_path)
    now = datetime.now(UTC)
    selected = {'binding': binding}
    monkeypatch.setattr(host, '_read_fresh_binding', lambda project, cluster: (binding, CHECKOUT))
    calls = []

    def render(current, checkout, *, runtime, technical):
        assert current == binding and checkout == CHECKOUT
        relative = TECHNICAL_RELATIVE if technical else RUNTIME_RELATIVE if runtime else RELATIVE
        purposes = recovery.purposes(runtime, technical)
        keys = [serialization.load_pem_public_key((state / relative / (p + '.pub')).read_bytes()) for p in purposes]
        plan = recovery.exact_plan(PROJECT, CLUSTER, keys, runtime=runtime, technical=technical)
        calls.append(relative)
        return recovery.canonical(
            {
                'schema': recovery.schema(runtime, technical),
                'project': PROJECT,
                'cluster': CLUSTER,
                'source': SOURCE,
                'image': IMAGE,
                'plan_fingerprint': plan.fingerprint,
                'issued_at': now.isoformat(),
                'expires_at': (now + timedelta(minutes=15)).isoformat(),
                **{
                    p + '_public_key': k.public_bytes(
                        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                    ).decode('ascii')
                    for p, k in zip(purposes, keys, strict=True)
                },
            }
        )

    monkeypatch.setattr(host, '_render_intake', render)
    ports = host.FreshHostSelectionPorts(lambda: selected['binding'], lambda: now + timedelta(seconds=1))
    return binding, state, selected, ports, calls


def test_fresh_host_prepares_real_ten_isolated_rsa_keys_but_no_native_write(installer):
    binding, state, selected, ports, calls = installer
    result = host.prepare_fresh_custody_host(project=PROJECT, cluster=CLUSTER, ports=ports)
    assert result.binding == binding
    assert calls == [RELATIVE, RUNTIME_RELATIVE, TECHNICAL_RELATIVE]
    assert (state / host.PREPARATION_CLAIM).is_file()
    approval_parent = state / 'combined-independent-witness/fresh-custody-approval'
    assert approval_parent.is_dir() and approval_parent.stat().st_mode & 0o777 == 0o700
    assert not list(approval_parent.iterdir())
    for index, folder in enumerate((RELATIVE, RUNTIME_RELATIVE, TECHNICAL_RELATIVE)):
        group = state / folder
        assert group.stat().st_mode & 0o777 == 0o700
        assert (group / 'intake.json').stat().st_mode & 0o777 == 0o600
        assert list((group / 'output').iterdir()) == []
        files = list((group / 'identities').glob('*.pem'))
        assert len(files) == (2, 2, 6)[index]
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in files)
    with pytest.raises(ValueError):
        host.prepare_fresh_custody_host(project=PROJECT, cluster=CLUSTER, ports=ports)
    assert calls == [RELATIVE, RUNTIME_RELATIVE, TECHNICAL_RELATIVE]


@pytest.mark.parametrize('fault', ['selection-missing', 'existing-group', 'prior-claim'])
def test_preparation_refuses_before_any_key_creation(installer, fault):
    _, state, selected, ports, calls = installer
    if fault == 'selection-missing':
        selected['binding'] = None
    elif fault == 'existing-group':
        (state / TECHNICAL_RELATIVE).mkdir(mode=0o700)
    elif fault == 'prior-claim':
        (state / host.PREPARATION_CLAIM).write_text('uncertain')
    with pytest.raises(ValueError):
        host.prepare_fresh_custody_host(project=PROJECT, cluster=CLUSTER, ports=ports)
    assert not calls
    assert not (state / RELATIVE).exists()


def test_partial_public_intake_failure_retains_claim_and_no_retry(installer, monkeypatch):
    _, state, _, ports, calls = installer

    def refuse(*args, **kwargs):
        raise ValueError('fixture failure')

    monkeypatch.setattr(host, '_render_intake', refuse)
    with pytest.raises(ValueError):
        host.prepare_fresh_custody_host(project=PROJECT, cluster=CLUSTER, ports=ports)
    assert (state / host.PREPARATION_CLAIM).is_file()
    assert (state / RELATIVE).is_dir()
    with pytest.raises(ValueError):
        host.prepare_fresh_custody_host(project=PROJECT, cluster=CLUSTER, ports=ports)


def test_public_handoffs_are_withheld_until_complete_independent_retirement(installer, monkeypatch):
    from hashlib import sha256

    from scripts.devcontainer import fresh_native_custody_records as records

    binding, state, _, ports, _ = installer
    value = host.prepare_fresh_custody_host(project=PROJECT, cluster=CLUSTER, ports=ports)
    pins = tuple(
        tuple(sorted((item.purpose, sha256(item.purpose.encode()).hexdigest()) for item in intake.plan.purposes))
        for intake in value.intakes
    )
    pending = cohort.PendingFreshCustody(binding, value.fingerprint, pins)
    incomplete = cohort.FreshCustodyRetirement(binding, value.fingerprint, True, False, False)
    host.reserve_fresh_native_provision(value, ports=host.FreshHostApprovalPorts(lambda: value.fingerprint))
    retirement = {'value': incomplete}
    monkeypatch.setattr(host, '_read_fresh_binding', lambda project, cluster, **kw: (binding, CHECKOUT))
    delivery = host.FreshHostRetirementPorts(lambda: retirement['value'], lambda p: sha256(p.encode()).hexdigest())
    with pytest.raises(ValueError):
        host.publish_fresh_custody_host(value, pending, ports=delivery)
    assert not (state / records.PUBLICATION_PENDING).exists()
    for folder in (RELATIVE, RUNTIME_RELATIVE, TECHNICAL_RELATIVE):
        assert list((state / folder / 'output').iterdir()) == []
    retirement['value'] = replace(incomplete, native_proxy_registered=True, recovery_verified=True)
    host.publish_fresh_custody_host(value, pending, ports=delivery)
    for folder in (RELATIVE, RUNTIME_RELATIVE, TECHNICAL_RELATIVE):
        assert (state / folder / 'output' / 'public-pins.json').is_file()
    records.require_completed_fresh_custody(state, PROJECT, CLUSTER, SOURCE, IMAGE)
    verified = state / records.PUBLICATION_VERIFIED
    before = verified.read_bytes()
    with pytest.raises(ValueError):
        host.publish_fresh_custody_host(value, pending, ports=delivery)
    assert verified.read_bytes() == before
    technical = state / TECHNICAL_RELATIVE / 'output' / 'public-pins.json'
    original = technical.read_bytes()
    technical.write_bytes(original[:-1] + b' ')
    with pytest.raises(ValueError):
        records.require_completed_fresh_custody(state, PROJECT, CLUSTER, SOURCE, IMAGE)


def test_publication_gate_refuses_partial_fresh_cohort_before_prior_custody(installer):
    from scripts.devcontainer import fresh_native_custody_records as records

    _, state, _, ports, _ = installer
    host.prepare_fresh_custody_host(project=PROJECT, cluster=CLUSTER, ports=ports)
    with pytest.raises(ValueError):
        records.require_completed_fresh_custody(state, PROJECT, CLUSTER, SOURCE, IMAGE)


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'installed',
        'foreign-schema',
        'foreign-workspace',
        'receipt-before-retirement',
        'retirement-missing',
        'retirement-qualified',
    ],
)
def test_canonical_fresh_host_binding_refuses_existing_or_changed_target(tmp_path, monkeypatch, fault):
    state = tmp_path / PROJECT
    state.mkdir(mode=0o700)
    monkeypatch.setattr(host, 'PARENT', tmp_path)
    monkeypatch.setattr(host, '_require_lifecycle_locks', lambda path: None)
    monkeypatch.setenv('KAORI_PORTABLE_PROJECT', PROJECT)
    monkeypatch.setenv('KAORI_PORTABLE_SOURCE', CHECKOUT)

    def record(name, raw):
        f = state / name
        f.write_bytes(raw)
        f.chmod(0o600)

    record('native-preinit', b'')
    record('prepared-source', SOURCE.encode() + bytes([10]))
    record('native-schema-ready', (SOURCE + ' ' + CLUSTER).encode() + bytes([10]))
    monkeypatch.setattr(host, '_git', lambda *args: SOURCE if args == ('rev-parse', 'HEAD') else '')

    def docker(*args):
        if args[0] == 'ps':
            return 'bad' if fault == 'foreign-workspace' else '1' * 64
        if args[0] == 'inspect':
            return IMAGE
        return PROJECT

    monkeypatch.setattr(host, '_docker', docker)
    if fault == 'installed':
        record('installed-source', SOURCE.encode() + bytes([10]))
    elif fault == 'foreign-schema':
        record('native-schema-ready', ('a' * 40 + ' ' + CLUSTER).encode() + bytes([10]))
    elif fault in ('receipt-before-retirement', 'retirement-qualified'):
        record('native-local-recovery-verified', (SOURCE + ' ' + CLUSTER).encode() + bytes([10]))
    retired = fault in ('retirement-missing', 'retirement-qualified')
    if fault in (None, 'retirement-qualified'):
        value, checkout = host._read_fresh_binding(PROJECT, CLUSTER, retired=retired)
        assert value == cohort.FreshCustodyBinding(PROJECT, CLUSTER, SOURCE, IMAGE) and checkout == CHECKOUT
    else:
        with pytest.raises(ValueError):
            host._read_fresh_binding(PROJECT, CLUSTER, retired=retired)


def test_native_reservation_is_independently_approved_and_never_reissued(installer):
    from scripts.devcontainer import fresh_native_custody_records as records

    _, state, _, ports, _ = installer
    value = host.prepare_fresh_custody_host(project=PROJECT, cluster=CLUSTER, ports=ports)
    with pytest.raises(ValueError):
        host.reserve_fresh_native_provision(value, ports=host.FreshHostApprovalPorts(lambda: 'f' * 64))
    assert not (state / records.PROVISION_CLAIM).exists()
    host.reserve_fresh_native_provision(value, ports=host.FreshHostApprovalPorts(lambda: value.fingerprint))
    claim = state / records.PROVISION_CLAIM
    before = claim.read_bytes()
    with pytest.raises(ValueError):
        host.reserve_fresh_native_provision(value, ports=host.FreshHostApprovalPorts(lambda: value.fingerprint))
    assert claim.read_bytes() == before
