from dataclasses import asdict, replace

import pytest
from test_fresh_native_custody_bootstrap_4800 import keys as keys
from test_fresh_native_custody_bootstrap_4800 import setup as setup

from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_records as records


@pytest.fixture
def prepared(setup):
    binding, raws, state, ports, *_ = setup
    return cohort.prepare_fresh_custody_cohort(binding=binding, ports=ports), state, ports


def test_concrete_phase_commands_use_fixed_readonly_binding_and_no_ambient_root(prepared):
    from scripts.devcontainer import fresh_native_custody_job as job

    value, _, _ = prepared
    for phase in ('create', 'write', 'read', 'provision'):
        cmd = job.job_command(
            value, checkout='/home/fixture/KAORI', phase=phase, lease_nonce='a' * 32 if phase == 'provision' else None
        )
        mounts = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == '--mount']
        assert all(
            any(target in item and 'readonly' in item for item in mounts)
            for target in ('prepared-source', 'native-schema-ready', records.PREPARATION_CLAIM, 'native-preinit')
        )
        assert not any('identities' in m or 'docker.sock' in m for m in mounts)
        assert cmd[cmd.index('--network') + 1] == (
            value.binding.project + '_default' if phase == 'provision' else 'none'
        )
        assert cmd[cmd.index('--user') + 1] == ('0:0' if phase in ('create', 'write') else '1000:1000')
        assert '--log-driver' in cmd and cmd[cmd.index('--log-driver') + 1] == 'none'
        assert '-m' in cmd and cmd[cmd.index('-m') + 1] == 'scripts.devcontainer.fresh_native_custody_job'
        assert not any('BAO_TOKEN=' in opt or 'VAULT_TOKEN=' in opt for opt in cmd)
        if phase == 'provision':
            assert '--name' in cmd and 'a' * 32 in cmd[cmd.index('--name') + 1]
            assert any('fresh-custody-native-lease.json' in m and 'readonly' in m for m in mounts)
            assert any(records.PROVISION_CLAIM in m and 'readonly' in m for m in mounts)
            assert any('/run/kaori/operator-ca.crt' in m and 'readonly' in m for m in mounts)


def test_child_refuses_binding_mismatch_before_public_or_native_action(prepared, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_job as job

    value, _, _ = prepared
    binding = value.binding
    files = {
        'prepared-source': (binding.source + chr(10)).encode(),
        'native-schema-ready': (binding.source + ' ' + binding.cluster + chr(10)).encode(),
        records.PREPARATION_CLAIM: records.preparation_record(asdict(binding)),
    }
    monkeypatch.setattr(job, '_read_state', lambda binding, name, limit: files[name])
    monkeypatch.setattr(job, '_require_preinit', lambda binding: None)
    assert job.read_bound_state(binding) == binding
    files['native-schema-ready'] = (binding.source + ' ' + 'f' * 36 + chr(10)).encode()
    with pytest.raises(ValueError):
        job.read_bound_state(binding)


def test_pending_only_exact_cohort_pins_are_accepted(prepared):
    from scripts.devcontainer import fresh_native_custody_job as job

    value, _, _ = prepared
    items = [
        tuple(sorted((item.purpose, f'{i * 20 + j + 1:064x}') for j, item in enumerate(row.plan.purposes)))
        for i, row in enumerate(value.intakes)
    ]
    pending = cohort.PendingFreshCustody(value.binding, value.fingerprint, tuple(items))
    wire = job.pending_wire(value, pending)
    assert job.read_pending(value, wire) == pending
    with pytest.raises(ValueError):
        job.read_pending(value, wire + b' ')
    with pytest.raises(ValueError):
        job.pending_wire(value, replace(pending, cohort_fingerprint='f' * 64))


def test_parent_launches_readback_before_claim_and_private_root_provision(prepared, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_job as job

    value, state, ports = prepared
    events = []
    checkout = '/home/fixture/KAORI'
    items = [
        tuple(sorted((item.purpose, f'{i * 20 + j + 1:064x}') for j, item in enumerate(row.plan.purposes)))
        for i, row in enumerate(value.intakes)
    ]
    pending = cohort.PendingFreshCustody(value.binding, value.fingerprint, tuple(items))
    root = 'disposable-root'
    wire = b'fixture-public-signed-receipt'
    monkeypatch.setattr(job, '_require_host_current', lambda value: checkout)

    def invoke(value, checkout, phase, data):
        events.append((phase, data))
        return job.pending_wire(value, pending) if phase == 'provision' else (value.fingerprint + chr(10)).encode()

    monkeypatch.setattr(job, '_invoke', invoke)

    def reserve(value, *, ports):
        assert ports.read_approved_fingerprint() == value.fingerprint
        events.append(('claim', None))

    monkeypatch.setattr(job.host, 'reserve_fresh_native_provision', reserve)
    assert job.launch_approved_cohort(value, wire, root) == pending
    assert [x[0] for x in events] == ['create', 'write', 'read', 'claim', 'provision']
    assert events[0][1] == events[1][1] == wire
    assert events[-1][1] == (root + chr(10)).encode()
    assert events[2][1] == b''


def test_parent_refuses_wrong_independent_readback_before_claim_or_root(prepared, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_job as job

    value, _, _ = prepared
    events = []
    monkeypatch.setattr(job, '_require_host_current', lambda value: '/home/fixture/KAORI')

    def invoke(value, checkout, phase, data):
        events.append(phase)
        return (('f' * 64 if phase == 'read' else value.fingerprint) + chr(10)).encode()

    monkeypatch.setattr(job, '_invoke', invoke)

    def reserve(value, *, ports):
        ports.read_approved_fingerprint()

    monkeypatch.setattr(job.host, 'reserve_fresh_native_provision', reserve)
    with pytest.raises(ValueError):
        job.launch_approved_cohort(value, b'fixture-public-signed-receipt', 'disposable-root')
    assert events == ['create', 'write', 'read']


def test_provision_timeout_checks_owned_child_before_releasing_lease(prepared, tmp_path, monkeypatch):
    import fcntl
    import os
    import subprocess

    from scripts.devcontainer import fresh_native_custody_job as job

    value, _, _ = prepared
    monkeypatch.setattr(job.host, '_state', lambda project: tmp_path)
    observed = []

    def interrupted(*args, **kwargs):
        raise subprocess.TimeoutExpired('synthetic docker run', 1)

    def stopped(name, nonce):
        lease = tmp_path / job.NATIVE_LEASE
        fd = os.open(lease, os.O_RDONLY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            observed.append((name, nonce))
        finally:
            os.close(fd)

    monkeypatch.setattr(job.subprocess, 'run', interrupted)
    monkeypatch.setattr(job, '_ensure_child_ceased', stopped, raising=False)
    with pytest.raises(ValueError):
        job._invoke(value, '/home/fixture/KAORI', 'provision', b'synthetic-root' + bytes([10]))
    assert len(observed) == 1
    fd = os.open(tmp_path / job.NATIVE_LEASE, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    finally:
        os.close(fd)


def test_native_job_requires_live_parent_lease(prepared, tmp_path, monkeypatch):
    import fcntl
    import os
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer import fresh_native_custody_job as job

    value, _, _ = prepared
    nonce = 'a' * 32
    lease = tmp_path / job.NATIVE_LEASE
    now = datetime.now(UTC)
    lease.write_bytes(job.lease_wire(value, nonce, now))
    lease.chmod(0o600)
    monkeypatch.setattr(job, 'LEASE_TARGET', lease)
    monkeypatch.setattr(job.ports, '_require_mount', lambda *args, **kwargs: lease.lstat())
    with pytest.raises(ValueError):
        job.read_live_lease(value.binding, nonce, value.fingerprint, now)
    fd = os.open(lease, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert job.read_live_lease(value.binding, nonce, value.fingerprint, now) == value.fingerprint
        with pytest.raises(ValueError):
            job.read_live_lease(value.binding, nonce, value.fingerprint, now + timedelta(minutes=3))
    finally:
        os.close(fd)
    with pytest.raises(ValueError):
        job.read_live_lease(value.binding, nonce, value.fingerprint, now)


@pytest.mark.parametrize('foreign', [False, True])
def test_daemon_cessation_stops_only_exact_nonce_qualified_child(foreign, monkeypatch):
    from subprocess import CompletedProcess

    from scripts.devcontainer import fresh_native_custody_job as job

    nonce = 'a' * 32
    name = job._child_name(nonce)
    cid = 'b' * 64
    calls = []
    state = {'running': True}

    def run(args, **kwargs):
        calls.append(args)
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

    monkeypatch.setattr(job.subprocess, 'run', run)
    if foreign:
        with pytest.raises(ValueError):
            job._ensure_child_ceased(name, nonce)
        assert not any(args[1] == 'stop' for args in calls)
    else:
        assert job._ensure_child_ceased(name, nonce) is True
        assert not state['running']
        assert job._ensure_child_ceased(name, nonce) is False
