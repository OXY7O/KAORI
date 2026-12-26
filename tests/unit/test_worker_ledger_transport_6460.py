"""Live transport boundary and exact role proof tests; no live credentials."""

from types import SimpleNamespace

import pytest

from app.bootstrap import worker_authority_ledger_operator as ledger
from scripts.devcontainer import worker_authority_ledger_launcher as launcher
from scripts.devcontainer import worker_ledger_transport as svc
from scripts.devcontainer.worker_authority_principals import verify_role_proof
from tests.unit.test_worker_authority_principals_6460 import NOW, fixture


def test_only_registered_reviewer_can_authenticate_fixed_ledger_read():
    p, keys = fixture()
    nonce = 'f' * 64
    proof = svc.prove_ledger_read(p, keys['reviewer'], nonce=nonce, now=NOW)
    assert verify_role_proof(
        p,
        proof.statement,
        proof.signature,
        role='reviewer',
        operation='read-ledger',
        content_ref=ledger.ledger_read_ref(p),
        nonce=nonce,
        now=NOW,
    )
    with pytest.raises(ValueError):
        svc.prove_ledger_read(p, keys['observer'], nonce=nonce, now=NOW)
    with pytest.raises(ValueError):
        svc.prove_ledger_read(p, keys['reviewer'], nonce='wrong', now=NOW)
    assert svc.decode_read_proof(svc.encode_read_proof(proof), expected_nonce=nonce) == proof
    assert svc.decode_read_proof(svc.encode_read_proof(proof), expected_nonce='0' * 64) is None


def test_authentication_and_rollback_survive_no_current_ledger(monkeypatch):
    p, keys = fixture()
    nonce = 'f' * 64
    proof = svc.prove_ledger_read(p, keys['reviewer'], nonce=nonce, now=NOW)
    native = (p.review_identity_ref, p.measurement_identity_ref, p.review_root, p.runtime_root)
    calls = []
    monkeypatch.setattr(ledger, 'read_protected_appointment', lambda **kwargs: p)
    monkeypatch.setattr(ledger, 'begin_security_review_transaction', lambda: calls.append('begin'))
    monkeypatch.setattr(
        ledger,
        'db',
        SimpleNamespace(
            session=lambda: SimpleNamespace(
                in_transaction=lambda: False,
                new=set(),
                dirty=set(),
                deleted=set(),
                rollback=lambda: calls.append('rollback'),
            )
        ),
    )
    monkeypatch.setattr(
        ledger, 'discover_current_runtime_ledger', lambda *, connection_id: (calls.append(connection_id), None)[1]
    )
    result = ledger.read_bound_ledger_result(
        project=p.project,
        cluster=p.cluster,
        connection_id=p.connection_id,
        verified_native=native,
        nonce=nonce,
        statement=proof.statement,
        signature=proof.signature,
        clock=lambda: NOW,
    )
    assert result is not None and result.state == 'not_qualified' and result.wire is None
    assert calls == ['begin', p.connection_id, 'rollback']
    calls.clear()
    invalid = ledger.read_bound_ledger_result(
        project=p.project,
        cluster=p.cluster,
        connection_id=p.connection_id,
        verified_native=native,
        nonce=nonce,
        statement=proof.statement,
        signature=b'0' * 64,
        clock=lambda: NOW,
    )
    assert invalid is None and calls == []


def test_isolated_jobs_never_co_mount_role_key_and_database():
    common = launcher.LedgerJobScope(
        project='kaori-dev-fresh-vscode-' + 'a' * 16,
        cluster='12345678-1234-4321-8765-123456789abc',
        source='a' * 40,
        native_source='b' * 40,
        image='sha256:' + 'c' * 64,
        checkout='/workspace/source',
        connection_id=2,
        nonce='d' * 64,
    )
    signer = launcher.ledger_job(**common, operation='prove', db_version=None, review_scope=None)
    reader = launcher.ledger_job(
        **common,
        operation='read',
        db_version=1,
        review_scope={
            'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
        },
    )
    assert signer[signer.index('--network') + 1] == 'none'
    assert reader[reader.index('--network') + 1] == common['project'] + '_default'

    def key(args):
        return any('reviewer/identity.pem' in a for a in args)

    def database(args):
        return any('postgresql-runtime.json' in a for a in args)

    assert key(signer) and not database(signer)
    assert database(reader) and not key(reader)
    for args in (signer, reader):
        assert '--read-only' in args and not any(
            'docker.sock' in a or 'integration-keyring' in a or 'flask-signing' in a or 'redis-clients' in a
            for a in args
        )


def test_portable_ledger_observation_has_no_interactive_or_write_action():
    from tests.unit.test_devcontainer_portable_adapter import HOST

    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-ledger-observe', '2')
    assert args[args.index('--network') + 1] == 'none'
    assert '--interactive' not in args and '--tty' not in args
    assert args[-2:] == ['worker-ledger-observe', '2']
    for invalid in (None, '0', '2;echo BAD'):
        with pytest.raises(RuntimeError):
            HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-ledger-observe', invalid)
