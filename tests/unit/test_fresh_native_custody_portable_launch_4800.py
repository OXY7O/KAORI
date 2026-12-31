from dataclasses import asdict

import pytest
from test_fresh_native_custody_bootstrap_4800 import keys as keys
from test_fresh_native_custody_bootstrap_4800 import setup as setup

from scripts.devcontainer import fresh_native_custody_bootstrap as native
from scripts.devcontainer import fresh_native_custody_job as job
from scripts.devcontainer import fresh_native_custody_public as public


@pytest.fixture
def public_value(setup):
    binding, raws, state, ports, *_ = setup
    native_value = native.prepare_fresh_custody_cohort(binding=binding, ports=ports)
    value = public.qualify_cohort(public.Binding(**asdict(binding)), raws, native_value.preparation_time)
    return value, native_value


def test_stock_launcher_commands_match_qualified_native_child(public_value):
    from scripts.devcontainer import fresh_native_custody_portable_launch as launch

    value, native_value = public_value
    for phase in job.PHASES:
        nonce = 'a' * 32 if phase == 'provision' else None
        assert launch.job_command(
            value, checkout='/home/fixture/KAORI', phase=phase, lease_nonce=nonce
        ) == job.job_command(native_value, checkout='/home/fixture/KAORI', phase=phase, lease_nonce=nonce)


def test_stock_launcher_qualifies_public_phases_reserves_then_stores_pending(public_value, monkeypatch, tmp_path):
    from scripts.devcontainer import fresh_native_custody_portable_launch as launch

    value, native_value = public_value
    pins = tuple(
        tuple(sorted((p.purpose, f'{i * 20 + j + 1:064x}') for j, p in enumerate(row.plan.purposes)))
        for i, row in enumerate(native_value.intakes)
    )
    pending = native.PendingFreshCustody(native_value.binding, native_value.fingerprint, pins)
    raw = job.pending_wire(native_value, pending)
    events = []
    monkeypatch.setattr(launch, '_current', lambda value: '/home/fixture/KAORI')
    monkeypatch.setattr(launch, '_state', lambda project: tmp_path)

    def invoke(value, checkout, phase, data):
        events.append((phase, data))
        return raw if phase == 'provision' else (value.fingerprint + chr(10)).encode()

    monkeypatch.setattr(launch, '_invoke', invoke)

    def reserve(value, readback):
        assert readback() == value.fingerprint
        events.append(('claim', None))

    monkeypatch.setattr(launch, 'reserve', reserve)
    monkeypatch.setattr(
        launch.finish, 'store_native_pending', lambda binding, raws, when, result: events.append(('pending', result))
    )
    result = launch.launch_and_store(value, b'fixture-public-signed-receipt', 'disposable-root')
    assert result == public.read_pending_record(value.binding, value.raw_intakes, public.pending_record(value, raw))
    assert [phase for phase, _ in events] == ['create', 'write', 'read', 'claim', 'provision', 'pending']
    assert events[-2][1] == b'disposable-root' + bytes([10])


def test_stock_launcher_wrong_independent_readback_refuses_before_root(public_value, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_portable_launch as launch

    value, _ = public_value
    monkeypatch.setattr(launch, '_current', lambda value: '/home/fixture/KAORI')
    events = []

    def invoke(value, checkout, phase, data):
        events.append(phase)
        return (('f' * 64 if phase == 'read' else value.fingerprint) + chr(10)).encode()

    monkeypatch.setattr(launch, '_invoke', invoke)
    monkeypatch.setattr(launch, 'reserve', lambda value, readback: readback())
    with pytest.raises(ValueError):
        launch.launch_and_store(value, b'fixture-public-signed-receipt', 'disposable-root')
    assert events == ['create', 'write', 'read']


def test_stock_native_timeout_keeps_exact_lease_until_daemon_cessation(public_value, tmp_path, monkeypatch):
    import fcntl
    import subprocess

    from scripts.devcontainer import fresh_native_custody_portable_launch as launch

    value, _ = public_value
    monkeypatch.setattr(launch, '_state', lambda project: tmp_path)
    seen = []

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired('disposable child', 1)

    def cease(name, nonce):
        with (tmp_path / public.LEASE_FILE).open('rb') as stream:
            with pytest.raises(BlockingIOError):
                fcntl.flock(stream.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            seen.append((name, nonce))

    monkeypatch.setattr(launch.subprocess, 'run', timeout)
    monkeypatch.setattr(launch, '_ensure_child_ceased', cease)
    with pytest.raises(ValueError):
        launch._invoke(value, '/home/fixture/KAORI', 'provision', b'disposable-root' + bytes([10]))
    assert len(seen) == 1
    assert seen[0][0].endswith(seen[0][1])
    with (tmp_path / public.LEASE_FILE).open('rb') as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)


@pytest.mark.parametrize('foreign', [False, True])
def test_stock_cessation_checks_exact_nonce_and_container_id(foreign, monkeypatch):
    from subprocess import CompletedProcess

    from scripts.devcontainer import fresh_native_custody_portable_launch as launch

    nonce = 'a' * 32
    name = launch._child_name(nonce)
    cid = 'b' * 64
    state = {'running': True}
    actions = []

    def run(args, **kwargs):
        actions.append(args)
        if args[1] == 'ps':
            raw = (cid + chr(10)).encode() if state['running'] else b''
        elif args[1] == 'inspect':
            label = 'f' * 32 if foreign else nonce
            raw = (cid + '|/' + name + '|' + label + '|true' + chr(10)).encode()
        elif args[1] == 'stop':
            assert args[-1] == cid
            state['running'] = False
            raw = b''
        else:
            pytest.fail('unexpected Docker action')
        return CompletedProcess(args, 0, stdout=raw, stderr=b'')

    monkeypatch.setattr(launch.subprocess, 'run', run)
    if foreign:
        with pytest.raises(ValueError):
            launch._ensure_child_ceased(name, nonce)
        assert not any(a[1] == 'stop' for a in actions)
    else:
        assert launch._ensure_child_ceased(name, nonce) is True
        assert not state['running']

def test_independent_inspection_is_offline_root_free_and_exact(public_value):
    from scripts.devcontainer import fresh_native_custody_portable_launch as launch

    value, native_value = public_value
    cmd = launch.job_command(value, checkout='/home/fixture/KAORI', phase='inspect')
    assert cmd == job.job_command(native_value, checkout='/home/fixture/KAORI', phase='inspect')
    assert cmd[cmd.index('--network') + 1] == 'none'
    assert cmd[cmd.index('--user') + 1] == '1000:1000'
    assert '--interactive' not in cmd and '--cap-add' not in cmd
    mounts = [cmd[i + 1] for i, item in enumerate(cmd) if item == '--mount']
    assert all('readonly' in mount for mount in mounts)
    assert not any('fresh-custody-approval' in mount or 'identities' in mount for mount in mounts)
    assert any('fresh-custody-owner.pub' in mount for mount in mounts)
    assert sum('intake.json' in mount for mount in mounts) == 3


def test_independent_inspection_matches_exact_native_scope_and_pin(public_value):
    from scripts.devcontainer import fresh_native_custody_exchange as exchange

    value, native_value = public_value
    pin = bytes(range(32))
    # The fixture-native child independently derives the canonical cohort and
    # reads its installed public pin. No owner receipt exists at this point.
    wire = job.inspection_wire(native_value, value.raw_intakes, pin)
    exchange.verify_inspection(wire, value, pin, value.preparation_time)
    for wrong in (b'\xff' * 32, bytes(32)):
        with pytest.raises(ValueError):
            exchange.verify_inspection(wire, value, wrong, value.preparation_time)
    for wrong_wire in (wire + b' ', wire.replace(value.fingerprint.encode(), b'f' * 64)):
        with pytest.raises(ValueError):
            exchange.verify_inspection(wrong_wire, value, pin, value.preparation_time)


@pytest.mark.parametrize('module', ['stock', 'native'])
@pytest.mark.parametrize('later', ['', 'same', 'foreign'])
def test_auto_removed_exact_native_child_requires_confirmed_daemon_absence(module, later, monkeypatch):
    from subprocess import CompletedProcess

    from scripts.devcontainer import fresh_native_custody_portable_launch as launch

    adapter = launch if module == 'stock' else job
    nonce = 'a' * 32
    name = adapter._child_name(nonce)
    cid = 'b' * 64
    calls = []

    def run(args, **kwargs):
        calls.append(args[1])
        if args[1] == 'inspect':
            return CompletedProcess(args, 1, stdout=b'', stderr=b'fixture disappeared')
        if args[1] == 'ps':
            found = cid if calls.count('ps') == 1 or later == 'same' else 'f' * 64 if later == 'foreign' else ''
            return CompletedProcess(args, 0, stdout=found.encode(), stderr=b'')
        pytest.fail('No stop or other daemon mutation permitted after ambiguous inspect')

    monkeypatch.setattr(adapter.subprocess, 'run', run)
    if not later:
        assert adapter._ensure_child_ceased(name, nonce) is False
    else:
        with pytest.raises(ValueError):
            adapter._ensure_child_ceased(name, nonce)
    assert calls == ['ps', 'inspect', 'ps']
