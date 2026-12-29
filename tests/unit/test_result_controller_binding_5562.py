"""Shared protected deployment binding is reused without exposing material."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def bound_env(monkeypatch):
    import hashlib
    import sys

    from scripts.devcontainer import portable_docker
    from scripts.devcontainer import portable_worker_custody_setup as setup
    from scripts.devcontainer import worker_authority_ledger_launcher as launcher

    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    cluster = '12345678-1234-4321-8765-123456789abc'
    source = 'b' * 40
    image = 'sha256:' + 'c' * 64
    state = portable_docker.PARENT / project
    intake = json.dumps({'project': project, 'cluster': cluster, 'source': source, 'image': image}).encode()
    data = {
        state / 'installed-source': source.encode(),
        state / 'cluster-id': cluster.encode(),
        state / 'native-local-recovery-verified': f'{source} {cluster}\n'.encode(),
        state / setup.RELATIVE / 'intake.json': intake,
        state / setup.RELATIVE / 'output/public-pins.json': json.dumps(
            {'project': project, 'cluster': cluster, 'intake_sha256': hashlib.sha256(intake).hexdigest()}
        ).encode(),
        state / launcher._REGISTRATION / 'registration/appointment.json': json.dumps(
            {'project': project, 'cluster': cluster, 'connection_id': 2, 'source_revision': source}
        ).encode(),
        state / 'startup/postgresql-runtime.json': b'{"version":1,"opaque":"fixture-not-returned"}',
    }
    scope = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    mutable = {'head': source, 'scope': scope, 'workspace': 'd' * 64, 'lock': True}
    monkeypatch.setenv('KAORI_PORTABLE_PROJECT', project)
    monkeypatch.setenv('KAORI_PORTABLE_SOURCE', '/host/kaori')
    monkeypatch.setattr('os.geteuid', lambda: 1000)
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(
        'os.readlink',
        lambda fd: (
            str(portable_docker.PARENT / 'lifecycle.lock' if fd.endswith('/8') else state / 'lifecycle.lock')
            if mutable['lock']
            else '/wrong'
        ),
    )
    monkeypatch.setattr(Path, 'resolve', lambda self, strict=True: self)
    monkeypatch.setattr(setup, '_git', lambda *args: mutable['head'] if args[0] == 'rev-parse' else '')
    monkeypatch.setattr(setup, '_read_private', lambda path, limit: data[path])

    def docker(*args):
        if args[0] == 'ps':
            return mutable['workspace']
        if args[0] == 'inspect':
            return image
        return project

    monkeypatch.setattr(setup, '_docker', docker)
    monkeypatch.setattr(
        'subprocess.run',
        lambda args, **kwargs: SimpleNamespace(returncode=0, stdout=json.dumps(mutable['scope']).encode()),
    )
    return project, source, image, data, mutable, state


def test_shared_binding_rechecks_locks_exact_state_and_scope(bound_env):
    from scripts.devcontainer.worker_authority_ledger_launcher import prepare_ledger_binding

    project, source, image, data, mutable, state = bound_env
    bound = prepare_ledger_binding(project, 2)
    assert bound.source == source and bound.image == image and bound.connection_id == 2
    assert bound.checkout == '/host/kaori' and bound.db_version == 1
    assert 'opaque' not in repr(bound)
    bound.require_current()
    for key, value in [('head', 'f' * 40), ('workspace', 'e' * 64), ('lock', False), ('scope', {})]:
        original = mutable[key]
        mutable[key] = value
        with pytest.raises(ValueError):
            bound.require_current()
        mutable[key] = original
    data[state / 'startup/postgresql-runtime.json'] = b'{"version":2}'
    with pytest.raises(ValueError):
        bound.require_current()


def test_controller_appointment_matches_completed_public_custody():
    from dataclasses import replace
    from hashlib import sha256

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from scripts.devcontainer.result_controller_binding import qualify_appointment
    from scripts.devcontainer.worker_authority_principals import _encode
    from tests.unit.test_worker_authority_principals_6460 import fixture

    p, _ = fixture()
    keys = [rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key() for _ in range(2)]
    refs = [
        sha256(k.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
        for k in keys
    ]
    p = replace(p, review_identity_ref=refs[0], measurement_identity_ref=refs[1])
    intake = json.dumps(
        {
            purpose + '_public_key': key.public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            ).decode()
            for purpose, key in zip(('review', 'measurement'), keys, strict=True)
        }
    ).encode()
    from scripts.devcontainer.worker_attachment_install import CompletedCustody
    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger

    bound = BoundLedger(
        p.project,
        p.cluster,
        p.source_revision,
        p.source_revision,
        'sha256:' + 'a' * 64,
        '/host/kaori',
        p.connection_id,
        1,
        {},
        _encode(p),
        intake,
        b'{}',
        lambda: None,
    )
    completed = CompletedCustody(
        p.project,
        p.cluster,
        p.source_revision,
        bound.image,
        '1' * 64,
        '2' * 64,
        '3' * 64,
        p.review_root,
        p.runtime_root,
    )
    assert qualify_appointment(bound, completed) == p
    with pytest.raises(ValueError):
        qualify_appointment(bound, replace(completed, measurement_root=b'X' * 32))


def test_current_binding_overlaps_independent_debug_and_network_reads(bound_env, monkeypatch):
    """Every guard still obtains both fresh independent observations."""
    from threading import Event

    from scripts.devcontainer import portable_worker_custody_setup as setup
    from scripts.devcontainer.worker_authority_ledger_launcher import prepare_ledger_binding

    project, _, _, _, _, _ = bound_env
    original_docker = setup._docker
    from subprocess import run as original_run

    debug_started, network_started = Event(), Event()

    def docker(*args):
        if args[0] == 'network':
            network_started.set()
            assert debug_started.wait(1), 'fresh Debug probe must overlap network read'
        return original_docker(*args)

    def run(args, **kwargs):
        if args[:2] == ['docker', 'exec']:
            debug_started.set()
            assert network_started.wait(1), 'fresh network read must overlap Debug probe'
        return original_run(args, **kwargs)

    monkeypatch.setattr(setup, '_docker', docker)
    monkeypatch.setattr('subprocess.run', run)
    # Binding captures the original function, so install adapters first;
    # skip the initial qualification and exercise the repeated currentness guard.
    network_started.set()
    debug_started.set()
    bound = prepare_ledger_binding(project, 2)
    network_started.clear()
    debug_started.clear()
    bound.require_current()


def test_opt_in_probe_uses_exact_workspace_and_refuses_fresh_drift(bound_env, monkeypatch):
    from scripts.devcontainer import debug_scope_probe
    from scripts.devcontainer import worker_authority_ledger_launcher as launcher

    project, _, _, _, mutable, _ = bound_env
    calls = []

    class Probe:
        def read(self):
            calls.append('read')
            return mutable['scope']

        def close(self):
            calls.append('close')
            return True

    def factory(workspace, source):
        assert workspace == mutable['workspace']
        assert source == launcher._DEBUG_SCOPE
        calls.append('open')
        return Probe()

    monkeypatch.setattr(debug_scope_probe, 'open_debug_scope_probe', factory, raising=False)
    bound = launcher.prepare_ledger_binding(project, 2, persistent_scope=True)
    bound.require_current()
    mutable['scope'] = {}
    with pytest.raises(ValueError):
        bound.require_current()
    assert bound.close()
    assert calls == ['open', 'read', 'read', 'read', 'close']


def test_initial_scope_refusal_closes_probe(bound_env, monkeypatch):
    from scripts.devcontainer import debug_scope_probe
    from scripts.devcontainer import worker_authority_ledger_launcher as launcher

    project, _, _, _, _, _ = bound_env
    closed = []

    class Probe:
        def read(self):
            return {}

        def close(self):
            closed.append(True)
            return True

    monkeypatch.setattr(debug_scope_probe, 'open_debug_scope_probe', lambda *_: Probe(), raising=False)
    with pytest.raises(ValueError):
        launcher.prepare_ledger_binding(project, 2, persistent_scope=True)
    assert closed == [True]


def test_workspace_membership_and_immutable_image_reads_overlap_then_recheck(bound_env, monkeypatch):
    """Independent exact-ID observations overlap, but final membership is fresh."""
    from threading import Event

    from scripts.devcontainer import portable_worker_custody_setup as setup
    from scripts.devcontainer.worker_authority_ledger_launcher import prepare_ledger_binding

    project, _, _, _, mutable, _ = bound_env
    original = setup._docker
    listed, inspected = Event(), Event()
    armed = False
    calls = []
    drift_final = False
    drift_image = False

    def docker(*args):
        if armed and args[0] == 'ps':
            calls.append('membership')
            listed.set()
            assert inspected.wait(1), 'immutable image inspection must overlap membership'
            if drift_final and calls.count('membership') == 2:
                return 'e' * 64
        elif armed and args[0] == 'inspect':
            calls.append('image')
            inspected.set()
            assert listed.wait(1), 'membership must overlap immutable image inspection'
            if drift_image:
                return 'sha256:' + 'e' * 64
        return original(*args)

    monkeypatch.setattr(setup, '_docker', docker)
    bound = prepare_ledger_binding(project, 2)
    armed = True
    bound.require_current()
    assert calls.count('membership') == 2 and calls.count('image') == 1

    # Changed image and final membership drift must still refuse after the
    # independently qualified first observation.
    calls.clear()
    drift_image = True
    with pytest.raises(ValueError):
        bound.require_current()
    drift_image = False
    calls.clear()
    drift_final = True
    with pytest.raises(ValueError):
        bound.require_current()
    assert calls.count('membership') == 2


def test_combined_native_binding_uses_exact_fresh_ports_and_final_membership(bound_env, monkeypatch):
    from scripts.devcontainer import debug_scope_probe
    from scripts.devcontainer import worker_authority_ledger_launcher as launcher
    from scripts.devcontainer import worker_combined_technical_docker_readback as readback

    project, _, image, data, mutable, state = bound_env
    calls = []
    final_drift = False
    expected = mutable['workspace']

    class Native:
        def __init__(self, docker, p, workspace, exact_image):
            assert (p, workspace, exact_image) == (project, expected, image)
            calls.append('qualify')

        def workspace_id(self):
            calls.append('membership')
            return 'e' * 64 if final_drift and calls.count('membership') == 2 else mutable['workspace']

        def workspace_image(self):
            calls.append('image')
            return image

        def network_current(self):
            calls.append('network')
            return True

    class Probe:
        def read(self):
            calls.append('scope')
            return mutable['scope']

        def close(self):
            return True

    monkeypatch.setattr(readback, 'NativeWorkspaceReadback', Native, raising=False)
    from scripts.devcontainer import portable_worker_custody_setup as setup

    original_git = setup._git

    def git(*args):
        if args[:2] == ('status', '--porcelain=v2'):
            calls.append('source')
            return '# branch.oid ' + mutable['head'] + '\n# branch.head (detached)'
        return original_git(*args)

    monkeypatch.setattr(setup, '_git', git)
    monkeypatch.setattr(debug_scope_probe, 'open_debug_scope_probe', lambda *_: Probe())
    bound = launcher.prepare_ledger_binding(project, 2, persistent_scope=True, native_identity=True)
    assert calls == ['qualify', 'scope']
    calls.clear()
    bound.require_current()
    assert sorted(calls) == ['image', 'membership', 'membership', 'network', 'scope', 'source']
    assert calls[-1] == 'membership'
    calls.clear()
    final_drift = True
    with pytest.raises(ValueError):
        bound.require_current()
    assert calls[-1] == 'membership' and calls.count('membership') == 2
    final_drift = False
    mutable['scope'] = {}
    with pytest.raises(ValueError):
        bound.require_current()
    assert bound.close()
    with pytest.raises(ValueError):
        launcher.prepare_ledger_binding(project, 2, native_identity=True)


@pytest.mark.parametrize(
    'rows,expected',
    [
        ('# branch.oid {head}\n# branch.head (detached)', True),
        (
            '# branch.oid {head}\n# branch.head kaori/review/staging-uat\n# branch.upstream origin/kaori/review/staging-uat\n# branch.ab +? -?',
            True,
        ),
        ('# branch.oid {head}\n# branch.head holding\n# branch.upstream origin/holding\n# branch.ab +0 -0', True),
        ('# branch.oid {head}\n# branch.head holding\n? new-file', False),
        ('# branch.oid {head}\n# branch.head holding\n1 .M N... 100644 100644 100644 old new modified', False),
        ('# branch.oid {head}\n# branch.head holding\n# branch.oid {head}', False),
        ('# branch.oid {head}\n# branch.head holding\n# unknown value', False),
        ('# branch.oid ffffffffffffffffffffffffffffffffffffffff\n# branch.head holding', False),
        ('# branch.oid (initial)\n# branch.head holding', False),
        ('# branch.oid {head}', False),
        ('# branch.oid {head}\n# branch.head holding\n# branch.ab +? -?', False),
    ],
)
def test_native_source_snapshot_requires_exact_clean_head(rows, expected):
    from scripts.devcontainer.worker_authority_ledger_launcher import _native_source_current

    head = 'a' * 40
    calls = []

    def git(*args):
        calls.append(args)
        return rows.format(head=head)

    assert _native_source_current(git, head) is expected
    assert calls == [('status', '--porcelain=v2', '--branch', '--untracked-files=all', '--no-ahead-behind')]
