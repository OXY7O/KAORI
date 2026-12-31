from dataclasses import asdict
from datetime import timedelta

import pytest
from test_fresh_native_custody_bootstrap_4800 import keys as keys
from test_fresh_native_custody_bootstrap_4800 import setup as setup

from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_job as job


@pytest.fixture
def prepared(setup):
    binding, raws, state, ports, *_ = setup
    value = cohort.prepare_fresh_custody_cohort(binding=binding, ports=ports)
    groups = tuple(
        tuple(sorted((item.purpose, f'{i * 20 + j + 1:064x}') for j, item in enumerate(row.plan.purposes)))
        for i, row in enumerate(value.intakes)
    )
    pending = cohort.PendingFreshCustody(binding, value.fingerprint, groups)
    return value, pending


def test_stock_python_public_cohort_matches_native_fingerprint_and_pending(prepared):
    from scripts.devcontainer import fresh_native_custody_public as public

    value, pending = prepared
    bind = public.Binding(**asdict(value.binding))
    host_value = public.qualify_cohort(bind, value.raw_intakes, value.preparation_time)
    assert host_value.fingerprint == value.fingerprint
    raw = job.pending_wire(value, pending)
    record = public.pending_record(host_value, raw)
    restored = public.read_pending_record(bind, value.raw_intakes, record)
    assert restored.cohort == host_value and restored.pins == pending.pins
    with pytest.raises(ValueError):
        public.read_pending_record(bind, value.raw_intakes, record + b' ')
    with pytest.raises(ValueError):
        public.pending_record(host_value, raw + b' ')
    with pytest.raises(ValueError):
        public.qualify_cohort(bind, value.raw_intakes, value.preparation_time + timedelta(minutes=16))


def test_readback_command_mounts_one_identity_only_and_exact_retirement_record(prepared):
    from scripts.devcontainer import fresh_native_custody_public as public
    from scripts.devcontainer import fresh_native_custody_retirement as finish

    value, pending = prepared
    bind = public.Binding(**asdict(value.binding))
    host_value = public.qualify_cohort(bind, value.raw_intakes, value.preparation_time)
    record = public.read_pending_record(
        bind, value.raw_intakes, public.pending_record(host_value, job.pending_wire(value, pending))
    )
    args = finish.pin_command(record, 'technical-clock', checkout='/home/fixture/KAORI')
    mounts = [args[i + 1] for i, a in enumerate(args) if a == '--mount']
    identities = [m for m in mounts if '/identities/' in m]
    assert len(identities) == 1 and 'technical-clock.pem' in identities[0] and 'readonly' in identities[0]
    assert any('native-local-recovery-verified' in x and 'readonly' in x for x in mounts)
    assert any(public.PENDING_FILE in x and 'readonly' in x for x in mounts)
    assert '--interactive' not in args and 'BAO_TOKEN=' not in ' '.join(args)
    with pytest.raises(ValueError):
        finish.pin_command(record, 'unknown', checkout='/home/fixture/KAORI')


def test_lifecycle_hooks_are_at_exact_retirement_boundaries():
    from pathlib import Path

    source = Path('scripts/devcontainer/lifecycle.sh').read_text()
    pre = source.index('fresh_native_custody_retirement verify-pending')
    retire = source.index('retirement_result=$(printf')
    recovery = source.index('> "$state/native-local-recovery-verified"')
    final = source.index('fresh_native_custody_retirement finalize')
    installed = source.index('> "$state/installed-source"', recovery)
    assert pre < retire < recovery < final < installed
    guard = source[source.index('fresh_managed_custody=false') : pre]
    for marker in (
        'fresh-custody-preparation.json',
        'fresh-custody-native-pending.json',
        'fresh-custody-provision.json',
        'fresh-custody-native-lease.json',
        'fresh-custody-publication.pending',
        'fresh-custody-publication.verified',
    ):
        assert marker in guard
    assert 'fresh_managed_custody' in source[final - 280 : final]


@pytest.mark.parametrize('wrong_pin', [False, True])
def test_finalizer_publishes_only_after_all_independent_pins(prepared, tmp_path, monkeypatch, wrong_pin):
    from scripts.devcontainer import fresh_native_custody_public as public
    from scripts.devcontainer import fresh_native_custody_records as records
    from scripts.devcontainer import fresh_native_custody_retirement as finish

    value, pending = prepared
    bind = public.Binding(**asdict(value.binding))
    host_value = public.qualify_cohort(bind, value.raw_intakes, value.preparation_time)
    raw_record = public.pending_record(host_value, job.pending_wire(value, pending))
    record = public.read_pending_record(bind, value.raw_intakes, raw_record)
    state = tmp_path
    for raw, relative in zip(value.raw_intakes, records.GROUPS, strict=True):
        folder = state / relative
        folder.mkdir(mode=0o700)
        (folder / 'output').mkdir(mode=0o700)
        path = folder / 'intake.json'
        path.write_bytes(raw)
        path.chmod(0o600)
    for name, raw in (
        (records.PREPARATION_CLAIM, records.preparation_record(asdict(bind))),
        (records.PROVISION_CLAIM, records.provision_claim(asdict(bind), value.fingerprint)),
        (public.PENDING_FILE, raw_record),
    ):
        path = state / name
        path.write_bytes(raw)
        path.chmod(0o600)
    monkeypatch.setattr(finish, '_state', lambda project: state)
    monkeypatch.setattr(finish, 'read_pending_state', lambda *args, **kw: (record, '/home/fixture/KAORI'))
    calls = []
    expected = {purpose: pin for group in record.pins for purpose, pin in group}

    def read(record, purpose, checkout):
        calls.append(purpose)
        return 'f' * 64 if wrong_pin and purpose == 'technical-clock' else expected[purpose]

    monkeypatch.setattr(finish, '_read_pin', read)
    if wrong_pin:
        with pytest.raises(ValueError):
            finish.finalize(bind.project, bind.cluster)
        assert not (state / records.PUBLICATION_PENDING).exists()
        assert all(not list((state / relative / 'output').iterdir()) for relative in records.GROUPS)
    else:
        finish.finalize(bind.project, bind.cluster)
        assert len(calls) == 20 and all(calls.count(p) == 2 for p in expected)
        assert (state / records.PUBLICATION_VERIFIED).is_file()
        records.require_completed_fresh_custody(state, bind.project, bind.cluster, bind.source, bind.image)
        with pytest.raises(ValueError):
            finish.finalize(bind.project, bind.cluster)


@pytest.mark.parametrize('marker', ['fresh-custody-native-pending.json', 'fresh-custody-native-lease.json'])
def test_orphan_pending_and_lease_never_qualify_legacy(tmp_path, marker):
    from scripts.devcontainer import fresh_native_custody_records as records

    (tmp_path / marker).write_text('uncertain')
    with pytest.raises(ValueError):
        records.require_completed_fresh_custody(
            tmp_path,
            'kaori-dev-fresh-vscode-' + 'a' * 16,
            '11111111-1111-4111-8111-111111111111',
            'b' * 40,
            'sha256:' + 'c' * 64,
        )
