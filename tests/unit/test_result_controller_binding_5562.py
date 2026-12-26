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
