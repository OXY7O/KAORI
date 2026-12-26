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

@pytest.mark.parametrize('case', [
    'auth_valid', 'auth_wrong_version', 'auth_wrong_role', 'auth_readback_drift',
    'valid', 'wrong_scope', 'wrong_db', 'exists', 'write_failure',
])
def test_pending_installer_material(case, tmp_path, monkeypatch):
    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer import inventory_editor_launch as launch
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    assert os.geteuid() == 0
    project = 'kaori-dev-fresh-vscode-' + 'e' * 16
    root = tmp_path / project / 'inventory-publisher' / ('a' * 64)
    root.mkdir(parents=True)
    cluster = INTENT.cluster
    scope = PublisherScope(cluster, 2, 1, 1000, 1201)
    intent = LocalInventoryStoreIntent(2, 9 if case == 'wrong_scope' else 1, cluster, 'kaori-automation',
                                       '10.233.64.0/18', '10.233.0.0/18')
    pending = PendingReviewerRequest(intent, 10, 11, 42, 'b' * 64)
    role = 'kaori_runtime' if case == 'wrong_db' else 'kaori_inventory_reviewer'
    envelope = json.dumps({'version': 4, 'material': {
        'schema': 'kaori.inventory.editor_reviewer_database.v1',
        'DATABASE_URL': f'postgresql://{role}:fixture-only@db/kaori'
                        '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
    }}).encode()
    auth_envelope = None
    if case.startswith('auth_'):
        auth_role = 'kaori_runtime' if case == 'auth_wrong_role' else 'kaori_inventory_authentication'
        auth_envelope = json.dumps({
            'version': 5 if case == 'auth_wrong_version' else 4,
            'material': {
                'schema': 'kaori.inventory.editor_authentication_database.v1',
                'DATABASE_URL': f'postgresql://{auth_role}:fixture-only@db:5432/kaori'
                                '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
            },
        }).encode()
    if case == 'auth_readback_drift':
        real_write = material._write

        def write_with_drift(path, data, uid, gid, mode):
            if path.name == 'authentication-postgresql-runtime.json':
                data += b' '
            return real_write(path, data, uid, gid, mode)

        monkeypatch.setattr(material, '_write', write_with_drift)
    dest = root / 'editor-pending-review'
    if case == 'exists':
        dest.mkdir()
        (dest / 'preserve').touch()
    if case == 'write_failure':
        def fail(*args):
            raise OSError('simulated write failure')
        monkeypatch.setattr(material, '_write', fail)

    def stage():
        material.stage_pending_review_material(root, project=project, scope=scope, pending=pending,
                                               database_version=4, reviewer_db=envelope, authentication_db=auth_envelope)

    if case not in ('valid', 'auth_valid'):
        with pytest.raises(OSError if case == 'write_failure' else ValueError):
            stage()
        assert sorted(p.name for p in root.iterdir()) == (['editor-pending-review'] if case == 'exists' else [])
        if case == 'exists':
            assert (dest / 'preserve').exists()
        return
    stage()
    expectations = {
        'config/pending.json': (0, 0, 0o444),
        'reviewer-postgresql-runtime.json': (1202, 1202, 0o600),
        'decision-channel': (1202, 1203, 0o2710),
    }
    if case == 'auth_valid':
        expectations['authentication-postgresql-runtime.json'] = (1203, 1203, 0o600)
        assert (dest / 'authentication-postgresql-runtime.json').read_bytes() == auth_envelope
    for name, expected in expectations.items():
        info = (dest / name).stat()
        assert (info.st_uid, info.st_gid, info.st_mode & 0o7777) == expected
    top_level = {name.split('/', 1)[0] for name in expectations}
    assert {p.name for p in dest.iterdir()} == top_level
    monkeypatch.setattr(launch, 'CONFIG', dest / 'config')
    monkeypatch.setattr(launch, 'publisher_scope', lambda: scope)
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET', project)
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_PROVIDER_ID', '1')
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_KV_MOUNT', 'kaori-automation')
    fs = os.fstatvfs
    monkeypatch.setattr(os, 'fstatvfs', lambda fd: SimpleNamespace(f_flag=fs(fd).f_flag | os.ST_RDONLY))
    assert launch.read_pending_decision() == pending


@pytest.mark.parametrize('case', ['qualified', 'missing_receiver', 'wrong_pin', 'wrong_version'])
def test_pending_material_separates_signer_receiver_and_publisher(case, tmp_path):
    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    assert os.geteuid() == 0
    project = 'kaori-dev-fresh-vscode-' + 'e' * 16
    root = tmp_path / project / 'inventory-publisher' / ('a' * 64)
    root.mkdir(parents=True)
    scope = PublisherScope(INTENT.cluster, 2, 1, 1000, 1201)
    pending = PendingReviewerRequest(LocalInventoryStoreIntent(
        2, 1, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18',
    ), 10, 11, 42, 'b' * 64)
    signer = Ed25519PrivateKey.generate()
    pin = signer.public_key().public_bytes_raw().hex().encode()
    custody = {'binding.json': json.dumps(dict(
        schema='kaori.inventory.editor_reviewer_binding.v1', project=project, cluster=INTENT.cluster,
        connection=2, reviewer_id=11,
    )).encode(), 'root.key': signer.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()),
        'root.pub': b'0' * 64 if case == 'wrong_pin' else pin}

    def db_material(role, version=4):
        return json.dumps({'version': version, 'material': {
            'schema': f'kaori.inventory.editor_{role}_database.v1',
            'DATABASE_URL': f'postgresql://kaori_inventory_{role}:fixture@db/kaori'
                            '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
        }}).encode()

    args = dict(project=project, scope=scope, pending=pending, database_version=4, reviewer_db=db_material('reviewer'),
                signer_custody=custody, receiver_db=None if case == 'missing_receiver' else
                db_material('receiver', 5 if case == 'wrong_version' else 4))
    final = root / 'editor-pending-review'
    if case != 'qualified':
        with pytest.raises(ValueError):
            material.stage_pending_review_material(root, **args)
        assert not final.exists()
        return
    material.stage_pending_review_material(root, **args)
    assert (final / 'publish-authority' / 'editor-publish-reviewer.pub').read_bytes() == pin + b'\n'
    assert not (final / 'publish-authority' / 'root.key').exists()
    assert (final / 'signer' / 'root.key').stat().st_uid == 1202
    assert (final / 'signer' / 'root.key').stat().st_mode & 0o777 == 0o600
    assert (final / 'receiver-postgresql-runtime.json').stat().st_uid == 0
    assert (final / 'grant-channel').stat().st_gid == 1202
    assert (final / 'grant-channel').stat().st_mode & 0o777 == 0o710


@pytest.mark.parametrize('case', ['commit', 'ambiguous_commit', 'request_drift', 'role_error'])
def test_native_pending_install_receipt_waits_for_roles_and_exact_request(case, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    if os.geteuid() != 0:
        pytest.skip('requires synthetic protected installer fixture')
    project = 'kaori-dev-fresh-vscode-' + 'e' * 16
    root = tmp_path / project / 'inventory-publisher' / ('a' * 64)
    root.mkdir(parents=True, mode=0o700)
    scope = PublisherScope(INTENT.cluster, 2, 1, 1000, 1201)
    pending = PendingReviewerRequest(LocalInventoryStoreIntent(
        2, 1, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18',
    ), 10, 11, 42, 'b' * 64)
    reservation = root / 'editor-pending-install.pending'
    verified = root / 'editor-pending-install.verified'
    observed = []

    class Owner:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, *_):
            if exc_type is None:
                assert reservation.is_file() and not verified.exists()
                observed.append('commit')
                if case == 'ambiguous_commit':
                    raise RuntimeError('ambiguous commit')

        @contextmanager
        def cursor(self):
            yield SimpleNamespace()

    def observe(cursor):
        observed.append('request')
        return None if case == 'request_drift' and observed.count('request') == 2 else pending

    def provision(cursor, **kwargs):
        assert reservation.is_file() and not verified.exists()
        assert kwargs == dict(database_version=4, connection_id=2, maker_id=10, checker_id=11)
        observed.append('roles')
        if case == 'role_error':
            raise RuntimeError('role error')
        return {'receiver_db': b'receiver', 'reviewer_db': b'reviewer', 'authentication_db': b'auth'}

    def stage(target, **kwargs):
        assert target == root and kwargs['pending'] == pending
        assert kwargs['receiver_db'] == b'receiver' and kwargs['authentication_db'] == b'auth'
        assert reservation.is_file() and not verified.exists()
        observed.append('stage')

    monkeypatch.setattr(material, 'provision_native_pending_inventory_roles', provision)
    monkeypatch.setattr(material, 'stage_pending_review_material', stage)
    args = dict(owner=Owner(), project=project, scope=scope, pending=pending, database_version=4,
                authentication_startup={}, signer_custody={}, observe_pending=observe)
    if case == 'commit':
        material.prepare_native_pending_review_installation(root, **args)
        assert verified.is_file() and not reservation.exists()
        assert observed == ['request', 'roles', 'stage', 'request', 'commit']
    else:
        with pytest.raises((RuntimeError, ValueError)):
            material.prepare_native_pending_review_installation(root, **args)
        assert reservation.is_file() and not verified.exists()
        with pytest.raises(ValueError, match='Preserve'):
            material.prepare_native_pending_review_installation(root, **args)


def test_installer_owned_pending_custody_is_stable_and_not_a_review_grant(tmp_path):
    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    if os.geteuid() != 0:
        pytest.skip('requires synthetic protected installer fixture')
    project = 'kaori-dev-fresh-vscode-' + 'e' * 16
    root = tmp_path / project / 'inventory-publisher' / ('a' * 64)
    root.mkdir(parents=True, mode=0o700)
    scope = PublisherScope(INTENT.cluster, 2, 1, 1000, 1201)
    pending = PendingReviewerRequest(LocalInventoryStoreIntent(
        2, 1, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18',
    ), 10, 11, 42, 'b' * 64)
    budget = {'schema': 'kaori.login_budget.redis_acl.v1', 'budget_key': 'a' * 64, 'password': 'c' * 64}
    signer, startup = material.prepare_installer_pending_custody(
        root, project=project, scope=scope, pending=pending, database_version=4, budget=budget,
    )
    assert set(signer) == {'binding.json', 'root.key', 'root.pub'}
    assert set(startup) == {'authentication.json', 'tls.crt', 'tls.key'}
    auth = json.loads(startup['authentication.json'])
    assert auth['version'] == 4
    assert auth['material']['budget_key'] == budget['budget_key']
    assert auth['material']['session_key'] != budget['budget_key']
    assert material.prepare_installer_pending_custody(
        root, project=project, scope=scope, pending=pending, database_version=4, budget=budget,
    ) == (signer, startup)
    wrong_checker = PendingReviewerRequest(pending.intent, 10, 12, 42, 'b' * 64)
    with pytest.raises(ValueError):
        material.prepare_installer_pending_custody(root, project=project, scope=scope,
                                                   pending=wrong_checker, database_version=4, budget=budget)
    assert not (root / 'editor-pending-review').exists()


@pytest.mark.parametrize('case', ['expired', 'unexpired', 'decision', 'proof', 'actor', 'snapshot', 'access',
                                  'new_expired', 'receipt', 'multiple_expired', 'intermediate_overlap',
                                  'intermediate_snapshot', 'intermediate_replay', 'intermediate_actor', 'intermediate_decision'])
def test_expired_generation_reconciliation_requires_distinct_current_undecided_snapshot(case):
    from datetime import UTC, datetime

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    now = datetime.now(UTC)
    scope = PublisherScope(INTENT.cluster, 2, 1, 1000, 1201)
    intent = LocalInventoryStoreIntent(2, 1, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18')
    old = PendingReviewerRequest(intent, 10, 11, 42, 'b' * 64)
    new = PendingReviewerRequest(intent, 10, 11, 45, 'c' * 64)

    def record(pending, requested):
        return {
            'state': 'pending', 'requester_id': pending.maker_id, 'assigned_reviewer_id': pending.checker_id,
            'requester_access': [1, 'database', False], 'reviewer_access': [2, 'database', True],
            'request_fingerprint': pending.request_fingerprint, 'inventory_fingerprint': 'd' * 64,
            'pod_cidr': intent.pod_cidr, 'service_cidr': intent.service_cidr,
            'requested_at': requested.isoformat(), 'expires_at': (requested + timedelta(minutes=15)).isoformat(),
            'publication_authorized': False, 'execution_authorized': False,
        }

    prior = record(old, now - timedelta(minutes=16 if case != 'unexpired' else 10))
    current = record(new, now - timedelta(seconds=1) if case != 'new_expired' else now - timedelta(minutes=16))
    if case == 'actor':
        current['assigned_reviewer_id'] = 12
    if case == 'snapshot':
        current['inventory_fingerprint'] = 'e' * 64
    if case == 'access':
        current['requester_access'] = [3, 'database', False]
    rows = [(42, 10, 'automation.inventory.publication_requested', prior)]
    if case == 'decision':
        rows.append((43, 11, 'automation.inventory.publication_reviewed', {}))
    if case == 'multiple_expired' or case.startswith('intermediate_'):
        prior = record(old, now - timedelta(minutes=32))
        rows = [(42, 10, 'automation.inventory.publication_requested', prior)]
        intermediate = dict(record(old, now - timedelta(minutes=16)), request_fingerprint='f' * 64)
        if case == 'intermediate_overlap':
            intermediate['requested_at'] = (now-timedelta(minutes=20)).isoformat()
        if case == 'intermediate_snapshot':
            intermediate['inventory_fingerprint'] = 'e' * 64
        if case == 'intermediate_replay':
            intermediate['request_fingerprint'] = old.request_fingerprint
        if case == 'intermediate_actor':
            intermediate['assigned_reviewer_id'] = 12
        rows.append((44, 10, 'automation.inventory.publication_reviewed' if case == 'intermediate_decision'
                     else 'automation.inventory.publication_requested', intermediate))
    rows.append((45, 10, 'automation.inventory.publication_requested', current))

    class Cursor:
        def execute(self, query, params):
            if 'authentication_action_proofs' in query:
                self.result = [(1,)] if case == 'proof' else []
            elif 'integration_instances' in query:
                self.result = [(case != 'receipt',)]
            else:
                self.result = rows

        def fetchall(self):
            return self.result

    if case in ('expired', 'multiple_expired'):
        material.verify_expired_pending_generation(Cursor(), scope=scope, previous=old, pending=new, now=now)
    else:
        with pytest.raises(ValueError):
            material.verify_expired_pending_generation(Cursor(), scope=scope, previous=old, pending=new, now=now)


@pytest.mark.parametrize('case', ['valid', 'pending', 'occupied', 'interrupted'])
def test_expired_generation_archive_preserves_all_three_protected_objects(case, tmp_path, monkeypatch):
    if os.geteuid() != 0:
        pytest.skip('requires synthetic protected installer fixture')
    root = tmp_path / 'enrollment'
    root.mkdir(mode=0o700)
    names = ('installer-review-custody', 'editor-pending-review', 'editor-pending-install.verified')
    for name in names[:2]:
        (root / name).mkdir(mode=0o700)
        (root / name / 'evidence').write_bytes(name.encode())
    (root / names[2]).write_bytes(b'original immutable verified receipt')
    (root / names[2]).chmod(0o600)
    if case == 'pending':
        (root / 'editor-pending-install.pending').write_bytes(b'unknown transaction')
    archive = root / 'expired-generation-42'
    if case == 'occupied':
        archive.mkdir(mode=0o700)
    if case == 'interrupted':
        original = material.os.rename

        def rename(source, target, *args, **kwargs):
            if Path(source).name == names[1]:
                raise OSError('simulated interruption')
            return original(source, target, *args, **kwargs)

        monkeypatch.setattr(material.os, 'rename', rename)
    if case in ('pending', 'occupied'):
        with pytest.raises(ValueError):
            material.archive_expired_generation(root, event_id=42, reservation=b'next generation')
        assert all((root / name).exists() for name in names)
        return
    if case == 'interrupted':
        with pytest.raises(OSError):
            material.archive_expired_generation(root, event_id=42, reservation=b'next generation')
        assert (root / 'editor-pending-install.pending').read_bytes() == b'next generation'
        assert (archive / names[0] / 'evidence').read_bytes() == names[0].encode()
        assert (root / names[1] / 'evidence').read_bytes() == names[1].encode()
        assert (root / names[2]).read_bytes() == b'original immutable verified receipt'
        return
    assert material.archive_expired_generation(root, event_id=42, reservation=b'next generation') == archive
    assert (root / 'editor-pending-install.pending').read_bytes() == b'next generation'
    assert all(not (root / name).exists() for name in names)
    assert (archive / names[2]).read_bytes() == b'original immutable verified receipt'
    assert all((archive / name / 'evidence').read_bytes() == name.encode() for name in names[:2])


@pytest.mark.parametrize('case', ['success', 'grant', 'role_drift', 'changed_request', 'stage_failure',
                                  'committed', 'committed_attempted', 'committed_unqualified'])
def test_recovery_reuses_original_roles_signer_and_tls_in_one_generation(case, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from dataclasses import asdict

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    assert os.geteuid() == 0
    project = 'kaori-dev-fresh-vscode-' + 'e' * 16
    root = tmp_path / project / 'inventory-publisher' / ('a' * 64)
    root.mkdir(parents=True, mode=0o700)
    scope = PublisherScope(INTENT.cluster, 2, 1, 1000, 1201)
    intent = LocalInventoryStoreIntent(2, 1, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18')
    old = PendingReviewerRequest(intent, 10, 11, 42, 'b' * 64)
    new = PendingReviewerRequest(intent, 10, 11, 45, 'c' * 64)
    budget = {'schema': 'kaori.login_budget.redis_acl.v1', 'budget_key': 'a' * 64, 'password': 'c' * 64}
    signer, startup = material.prepare_installer_pending_custody(
        root, project=project, scope=scope, pending=old, database_version=4, budget=budget,
    )

    def db_envelope(role):
        return json.dumps({'version': 4, 'material': {
            'schema': f'kaori.inventory.editor_{role}_database.v1',
            'DATABASE_URL': f'postgresql://kaori_inventory_{role}:fixture@db:5432/kaori'
                            '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
        }}).encode()

    credentials = {role + '_db': db_envelope(role) for role in ('receiver', 'reviewer', 'authentication')}
    material.stage_pending_review_material(root, project=project, scope=scope, pending=old, database_version=4,
                                           signer_custody=signer, authentication_startup=startup, **credentials)
    receipt = {'schema': 'kaori.inventory.editor_pending_install.v1', 'project': project,
               'enrollment_sha256': root.name, 'request_event_id': old.request_event_id,
               'request_fingerprint': old.request_fingerprint, 'scope': asdict(scope), 'database_version': 4,
               'publication_authorized': False, 'execution_authorized': False}
    raw = json.dumps(receipt, sort_keys=True).encode('ascii')
    material._write(root / 'editor-pending-install.verified', raw, 0, 0, 0o600)
    if case == 'grant':
        (root / 'editor-pending-review/grant-channel/old-grant').touch()

    committed = case.startswith('committed')
    grant_file = None
    if committed:
        grant_file = root / 'editor-pending-review/publish-authority/editor-publish-df78984f-e604-4c61-b339-3f5e5a5fc190.json'
        material._write(grant_file, b'fixture historical grant', 0, 0, 0o444)
        (root / 'socket').mkdir(mode=0o750)
        os.chown(root / 'socket', scope.writer_uid, scope.writer_uid)
        if case == 'committed_attempted':
            (root / 'socket/df78984f-e604-4c61-b339-3f5e5a5fc190.attempted').write_bytes(b'attempted')

    if not (root / 'socket').exists():
        (root / 'socket').mkdir(mode=0o750)
        os.chown(root / 'socket', scope.writer_uid, scope.writer_uid)

    class Owner:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        @contextmanager
        def cursor(self):
            yield SimpleNamespace()

    checked = []

    def observe(cursor, *, scope):
        return new if case != 'changed_request' or not checked else old

    def verify(cursor, *, scope, previous, pending, now):
        assert not committed
        assert previous == old and pending == new

    def verify_committed(cursor, *, scope, previous, grant, pin, now, successor):
        assert previous == old and successor == new and grant == b'fixture historical grant'
        assert pin == signer['root.pub'].strip() + b'\n'
        if case == 'committed_unqualified':
            raise ValueError('historical review denied')
        return 43

    def qualify(values):
        assert values == credentials
        checked.append(True)
        if case == 'role_drift':
            raise ValueError('role mismatch')

    def never(*args, **kwargs):
        raise AssertionError('existing signer, TLS and role identities must never be regenerated')

    monkeypatch.setattr(material, 'observe_native_pending_review', observe)
    monkeypatch.setattr(material, 'verify_expired_no_grant_history',
                        lambda cursor, *, scope, previous, successor, now:
                        verify(cursor, scope=scope, previous=previous, pending=successor, now=now))
    monkeypatch.setattr(material, 'verify_expired_committed_review', verify_committed)
    monkeypatch.setattr(material, 'provision_native_pending_inventory_roles', never)
    monkeypatch.setattr(material, 'prepare_reviewer_tls', never)
    if case == 'stage_failure':
        def fail(*args, **kwargs):
            raise OSError('stage failure')

        monkeypatch.setattr(material, 'stage_pending_review_material', fail)
    args = dict(owner=Owner(), project=project, scope=scope, pending=new, database_version=4, budget=budget,
                qualify_existing_roles=qualify)
    if case not in ('success', 'committed'):
        with pytest.raises((ValueError, OSError)):
            material.reconcile_native_pending_review_installation(root, **args)
        assert (root / 'editor-pending-install.verified').read_bytes() == raw
        assert not (root / 'expired-generation-42').exists()
        return
    material.reconcile_native_pending_review_installation(root, **args)
    archive = root / 'expired-generation-42'
    assert (archive / 'editor-pending-install.verified').read_bytes() == raw
    if grant_file is not None:
        assert (archive / 'editor-pending-review/publish-authority' / grant_file.name).read_bytes() == b'fixture historical grant'
        assert not grant_file.exists()
    assert (archive / 'installer-review-custody/root.key').read_bytes() == signer['root.key']
    for path in ('root.key', 'root.pub', 'reviewer-tls/tls.crt', 'reviewer-tls/tls.key'):
        assert (root / 'installer-review-custody' / path).read_bytes() == (
            archive / 'installer-review-custody' / path).read_bytes()
    for role, value in credentials.items():
        assert (root / 'editor-pending-review' / (role.removesuffix('_db') + '-postgresql-runtime.json')).read_bytes() == value
    assert json.loads((root / 'editor-pending-install.verified').read_bytes())['request_event_id'] == 45
    auth = json.loads((root / 'installer-review-custody/authentication.json').read_bytes())['material']
    prior = json.loads(startup['authentication.json'])['material']
    assert auth['session_key'] != prior['session_key']
    assert auth['budget_key'] == prior['budget_key'] and auth['redis_uri'] == prior['redis_uri']
    assert not (root / 'editor-pending-install.pending').exists()


@pytest.mark.parametrize('case', ['exact', 'extra', 'missing'])
def test_recovery_requires_exact_effective_relation_privilege_set(case):
    from scripts.devcontainer import inventory_publisher_activation as activation
    from scripts.server_database_boundary import INVENTORY_RECEIVER_READ_COLUMNS

    columns = {(table, column, 'SELECT') for table, names in INVENTORY_RECEIVER_READ_COLUMNS.items() for column in names}
    actual = {('public', table, column, privilege) for table, column, privilege in columns}
    if case == 'extra':
        actual.add(('public', 'users', 'password_hash', 'SELECT'))
    if case == 'missing':
        actual.remove(next(iter(actual)))
    all_columns = {('public', table, column) for table, column, _ in columns}
    if case == 'exact':
        activation.qualify_recovery_relation_grants('receiver', all_columns, actual)
    else:
        with pytest.raises(ValueError):
            activation.qualify_recovery_relation_grants('receiver', all_columns, actual)


@pytest.mark.parametrize('case', ['expired', 'current', 'decision', 'proof', 'receipt', 'request_drift',
                                  'successor', 'successor_decision', 'successor_overlap', 'successor_actor',
                                  'successor_proof', 'successor_receipt', 'successor_replay', 'successor_scope',
                                  'expired_unused_proof', 'live_unused_proof', 'expired_consumed_proof',
                                  'malformed_proof'])
def test_failed_launch_history_denies_any_decision_proof_or_receipt(case):
    from datetime import UTC, datetime

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    now = datetime.now(UTC)
    scope = PublisherScope(INTENT.cluster, 2, 1, 1000, 1201)
    intent = LocalInventoryStoreIntent(2, 1, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18')
    old = PendingReviewerRequest(intent, 10, 11, 42, 'b'*64)
    record = {'state': 'pending', 'requester_id': 10, 'assigned_reviewer_id': 11,
              'request_fingerprint': old.request_fingerprint, 'inventory_fingerprint': 'd'*64,
              'pod_cidr': intent.pod_cidr, 'service_cidr': intent.service_cidr,
              'requester_access': [1, 'database', False], 'reviewer_access': [2, 'database', True],
              'requested_at': (now-timedelta(minutes=16)).isoformat(),
              'expires_at': (now+timedelta(minutes=1) if case=='current' else now-timedelta(minutes=1)).isoformat(),
              'publication_authorized': False, 'execution_authorized': False}

    class Cursor:
        def execute(self, query, args):
            if 'authentication_action_proofs' in query:
                self.rows = [(1,)] if case in ('proof', 'successor_proof', 'malformed_proof') else []
                if case in ('expired_unused_proof', 'live_unused_proof', 'expired_consumed_proof'):
                    issued = now - timedelta(minutes=4)
                    expiry = now + timedelta(minutes=1) if case == 'live_unused_proof' else now - timedelta(minutes=2)
                    consumed = now - timedelta(minutes=3) if case == 'expired_consumed_proof' else None
                    self.rows = [(issued, expiry, consumed)]
            elif 'public.users' in query:
                self.rows = [(10, 1, 'database', False, True, None), (11, 2, 'database', True, True, None)]
            elif 'integration_instances' in query:
                self.rows = [(case not in ('receipt', 'successor_receipt'),)]
            else:
                self.rows = [(43 if case=='request_drift' else 42, 10,
                              'automation.inventory.publication_reviewed' if case=='decision' else
                              'automation.inventory.publication_requested', record)]
                if case.startswith('successor'):
                    later = dict(record, request_fingerprint='e'*64,
                                 requested_at=(now-timedelta(seconds=30)).isoformat(),
                                 expires_at=(now+timedelta(minutes=14)).isoformat())
                    if case == 'successor_overlap':
                        later['requested_at'] = (now-timedelta(minutes=2)).isoformat()
                    if case == 'successor_replay':
                        later['request_fingerprint'] = old.request_fingerprint
                    if case == 'successor_scope':
                        later['pod_cidr'] = '10.234.0.0/18'
                    self.rows.append((45, 12 if case == 'successor_actor' else 10,
                                      'automation.inventory.publication_reviewed' if case == 'successor_decision' else
                                      'automation.inventory.publication_requested', later))

        def fetchall(self):
            return self.rows

    if case in ('expired', 'successor', 'expired_unused_proof'):
        material.verify_failed_request_history(Cursor(), scope=scope, pending=old, now=now)
    else:
        with pytest.raises(ValueError):
            material.verify_failed_request_history(Cursor(), scope=scope, pending=old, now=now)


@pytest.mark.parametrize('case', ['success', 'proof', 'grant', 'started_timeout', 'started_timeout_proof',
                                  'started_timeout_digest', 'started_timeout_missing'])
def test_failed_launch_archive_keeps_receipts_and_old_generation_before_container_cleanup(case, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from dataclasses import asdict

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer import inventory_publisher_activation as activation
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    assert os.geteuid() == 0
    project = 'kaori-dev-fresh-vscode-' + 'e'*16
    state = tmp_path / project
    state.mkdir(mode=0o700)
    os.chown(state, 1000, 1000)
    root = state / 'inventory-publisher' / ('a'*64)
    root.mkdir(parents=True, mode=0o700)
    (root/'socket').mkdir(mode=0o750)
    scope = PublisherScope(INTENT.cluster, 2, 1, 1000, 1201)
    intent = LocalInventoryStoreIntent(2, 1, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18')
    old = PendingReviewerRequest(intent, 10, 11, 42, 'b'*64)
    budget = {'schema': 'kaori.login_budget.redis_acl.v1', 'budget_key': 'a'*64, 'password': 'c'*64}
    signer, startup = material.prepare_installer_pending_custody(root, project=project, scope=scope, pending=old,
                                                                database_version=4, budget=budget)
    def db(role):
        return json.dumps({'version': 4, 'material': {'schema': f'kaori.inventory.editor_{role}_database.v1',
            'DATABASE_URL': f'postgresql://kaori_inventory_{role}:fixture@db:5432/kaori'
                            '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt'}}).encode()
    credentials = {role+'_db': db(role) for role in ('receiver', 'reviewer', 'authentication')}
    material.stage_pending_review_material(root, project=project, scope=scope, pending=old, database_version=4,
                                           signer_custody=signer, authentication_startup=startup, **credentials)
    old_dir = root/'editor-pending-review'
    material._write(root/'editor-pending-install.verified', json.dumps({
        'scope': asdict(scope), 'request_event_id': 42, 'request_fingerprint': 'b'*64,
        'publication_authorized': False, 'execution_authorized': False, 'database_version': 4,
    }).encode(), 0, 0, 0o600)
    receipt = json.dumps({'target': project, 'enrollment_sha256': root.name, 'exclusive_editor': True,
        'tool_image': 'sha256:'+'c'*64, 'tooling_source': 'd'*40, 'image': 'sha256:'+'e'*64,
        'scope': asdict(scope), 'publication_authorized': False, 'execution_authorized': False,
        'editor_dispatch_authorized': False}).encode()
    from hashlib import sha256
    evidence = {'project': project, 'activation_sha256': sha256(receipt).hexdigest(), 'attempt_image': 'sha256:'+'c'*64,
                'attempt_source': 'd'*40, 'request_event_id': 42, 'workspace_id': 'f'*64, 'workspace_started_at': 'start'}
    started = case.startswith('started_timeout')
    activation_name = 'local-pending-publication-activation.verified' if started else 'local-pending-publication-activation.pending'
    private_log = b'Traceback: synthetic private output\n' * 160 if started else None
    if started:
        from scripts.devcontainer.portable_docker import failed_launch_authentication_log_evidence

        evidence['activation_name'] = activation_name
        evidence['authentication_log'] = failed_launch_authentication_log_evidence(private_log)
        if case == 'started_timeout_digest':
            private_log += b'changed'
        if case == 'started_timeout_missing':
            private_log = None
    material._write(state/activation_name, receipt, 1000, 1000, 0o600)
    journal = json.dumps(evidence).encode()
    material._write(state/'failed-launch-cleanup.pending', journal, 1000, 1000, 0o600)
    observation = json.dumps({'schema': 'kaori.inventory.editor_authentication_exclusive_observation.v1',
        'project': project, 'request_fingerprint': 'b'*64, 'workspace_id': 'f'*64, 'workspace_started_at': 'start',
        'workspace_image': 'sha256:'+'e'*64, 'web_exclusion_verified': True, 'restricted_acl_verified': True}).encode()
    obs = old_dir/'authentication-startup/exclusive-observation.json'
    material._write(obs, observation, 0, 1203, 0o440)
    if case == 'grant':
        (old_dir/'grant-channel/grant').touch()

    def read(root, name, mode, **kwargs):
        if name == 'inventory-authentication-budget.json':
            return json.dumps(budget).encode(), NOW
        if name == 'redis.env':
            return b'REDIS_PASSWORD=fixture\n', NOW
        if name == 'postgres-bootstrap.env':
            return b'POSTGRES_PASSWORD=fixture\n', NOW
        return (root/name).read_bytes(), NOW

    class DB:
        def set_session(self, *, readonly):
            assert readonly

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        @contextmanager
        def cursor(self):
            yield SimpleNamespace()

    def verify(cursor, *, scope, pending, now):
        if case in ('proof', 'started_timeout_proof'):
            raise ValueError('proof exists')

    monkeypatch.setattr(activation, 'read_protected', read)
    monkeypatch.setattr(material, 'install_existing_authentication_budget', lambda *_, **_kw: budget)
    monkeypatch.setattr(activation, 'verify_existing_pending_roles', lambda values, **kw: None if values == credentials else
                        pytest.fail('credential drift'))
    monkeypatch.setattr(material, 'verify_failed_request_history', verify)
    monkeypatch.setattr('psycopg2.connect', lambda **_: DB())
    monkeypatch.setattr('redis.Redis', lambda **_: DB())
    archive = root/'failed-launch-42'
    if case not in ('success', 'started_timeout'):
        with pytest.raises(ValueError):
            activation.archive_failed_pending_launch(state, state, evidence=evidence, authentication_log=private_log)
        assert obs.exists() and not archive.exists()
    else:
        activation.archive_failed_pending_launch(state, state, evidence=evidence, authentication_log=private_log)
        assert not obs.exists()
        assert (archive/'exclusive-observation.json').read_bytes() == observation
        assert (archive/'attempt.json').read_bytes() == journal
        if started:
            archived_log = archive / 'authentication.log'
            assert archived_log.read_bytes() == private_log
            assert archived_log.stat().st_uid == 0
            assert archived_log.stat().st_mode & 0o777 == 0o600
            assert private_log not in journal
        else:
            assert not (archive / 'authentication.log').exists()
        assert (archive/('activation.verified' if started else 'activation.pending')).read_bytes() == receipt
    assert (state/activation_name).read_bytes() == receipt
    assert (root/'editor-pending-install.verified').is_file()
    assert (old_dir/'reviewer-postgresql-runtime.json').read_bytes() == credentials['reviewer_db']


def test_protected_canonical_tls_leaf_is_distinct_and_preserves_legacy(tmp_path):
    import shutil

    from scripts.devcontainer.inventory_editor_reviewer_tls import _check, prepare_reviewer_tls

    openssl = shutil.which('openssl')
    assert openssl is not None
    legacy, canonical = tmp_path / 'legacy', tmp_path / 'canonical'
    for directory in (legacy, canonical):
        directory.mkdir(mode=0o700)
    legacy_pin = prepare_reviewer_tls(legacy)
    canonical_pin = prepare_reviewer_tls(canonical, host='localhost')
    assert canonical_pin != legacy_pin
    assert prepare_reviewer_tls(canonical, host='localhost') == canonical_pin
    assert prepare_reviewer_tls(legacy) == legacy_pin
    with pytest.raises(ValueError, match='different hostname'):
        _check(openssl, canonical / 'reviewer-tls/tls.crt', canonical / 'reviewer-tls/tls.key')
    with pytest.raises(ValueError, match='different hostname'):
        prepare_reviewer_tls(legacy, host='localhost')
    assert prepare_reviewer_tls(legacy) == legacy_pin


def test_failed_launch_private_log_evidence_is_bounded_and_digest_only():
    from hashlib import sha256

    from scripts.devcontainer.portable_docker import (
        FAILED_LAUNCH_AUTH_LOG_LIMIT,
        TransportRefusal,
        failed_launch_authentication_log_evidence,
    )

    raw = b'Traceback private fixture\n' * 200
    assert len(raw) > 4096
    assert failed_launch_authentication_log_evidence(raw) == {'sha256': sha256(raw).hexdigest(), 'bytes': len(raw)}
    for invalid in (b'', b'x' * (FAILED_LAUNCH_AUTH_LOG_LIMIT + 1)):
        with pytest.raises(TransportRefusal):
            failed_launch_authentication_log_evidence(invalid)


@pytest.mark.parametrize('case', ['valid', 'wrong-request', 'wrong-receipt', 'existing', 'bad-key', 'channel-busy'])
def test_canonical_material_reuses_only_existing_session_key(case, tmp_path):
    from dataclasses import asdict

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    if os.geteuid() != 0:
        pytest.skip('requires synthetic protected installer fixture')
    project = 'kaori-dev-fresh-vscode-' + 'e' * 16
    enrollment = tmp_path / project / 'inventory-publisher' / ('a' * 64)
    enrollment.mkdir(parents=True, mode=0o700)
    scope = PublisherScope(INTENT.cluster, 2, 1, 1000, 1201)
    pending = PendingReviewerRequest(LocalInventoryStoreIntent(
        2, 1, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18',
    ), 10, 11, 42, 'b' * 64)
    root = enrollment / 'editor-pending-review'
    material._directory(root, 0, 0, 0o711)
    material._directory(root / 'config', 0, 0, 0o755)
    material._directory(root / 'authentication-startup', 0, 1203, 0o750)
    material._directory(root / 'decision-channel', 1202, 1203, 0o2710)
    material._directory(root / 'grant-channel', 0, 1202, 0o710)
    request = {
        'schema': 'kaori.inventory.pending_reviewer.v1', 'project': project, 'cluster': scope.cluster,
        'connection': scope.connection, 'provider_id': scope.provider_id, 'maker_id': pending.maker_id,
        'checker_id': pending.checker_id, 'request_event_id': 43 if case == 'wrong-request' else pending.request_event_id,
        'request_fingerprint': pending.request_fingerprint, 'pod_cidr': pending.intent.pod_cidr,
        'service_cidr': pending.intent.service_cidr,
    }
    material._write(root / 'config/pending.json', json.dumps(request).encode(), 0, 0, 0o444)
    receipt = {
        'schema': 'kaori.inventory.editor_pending_install.v1', 'project': project,
        'enrollment_sha256': enrollment.name, 'request_event_id': pending.request_event_id,
        'request_fingerprint': pending.request_fingerprint, 'scope': asdict(scope),
        'database_version': 5 if case == 'wrong-receipt' else 4,
        'publication_authorized': False, 'execution_authorized': False,
    }
    material._write(enrollment / 'editor-pending-install.verified', json.dumps(receipt).encode(), 0, 0, 0o600)
    original = {'version': 4, 'material': {
        'schema': 'kaori.inventory.editor_authentication_startup.v1',
        'session_key': ('z' if case == 'bad-key' else 'c') * 64,
        'budget_key': 'd' * 64, 'redis_uri': 'redis://fixture-do-not-copy',
    }}
    original_path = root / 'authentication-startup/authentication.json'
    material._write(original_path, json.dumps(original).encode(), 1203, 1203, 0o600)
    db_envelope = {'version': 4, 'material': {
        'schema': 'kaori.inventory.editor_authentication_database.v1',
        'DATABASE_URL': 'postgresql://kaori_inventory_authentication:fixture@db:5432/kaori?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
    }}
    db_file = root / 'authentication-postgresql-runtime.json'
    material._write(db_file, json.dumps(db_envelope).encode(), 1203, 1203, 0o600)
    target = root / 'canonical-authority'
    if case == 'existing':
        target.mkdir()
        (target / 'preserve').touch()
    if case == 'channel-busy':
        (root / 'decision-channel/foreign').touch()
    args = dict(project=project, scope=scope, pending=pending, database_version=4)
    if case != 'valid':
        with pytest.raises(ValueError):
            material.stage_canonical_review_session(enrollment, **args)
        assert target.exists() is (case == 'existing')
        return
    material.stage_canonical_review_session(enrollment, **args)
    value = json.loads((target / 'canonical-session.json').read_bytes())
    assert value == {'version': 4, 'material': {
        'schema': 'kaori.inventory.canonical_review_session.v1', 'connection': 2, 'checker_id': 11,
        'request_event_id': 42, 'request_fingerprint': 'b' * 64, 'session_key': 'c' * 64,
    }}
    file = (target / 'canonical-session.json').stat()
    assert (file.st_uid, file.st_gid, file.st_mode & 0o777) == (1000, 1000, 0o600)
    socket = (target / 'decision-channel').stat()
    assert (socket.st_uid, socket.st_gid, socket.st_mode & 0o7777) == (1202, 1000, 0o2710)
    assert json.loads(original_path.read_bytes()) == original
    assert {path.name for path in target.iterdir()} == {'canonical-session.json', 'canonical-proof-db.json', 'decision-channel'}
    proof_file = target / 'canonical-proof-db.json'
    assert proof_file.read_bytes() == db_file.read_bytes()
    assert (proof_file.stat().st_uid, proof_file.stat().st_gid, proof_file.stat().st_mode & 0o777) == (1000, 1000, 0o600)
    with pytest.raises(ValueError):
        material.stage_canonical_review_session(enrollment, **args)


@pytest.mark.parametrize('case', ['valid', 'live', 'wrong_signature', 'wrong_review', 'wrong_snapshot',
                                  'wrong_actor', 'wrong_proof', 'unconsumed', 'receipt', 'duplicate',
                                  'completed', 'completed_live', 'completed_wrong_receipt',
                                  'completed_no_parser', 'completed_no_audit', 'completed_wrong_signature',
                                  'no_grant', 'no_grant_wrong_proof', 'no_grant_receipt', 'no_grant_live'])
def test_expired_committed_review_requires_historical_signature_and_consumed_proof(case):
    from datetime import UTC, datetime
    from hashlib import sha256
    from uuid import NAMESPACE_OID, uuid5

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import editor_publication_binding
    from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import (
        PublicationDispatch,
        PublicationIntent,
    )
    from app.infrastructure_automation.kubernetes.inventory_publication_review import make_inventory_publication_request
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    now = datetime.now(UTC)
    scope = INTENT.dispatch.scope
    intent = LocalInventoryStoreIntent(scope.connection, scope.provider_id, scope.cluster, 'kaori-automation',
                                       '10.233.64.0/18', '10.233.0.0/18')
    requested = now - timedelta(minutes=20)
    reference = InventoryStoreReference(scope.provider_id, 'openbao', scope.cluster, intent.mount, scope.connection, 'd' * 64)
    request = make_inventory_publication_request(reference, requester_id=10, now=requested)
    pending = PendingReviewerRequest(intent, 10, 11, 42, request.fingerprint)
    expiry = requested + timedelta(minutes=15)
    reviewed = requested + timedelta(minutes=2)
    record = {'state': 'pending', 'requester_id': 10, 'assigned_reviewer_id': 11,
              'request_fingerprint': pending.request_fingerprint, 'inventory_fingerprint': 'd' * 64,
              'pod_cidr': intent.pod_cidr, 'service_cidr': intent.service_cidr,
              'requester_access': [1, 'database', False], 'reviewer_access': [2, 'database', True],
              'requested_at': requested.isoformat(), 'expires_at': expiry.isoformat(),
              'publication_authorized': False, 'execution_authorized': False}
    review = dict(record, state='reviewed', reviewer_id=11, request_event_id=42, reviewed_at=reviewed.isoformat())
    if case == 'wrong_snapshot':
        review['inventory_fingerprint'] = 'e' * 64
    event = 43
    operation = str(uuid5(NAMESPACE_OID, f'kaori:inventory:{scope.cluster}:{scope.connection}:{event}'))
    binding = PublicationIntent(operation, PublicationDispatch(scope, 10, event), 'd' * 64, expiry)
    key = Ed25519PrivateKey.generate()
    signed_key = Ed25519PrivateKey.generate() if case in ('wrong_signature', 'completed_wrong_signature') else key
    payload = dict(editor_publication_binding(binding), issued_at=reviewed.isoformat(),
                   expires_at=(reviewed + timedelta(minutes=2)).isoformat())
    if case == 'wrong_review':
        payload['review_event'] = 44
    raw = canonical_statement({'payload': payload, 'signature': signed_key.sign(canonical_statement(payload)).hex()})
    pin = key.public_key().public_bytes_raw().hex().encode()
    digest = sha256(canonical_statement({
        'purpose': 'kaori.inventory_review_decision.v1', 'action': 'approve',
        'connection': scope.connection, 'provider': scope.provider_id, 'provider_key': 'openbao',
        'cluster': scope.cluster, 'mount': intent.mount, 'request_event': 42,
        'request_fingerprint': pending.request_fingerprint, 'snapshot_fingerprint': 'd' * 64,
    })).hexdigest()

    class Cursor:
        def execute(self, query, args):
            if 'authentication_action_proofs' in query:
                row = ('e' * 64 if case in ('wrong_proof', 'no_grant_wrong_proof') else digest, reviewed - timedelta(seconds=10),
                       reviewed + timedelta(seconds=30), None if case == 'unconsumed' else reviewed, None)
                self.rows = [row, row] if case == 'duplicate' else [row]
            elif 'public.users' in query:
                self.rows = [(10, 1, 'database', False, True, None),
                             (11, 2, 'database', True, True, None)]
            elif 'integration_instances' in query:
                if case.startswith('completed'):
                    from app.infrastructure_automation.kubernetes.source_policy import ANSIBLE_CORE_VERSION
                    self.rows = [({'schema_version': 1, 'version': 1, 'provider_id': scope.provider_id,
                                   'provider_key': 'openbao', 'cluster_id': scope.cluster, 'mount': intent.mount,
                                   'fingerprint': 'e' * 64 if case == 'completed_wrong_receipt' else 'd' * 64,
                                   'pod_cidr': intent.pod_cidr, 'service_cidr': intent.service_cidr,
                                   'source_repository': 'owner/operations', 'source_sha': 'a' * 40,
                                   'host_registry_fingerprint': 'c' * 64,
                                   'provider_origin_sha256': sha256(b'https://secret-store:8200').hexdigest(),
                                   'observed_at': (reviewed + timedelta(seconds=1)).isoformat(),
                                   'execution_authorized': False,
                                   'ansible_inventory_parser': 'not_checked' if case == 'completed_no_parser' else 'verified',
                                   'ansible_core_version': ANSIBLE_CORE_VERSION},)]
                else:
                    self.rows = [(case not in ('receipt', 'no_grant_receipt'),)]
            elif 'public.notifications' in query:
                self.rows = [(0 if case == 'completed_no_audit' else 1, 1)]
            elif 'SELECT action FROM public.audit_events' in query:
                self.rows = [('automation.inventory.publication_requested',), ('automation.inventory.publication_reviewed',)]
            else:
                self.rows = [(42, 10, 'automation.inventory.publication_requested', record),
                             (43, 12 if case == 'wrong_actor' else 11,
                              'automation.inventory.publication_reviewed', review)]

        def fetchall(self):
            return self.rows

    args = dict(scope=scope, previous=pending, grant=raw, pin=pin,
                now=reviewed + timedelta(minutes=1) if case in ('live', 'completed_live') else now)
    if case.startswith('no_grant'):
        args = dict(scope=scope, previous=pending, now=reviewed + timedelta(minutes=1)
                    if case == 'no_grant_live' else now)
        if case == 'no_grant':
            assert material.verify_expired_no_grant_history(Cursor(), **args) is None
        else:
            with pytest.raises(ValueError):
                material.verify_expired_no_grant_history(Cursor(), **args)
        return
    verify = (material.verify_completed_committed_publication if case.startswith('completed')
              else material.verify_expired_committed_review)
    if case in ('valid', 'completed', 'completed_live'):
        assert verify(Cursor(), **args) == event
    else:
        with pytest.raises(ValueError):
            verify(Cursor(), **args)
