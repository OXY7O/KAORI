import json
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID

from scripts.devcontainer import inventory_editor_material as material
from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding
from tests.unit.test_editor_inventory_publish_authority import INTENT, NOW


@pytest.mark.parametrize('case', ['valid', 'overwrite', 'pin', 'database_version', 'unsafe_directory', 'wrong_request', 'shared_role'])
def test_stages_exact_material_atomically_only_on_approved_owner(case, tmp_path, monkeypatch):
    if os.geteuid() != 0:
        pytest.skip('requires synthetic protected installer fixture')
    project = 'kaori-dev-fresh-vscode-' + 'e' * 16
    enrollment = tmp_path / project / 'inventory-publisher' / ('a' * 64)
    enrollment.mkdir(parents=True, mode=0o755)
    binding = ReviewerBinding(project, INTENT.cluster, INTENT.connection, 11)
    signer = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'reviewer.localhost')])
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(signer.public_key())
        .serial_number(41).not_valid_before(NOW).not_valid_after(NOW + timedelta(days=2)).sign(signer, None)
    )
    custody = {
        'binding.json': json.dumps(dict(schema='kaori.inventory.editor_reviewer_binding.v1', project=project,
                                        cluster=INTENT.cluster, connection=2, reviewer_id=11)).encode(),
        'root.pub': b'9' * 64 if case == 'pin' else signer.public_key().public_bytes_raw().hex().encode(),
        'root.key': signer.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()),
        'reviewer-credential.json': b'synthetic-verifier',
        'tls.crt': cert.public_bytes(Encoding.PEM),
        'tls.key': b'synthetic-separate-tls-key',
    }
    db = b'{"version":4,"material":"synthetic"}'
    monkeypatch.setattr(material, 'qualify_database_payload', lambda value: value)
    receiver_role = 'kaori_runtime' if case == 'shared_role' else 'kaori_inventory_receiver'
    receiver_db = json.dumps({'version': 4, 'material': {
        'schema': 'kaori.inventory.editor_receiver_database.v1',
        'DATABASE_URL': f'postgresql://{receiver_role}:fixture-only@db/kaori'
                        '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
    }}).encode()
    target = enrollment / 'editor-review'
    if case == 'overwrite':
        target.mkdir()
        (target / 'preserve').touch()
    if case == 'unsafe_directory':
        enrollment.chmod(0o777)
    args = dict(binding=binding, dispatch=INTENT.dispatch, custody=custody, receiver_db=receiver_db, reviewer_db=db,
                expected_request_event_id=INTENT.review_event if case == 'wrong_request' else 1,
                database_version=5 if case == 'database_version' else 4)
    if case != 'valid':
        with pytest.raises(ValueError):
            material.stage_editor_review_material(enrollment, **args)
        assert target.exists() is (case == 'overwrite')
        assert not list(enrollment.glob('.editor-stage-*'))
        if case == 'overwrite':
            assert list(target.iterdir()) == [target / 'preserve']
        return
    material.stage_editor_review_material(enrollment, **args)

    def mode(path: str) -> tuple[int, int, int]:
        file = (target / Path(path)).stat()
        return file.st_uid, file.st_gid, file.st_mode & 0o777

    assert mode('authority/editor-publish-reviewer.pub') == (0, 0, 0o444)
    assert mode('channel') == (0, 1202, 0o710)
    assert mode('config/receiver.json') == (0, 0, 0o444)
    assert mode('receiver-postgresql-runtime.json') == (0, 0, 0o600)
    assert mode('reviewer-postgresql-runtime.json') == (1202, 1202, 0o600)
    assert mode('custody/root.key') == (1202, 1202, 0o600)
    assert json.loads((target / 'config/review.json').read_bytes())['review_event'] == INTENT.review_event
    from scripts.devcontainer import inventory_editor_launch as launch

    monkeypatch.setattr(launch, 'CONFIG', target / 'config')
    with pytest.raises(ValueError, match='not bound'):
        launch.read_receiver_request(binding, INTENT.dispatch)
    # The production projection bind-mounts config read-only; emulate only that
    # flag here and still exercise the real ownership, format and scope checks.
    real_statvfs = os.fstatvfs
    monkeypatch.setattr(os, 'fstatvfs', lambda fd: SimpleNamespace(f_flag=real_statvfs(fd).f_flag | os.ST_RDONLY))
    assert launch.read_receiver_request(binding, INTENT.dispatch) == 1
    assert not list(enrollment.glob('.editor-stage-*'))


@pytest.mark.parametrize('case', ['first', 'reattach', 'unknown_commit', 'invalid_role'])
def test_installer_custody_is_durable_before_commit_and_never_reissues(case, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from unittest.mock import Mock

    if os.geteuid() != 0:
        pytest.skip('requires synthetic protected installer fixture')
    project = 'kaori-dev-fresh-vscode-' + 'e' * 16
    enrollment = tmp_path / project / 'inventory-publisher' / ('a' * 64)
    enrollment.mkdir(parents=True, mode=0o755)
    binding = ReviewerBinding(project, INTENT.cluster, INTENT.connection, 11)
    pending = enrollment.parent / 'receiver-postgresql.pending.json'
    raw = json.dumps({'version': 4, 'material': {
        'schema': 'kaori.inventory.editor_receiver_database.v1',
        'DATABASE_URL': 'postgresql://kaori_inventory_receiver:fixture-only@db/kaori'
                        '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
    }}).encode()
    seen = []

    class Owner:
        def __enter__(self):
            seen.append('transaction')
            return self

        def __exit__(self, exc_type, *_):
            if exc_type is None:
                assert pending.read_bytes() == raw
                assert pending.stat().st_mode & 0o777 == 0o600
                seen.append('commit')
                if case == 'unknown_commit':
                    raise RuntimeError('DB commit result unknown')

        @contextmanager
        def cursor(self):
            yield 'owner cursor'

    def provision(cursor, *, database_version):
        assert cursor == 'owner cursor' and not pending.exists()
        assert database_version == 4
        return raw

    def verify(value, *, version):
        assert value == raw and version == 4 and pending.read_bytes() == raw
        if case == 'invalid_role':
            raise ValueError('Fixture receiver privileges rejected')
        seen.append('qualified')

    def stage(root, **kwargs):
        assert root == enrollment and kwargs['receiver_db'] == raw
        assert kwargs['expected_request_event_id'] == 1
        seen.append('staged')

    generate = Mock(side_effect=provision)
    monkeypatch.setattr(material, 'provision_editor_inventory_receiver', generate, raising=False)
    monkeypatch.setattr(material, '_verify_prepared_receiver', verify, raising=False)
    monkeypatch.setattr(material, 'stage_editor_review_material', stage)
    if case in ('reattach', 'invalid_role'):
        pending.write_bytes(raw)
        pending.chmod(0o600)
    args = dict(owner=Owner(), binding=binding, dispatch=INTENT.dispatch, expected_request_event_id=1,
                database_version=4, reviewer_db=b'reviewer-fixture', custody={})
    if case in ('invalid_role', 'unknown_commit'):
        with pytest.raises((RuntimeError, ValueError)):
            material.prepare_editor_review_installation(enrollment, **args)
        assert pending.read_bytes() == raw
    else:
        material.prepare_editor_review_installation(enrollment, **args)
    assert generate.call_count == (0 if case in ('reattach', 'invalid_role') else 1)
    assert seen == {
        'first': ['transaction', 'commit', 'qualified', 'staged'],
        'reattach': ['qualified', 'staged'],
        'unknown_commit': ['transaction', 'commit'],
        'invalid_role': [],
    }[case]
