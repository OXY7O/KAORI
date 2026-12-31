"""Exact six-purpose recovery package; synthetic public materials only."""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    TECHNICAL_WITNESS_CUSTODY_PURPOSES,
)
from scripts import worker_custody_recovery as recovery
from scripts.devcontainer.provision_native_startup import plan_technical_witness_enrollment

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
CLUSTER = '11111111-1111-4111-8111-111111111111'
SOURCE = 'b' * 40
IMAGE = 'sha256:' + 'c' * 64
NOW = datetime(2026, 12, 29, 16, 0, tzinfo=UTC)
PURPOSES = TECHNICAL_WITNESS_CUSTODY_PURPOSES


@pytest.fixture(scope='module')
def packet():
    keys = {p: rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for p in PURPOSES}
    plan = plan_technical_witness_enrollment(project=PROJECT, cluster_id=CLUSTER, keys=keys)
    return {
        'schema': 'kaori.technical_witness.local_provision.v1',
        'project': PROJECT,
        'cluster': CLUSTER,
        'source': SOURCE,
        'image': IMAGE,
        'issued_at': NOW.isoformat(),
        'expires_at': (NOW + timedelta(minutes=15)).isoformat(),
        'plan_fingerprint': plan.fingerprint,
        **{
            p + '_public_key': k.public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            ).decode('ascii')
            for p, k in keys.items()
        },
    }


def parse(packet, **kwargs):
    return recovery.parse_intake(
        recovery.canonical(packet),
        project=PROJECT,
        cluster=CLUSTER,
        source=SOURCE,
        image=IMAGE,
        now=NOW,
        technical=True,
        **kwargs,
    )


def test_technical_intake_exact_six_distinct_purposes(packet):
    result = parse(packet)
    assert tuple(p.purpose for p in result.plan.purposes) == PURPOSES
    assert len({p.public_sha256 for p in result.plan.purposes}) == 6
    assert result.intake_sha256 == sha256(recovery.canonical(packet)).hexdigest()


@pytest.mark.parametrize(
    'field,value',
    [
        ('source', 'd' * 40),
        ('image', 'sha256:' + 'd' * 64),
        ('project', 'foreign'),
        ('cluster', 'bad'),
        ('expires_at', NOW.isoformat()),
        ('plan_fingerprint', 'd' * 64),
        ('schema', 'kaori.worker_custody.local_provision.v1'),
        ('extra', 'arbitrary'),
    ],
)
def test_technical_intake_denies_drift(packet, field, value):
    with pytest.raises((ValueError, RuntimeError)):
        parse(dict(packet, **{field: value}))


def test_technical_intake_refuses_missing_reused_and_mixed_mode(packet):
    omitted = dict(packet)
    omitted.pop(PURPOSES[-1] + '_public_key')
    with pytest.raises((ValueError, RuntimeError)):
        parse(omitted)
    with pytest.raises((ValueError, RuntimeError)):
        parse(dict(packet, **{PURPOSES[-1] + '_public_key': packet[PURPOSES[0] + '_public_key']}))
    with pytest.raises((ValueError, RuntimeError)):
        parse(packet, runtime=True)


def test_technical_commands_do_not_mount_signing_identity_or_docker():
    from scripts.devcontainer.portable_worker_custody_setup import plan_command, recovery_command

    common = dict(
        project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE, checkout='/home/fixture/KAORI', technical=True
    )
    plan = plan_command(**common)
    run = recovery_command(**common)
    assert '--technical-plan' in plan and '--technical-provision' in run
    assert plan[plan.index('--network') + 1] == 'none'
    for p in PURPOSES:
        assert any('/' + p + '.pub' in m and m.endswith('readonly') for m in plan)
    for args in (plan, run):
        mounts = [args[i + 1] for i, item in enumerate(args) if item == '--mount']
        assert all('.pem' not in m and 'docker.sock' not in m and 'identities' not in m for m in mounts)
    assert any('technical-witness-provision/intake.json' in m and m.endswith('readonly') for m in run)
    assert '--tty' in run and '--read-only' in run


def proof_for(packet):
    return recovery.canonical(
        {
            'schema': recovery.readback_schema(technical=True),
            **{k: packet[k] for k in ('project', 'cluster', 'source', 'image', 'plan_fingerprint')},
            'intake_sha256': sha256(recovery.canonical(packet)).hexdigest(),
            'pins': {p: sha256(p.encode()).hexdigest() for p in PURPOSES},
        }
    )


def test_public_receipt_does_not_authorize_observer_or_signing(packet):
    from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES, qualify_public_handoff
    from scripts.devcontainer.technical_witness_authority_install import qualify_technical_handoff

    raw = recovery.canonical(packet)
    proof = proof_for(packet)
    common = dict(project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE)
    assert PURPOSES == TECHNICAL_PURPOSES
    public = qualify_public_handoff(raw, proof, **common)
    parsed, verified = qualify_technical_handoff(raw, proof, **common)
    assert verified == public and parsed.plan.fingerprint == public.plan_fingerprint
    assert (
        len(public.roots) == 6
        and not hasattr(public, 'provider_registration')
        and not hasattr(public, 'execution_authorized')
    )
    bad = json.loads(proof)
    bad['pins'][PURPOSES[-1]] = bad['pins'][PURPOSES[0]]
    with pytest.raises(ValueError):
        qualify_technical_handoff(raw, recovery.canonical(bad), **common)
    bad = json.loads(proof)
    bad['schema'] = 'kaori.runtime_authority.local_provision.readback.v1'
    with pytest.raises(ValueError):
        qualify_technical_handoff(raw, recovery.canonical(bad), **common)


def test_each_native_readback_has_only_one_workload_identity():
    from scripts.devcontainer.portable_technical_witness_install import technical_readback_command

    for p in PURPOSES:
        args = technical_readback_command(
            project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE, checkout='/home/fixture/KAORI', purpose=p
        )
        mounts = [args[i + 1] for i, x in enumerate(args) if x == '--mount']
        private = [m for m in mounts if '.pem' in m]
        assert len(private) == 1 and '/' + p + '.pem' in private[0] and private[0].endswith('readonly')
        assert all('docker.sock' not in m and 'automation-worker-authority' not in m for m in mounts)
        assert '--read-only' in args and '--tty' not in args
        assert all(m.endswith('readonly') for m in mounts)


def test_existing_completed_receipt_reused_without_root_or_mutation(monkeypatch, packet, tmp_path):
    from types import SimpleNamespace

    from scripts.devcontainer import portable_technical_witness_install as host
    from scripts.devcontainer.technical_custody_public import qualify_public_handoff

    common = dict(project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE)
    raw = recovery.canonical(packet)
    proof = proof_for(packet)
    record = qualify_public_handoff(raw, proof, **common)
    prior = host.PriorCustody(tuple('old-' + str(i) for i in range(4)), tuple('old-root-' + str(i) for i in range(4)))
    monkeypatch.setattr(host, 'prior_custody', lambda *_: prior)
    monkeypatch.setattr(host, '_pair', lambda *a, **kw: (record, raw, proof))
    monkeypatch.setattr(host, '_git', lambda *a: SOURCE if a[0] == 'rev-parse' else '')
    calls = []

    def run(args, **kw):
        calls.append(args)
        return SimpleNamespace(
            returncode=0,
            stdout=(
                'TECHNICAL_CUSTODY_NATIVE_READBACK='
                + sha256(proof).hexdigest()
                + '\n'
                + 'TECHNICAL_CUSTODY_NATIVE_PIN='
                + record.roots[PURPOSES.index(args[-6])]
                + ':'
                + sha256(args[-6].encode()).hexdigest()
                + '\n'
            ).encode(),
        )

    monkeypatch.setattr(host.subprocess, 'run', run)
    host.verify_completed_technical(PROJECT, CLUSTER, SOURCE, IMAGE, '/home/fixture/KAORI', tmp_path)
    assert len(calls) == 6
    assert all('scripts.devcontainer.technical_witness_authority_install' in a for a in calls)
    assert all('scripts.worker_custody_recovery' not in a for a in calls)
    calls.clear()
    monkeypatch.setattr(host, 'prior_custody', lambda *_: host.PriorCustody((record.workloads[0],), prior.roots))
    with pytest.raises(ValueError):
        host.verify_completed_technical(PROJECT, CLUSTER, SOURCE, IMAGE, '/home/fixture/KAORI', tmp_path)
    assert not calls


def test_private_lifecycle_only():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    p = (root / '.devcontainer/portable-operator.sh').read_text()
    assert 'technical-witness-prepare' in p
    lifecycle = (
        (root / 'scripts/devcontainer/lifecycle.sh')
        .read_text()
        .split('  technical-witness-prepare)\n', 1)[1]
        .split(';;', 1)[0]
    )
    assert 'require_installed' in lifecycle and 'require_clean' in lifecycle
    assert '-t 0 && -t 1 && -t 2' in lifecycle and 'native Development installation required' in lifecycle
    assert 'portable_worker_custody_setup "$project" technical' in lifecycle


@pytest.mark.parametrize('fault', ['', 'wrong-key', 'wrong-digest', 'duplicate-ref', 'extra-output'])
def test_completed_custody_returns_only_exact_six_independently_read_pins(monkeypatch, packet, tmp_path, fault):
    from types import SimpleNamespace

    from scripts.devcontainer import portable_technical_witness_install as host
    from scripts.devcontainer.technical_custody_public import qualify_public_handoff

    common = dict(project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE)
    raw, proof = recovery.canonical(packet), proof_for(packet)
    record = qualify_public_handoff(raw, proof, **common)
    prior = host.PriorCustody(tuple('old-' + str(i) for i in range(4)), tuple('old-root-' + str(i) for i in range(4)))
    monkeypatch.setattr(host, 'prior_custody', lambda *_: prior)
    monkeypatch.setattr(host, '_pair', lambda *a, **kw: (record, raw, proof))
    monkeypatch.setattr(host, '_git', lambda *a: SOURCE if a[0] == 'rev-parse' else '')
    roots = dict(zip(PURPOSES, record.roots, strict=True))
    refs = {p: sha256(('ref:' + p).encode()).hexdigest() for p in PURPOSES}
    calls = []

    def run(args, **kw):
        assert args[-1] == '--public-pin'
        purpose = args[-6]
        calls.append(purpose)
        digest, key, ref = sha256(proof).hexdigest(), roots[purpose], refs[purpose]
        if purpose == PURPOSES[-1]:
            if fault == 'wrong-key':
                key = '0' * 64
            elif fault == 'wrong-digest':
                digest = '0' * 64
            elif fault == 'duplicate-ref':
                ref = refs[PURPOSES[0]]
        output = f'TECHNICAL_CUSTODY_NATIVE_READBACK={digest}\nTECHNICAL_CUSTODY_NATIVE_PIN={key}:{ref}\n'
        if fault == 'extra-output':
            output += 'unexpected\n'
        return SimpleNamespace(returncode=0, stdout=output.encode())

    monkeypatch.setattr(host.subprocess, 'run', run)
    if fault:
        with pytest.raises(ValueError):
            host.read_completed_technical(PROJECT, CLUSTER, SOURCE, IMAGE, '/home/fixture/KAORI', tmp_path)
        return
    result = host.read_completed_technical(PROJECT, CLUSTER, SOURCE, IMAGE, '/home/fixture/KAORI', tmp_path)
    assert result.origin == SOURCE and result.proof == proof and result.intake == raw
    assert result.prior == prior
    assert result.pins == tuple((p, roots[p], refs[p]) for p in PURPOSES)
    assert tuple(calls) == PURPOSES


@pytest.mark.parametrize('mode', ['absent', 'partial', 'qualified', 'drift', 'read-atime', 'replace-folder'])
def test_technical_custody_preflight_is_read_only_and_never_recovers(monkeypatch, tmp_path, mode):
    from scripts.devcontainer import portable_technical_witness_install as host

    state = tmp_path / PROJECT
    state.mkdir(mode=0o700)
    folder = state / host.TECHNICAL_RELATIVE
    if mode in ('partial', 'qualified', 'read-atime', 'replace-folder'):
        folder.mkdir(mode=0o700)
    monkeypatch.setattr(host, 'PARENT', tmp_path)
    monkeypatch.setattr(
        host, '_git', lambda *a: ('d' * 40 if mode == 'drift' else SOURCE) if a[0] == 'rev-parse' else ''
    )
    prior = host.PriorCustody(tuple('workload-' + str(i) for i in range(4)), tuple('root-' + str(i) for i in range(4)))
    monkeypatch.setattr(host, 'prior_custody', lambda *_: prior)
    completed = host.CompletedTechnicalCustody(
        SOURCE, b'intake', b'proof', prior, tuple((p, 'a' * 64, 'b' * 64) for p in PURPOSES)
    )
    calls = []
    if mode == 'read-atime':
        from types import SimpleNamespace

        original_lstat = type(folder).lstat

        def changing_atime(path):
            info = original_lstat(path)
            if path != folder:
                return info
            # Repeated ordinary read: deterministic atime change only,
            # even with a relatime/noatime fixture filesystem.
            attributes = {
                name: getattr(info, name)
                for name in (
                    'st_dev',
                    'st_ino',
                    'st_mode',
                    'st_uid',
                    'st_gid',
                    'st_nlink',
                    'st_size',
                    'st_mtime_ns',
                    'st_ctime_ns',
                    'st_atime_ns',
                )
            }
            attributes['st_atime_ns'] += len(calls)
            return SimpleNamespace(**attributes)

        monkeypatch.setattr(type(folder), 'lstat', changing_atime)

    def read(*args):
        calls.append(args)
        if mode == 'partial':
            raise ValueError('Unqualified technical custody')
        if mode == 'read-atime':
            # A read-only directory access may update atime but not content.
            list(folder.iterdir())
        if mode == 'replace-folder':
            folder.rename(folder.with_name('old-fixture-directory'))
            folder.mkdir(mode=0o700)
        return completed

    monkeypatch.setattr(host, 'read_completed_technical', read)
    if mode in ('partial', 'drift', 'replace-folder'):
        with pytest.raises(ValueError):
            host.read_technical_custody_preflight(PROJECT, CLUSTER, SOURCE, IMAGE, '/fixture/KAORI', state)
        assert len(calls) == (0 if mode == 'drift' else 1)
    else:
        result = host.read_technical_custody_preflight(PROJECT, CLUSTER, SOURCE, IMAGE, '/fixture/KAORI', state)
        assert result.state == ('custody_required' if mode == 'absent' else 'qualified')
        assert result.completed == (None if mode == 'absent' else completed)
        assert (
            result.execution_authorized
            is result.enrollment_authorized
            is result.provider_registration_authorized
            is False
        )
        assert len(calls) == (0 if mode == 'absent' else 1)
    assert folder.exists() is (mode in ('partial', 'qualified', 'read-atime', 'replace-folder'))


def test_technical_custody_preflight_unreadable_is_not_absent(monkeypatch, tmp_path):
    import os
    from pathlib import Path

    from scripts.devcontainer import portable_technical_witness_install as host

    state = tmp_path / PROJECT
    state.mkdir(mode=0o700)
    folder = state / host.TECHNICAL_RELATIVE
    monkeypatch.setattr(host, 'PARENT', tmp_path)
    monkeypatch.setattr(host, '_git', lambda *a: SOURCE if a[0] == 'rev-parse' else '')
    prior = host.PriorCustody(tuple('workload-' + str(i) for i in range(4)), tuple('root-' + str(i) for i in range(4)))
    monkeypatch.setattr(host, 'prior_custody', lambda *_: prior)
    monkeypatch.setattr(host, 'read_completed_technical', lambda *a: pytest.fail('unreadable is not qualified'))
    original = Path.lstat
    original_os = os.lstat

    def refused(path, *args, **kwargs):
        if Path(path) == folder:
            raise PermissionError('protected input unreadable')
        return original_os(path, *args, **kwargs)

    def refused_path(path):
        if path == folder:
            raise PermissionError('protected input unreadable')
        return original(path)

    monkeypatch.setattr(os, 'lstat', refused)
    monkeypatch.setattr(Path, 'lstat', refused_path)
    with pytest.raises(PermissionError):
        host.read_technical_custody_preflight(PROJECT, CLUSTER, SOURCE, IMAGE, '/fixture/KAORI', state)


def test_native_pin_session_reuses_only_same_exact_workload_and_refreshes_before_expiry():
    from scripts.devcontainer.technical_witness_authority_install import NativeTechnicalMetadataSession

    now = [0.0]
    calls = []

    def acquire(**kwargs):
        calls.append(kwargs)
        return object(), 'fixture-token'

    session = NativeTechnicalMetadataSession(acquire=acquire, monotonic=lambda: now[0])
    scope = dict(project=PROJECT, purpose=PURPOSES[0], cluster_id=CLUSTER, expected_public_sha256='a' * 64)
    first = session.acquire(**scope)
    now[0] = 25
    assert session.acquire(**scope) == first
    assert len(calls) == 1
    with pytest.raises(ValueError):
        session.acquire(**dict(scope, purpose=PURPOSES[1]))
    now[0] = 181
    assert session.acquire(**scope) != first
    assert len(calls) == 2


def test_native_pin_session_command_is_interactive_and_exact_role_only():
    from scripts.devcontainer.portable_technical_witness_install import technical_readback_command

    args = technical_readback_command(
        project=PROJECT,
        cluster=CLUSTER,
        source=SOURCE,
        image=IMAGE,
        checkout='/home/fixture/KAORI',
        purpose=PURPOSES[2],
        session=True,
    )
    assert '--interactive' in args and '--tty' not in args
    assert args[-1] == '--public-pin-session'
    private = [args[i + 1] for i, a in enumerate(args) if a == '--mount' and '.pem' in args[i + 1]]
    assert len(private) == 1 and '/' + PURPOSES[2] + '.pem' in private[0] and private[0].endswith('readonly')
