from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent

BASE = 'https://reviewer.localhost:5444'
INTENT = LocalInventoryStoreIntent(2, 1, 'cluster-fixture', 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16')
PASSWORD = 'fixture-password'
FACTOR = '123456'
PROOF = 'a' * 43


@pytest.fixture
def ingress(monkeypatch):
    from scripts.devcontainer import inventory_editor_reviewer_confirmation as module

    assert hasattr(module, 'create_pending_reviewer_app'), 'missing pending reviewer ingress'
    pending = module.PendingReviewerRequest(INTENT, maker_id=8, checker_id=11, request_event_id=19,
                                            request_fingerprint='b' * 64)
    identity = Mock(return_value=module.AdmittedChecker(11, 7))
    confirm = Mock(return_value=PROOF)
    commit = Mock(return_value={'publication_authorized': False})
    monkeypatch.setattr(module, 'confirm_inventory_approval_identity', confirm)
    monkeypatch.setattr(module, 'commit_inventory_approval_with_proof', commit)
    app = module.create_pending_reviewer_app(database_app=Flask('reviewer-db-fixture'), pending=pending, admit_checker=identity)
    app.config['TESTING'] = True
    return SimpleNamespace(module=module, app=app, identity=identity, confirm=confirm, commit=commit, pending=pending)


def post(ingress, path, data, *, headers=None, base=BASE):
    return ingress.app.test_client().post(
        path, base_url=base, data=data, headers={'Origin': BASE, 'X-CSRF-Token': 'fixture-csrf'} if headers is None else headers,
    )


def test_identity_confirmation_and_explicit_commit_are_separate(ingress):
    response = post(ingress, '/inventory-review/confirm-identity', {'password': PASSWORD, 'totp_code': FACTOR})
    assert response.status_code == 200
    assert response.json == {'proof': PROOF}
    assert response.headers['Cache-Control'] == 'no-store'
    ingress.commit.assert_not_called()
    expected = dict(checker_id=11, session_generation=7, request_event_id=19, expected_request='b' * 64)
    ingress.confirm.assert_called_once_with(INTENT, password=PASSWORD, totp_code=FACTOR, **expected)
    result = post(ingress, '/inventory-review/approve', {'proof': PROOF})
    assert result.status_code == 200
    assert result.json == {'review': 'approved', 'publication_authorized': False}
    ingress.commit.assert_called_once_with(INTENT, proof_handle=PROOF, **expected)
    assert [call.args for call in ingress.identity.call_args_list] == [('fixture-csrf',)] * 2


@pytest.mark.parametrize('variant', ['wrong-origin', 'missing-origin', 'missing-csrf', 'forwarded', 'insecure', 'actor-in-form'])
def test_boundary_denies_before_any_approval_work(ingress, variant):
    data, headers, base = {'proof': PROOF}, {'Origin': BASE, 'X-CSRF-Token': 'fixture-csrf'}, BASE
    if variant == 'wrong-origin':
        headers['Origin'] = 'https://localhost:5443'
    elif variant == 'missing-origin':
        headers.pop('Origin')
    elif variant == 'missing-csrf':
        headers.pop('X-CSRF-Token')
    elif variant == 'forwarded':
        headers['X-Forwarded-Host'] = 'reviewer.localhost:5444'
    elif variant == 'insecure':
        base = BASE.replace('https:', 'http:')
    else:
        data['checker_id'] = '11'
    assert post(ingress, '/inventory-review/approve', data, headers=headers, base=base).status_code == 403
    ingress.identity.assert_not_called()
    ingress.confirm.assert_not_called()
    ingress.commit.assert_not_called()


@pytest.mark.parametrize('variant', ['not-admitted', 'wrong-checker', 'invalid-generation'])
def test_no_commit_without_current_bound_checker_and_csrf(ingress, variant):
    if variant == 'not-admitted':
        ingress.identity.return_value = None
    elif variant == 'wrong-checker':
        ingress.identity.return_value = ingress.module.AdmittedChecker(8, 7)
    else:
        ingress.identity.return_value = ingress.module.AdmittedChecker(11, 0)
    assert post(ingress, '/inventory-review/approve', {'proof': PROOF}).status_code == 403
    ingress.commit.assert_not_called()


def test_expired_changed_or_consumed_proof_does_not_authorize_publication(ingress):
    ingress.commit.side_effect = ingress.module.ActionProofDenied('sensitive internal detail')
    response = post(ingress, '/inventory-review/approve', {'proof': PROOF})
    assert response.status_code == 409
    assert b'sensitive internal detail' not in response.data
    assert response.json is None


def test_unknown_commit_outcome_requires_readback_not_replaying(ingress):
    from sqlalchemy.exc import SQLAlchemyError

    ingress.commit.side_effect = SQLAlchemyError('private details')
    response = post(ingress, '/inventory-review/approve', {'proof': PROOF})
    assert response.status_code == 503
    assert response.json == {'review': 'unknown', 'next': 'read_committed_status'}
    assert b'private details' not in response.data
    ingress.commit.assert_called_once()

def test_proof_only_reviewer_accepts_a_decision_without_receiving_credentials(ingress):
    ingress.app = ingress.module.create_proof_only_pending_reviewer_app(
        database_app=Flask('proof-only-db'), pending=ingress.pending, admit_checker=ingress.identity,
    )
    assert post(ingress, '/inventory-review/session', {'password': PASSWORD, 'totp_code': FACTOR}).status_code == 404
    assert post(ingress, '/inventory-review/confirm-identity',
                {'password': PASSWORD, 'totp_code': FACTOR}).status_code == 404
    assert post(ingress, '/inventory-review/approve',
                {'proof': PROOF, 'totp_code': FACTOR}).status_code == 403
    ingress.identity.assert_not_called()
    ingress.confirm.assert_not_called()
    ingress.commit.assert_not_called()
    allowed = post(ingress, '/inventory-review/approve', {'proof': PROOF})
    assert allowed.status_code == 200
    assert allowed.json == {'review': 'approved', 'publication_authorized': False}
    ingress.commit.assert_called_once_with(
        INTENT, checker_id=11, session_generation=7, request_event_id=19,
        expected_request='b' * 64, proof_handle=PROOF,
    )

def test_authentication_hands_off_only_once_to_local_reviewer(ingress, monkeypatch):
    import os
    import socket
    from concurrent.futures import ThreadPoolExecutor

    from scripts.devcontainer import inventory_editor_decision_ipc as ipc

    sent = []
    def transport(**binding):
        sent.append(binding)

    auth = ingress.module.create_pending_reviewer_app(
        database_app=Flask('authentication'), pending=ingress.pending, admit_checker=ingress.identity,
        handoff_decision=transport,
    )
    proxy = SimpleNamespace(app=auth)
    confirmed = post(proxy, '/inventory-review/confirm-identity', {'password': PASSWORD, 'totp_code': FACTOR})
    assert confirmed.json == {'proof': PROOF}
    assert not sent
    assert post(proxy, '/inventory-review/approve', {'proof': PROOF}).status_code == 200
    assert sent == [dict(checker_id=11, session_generation=7, request_event_id=19,
                         expected_request='b' * 64, proof_handle=PROOF)]
    ingress.commit.assert_not_called()

    monkeypatch.setattr(ipc, 'commit_inventory_approval_with_proof', ingress.commit)
    client, reviewer = socket.socketpair()
    with client, reviewer, ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(ipc.receive_inventory_decision, reviewer, authentication_uid=os.geteuid(),
                             database_app=Flask('reviewer-local'), pending=ingress.pending)
        ipc.send_inventory_decision(client, reviewer_uid=os.geteuid(), **sent[0])
        assert result.result(timeout=3) is True
    ingress.commit.assert_called_once_with(INTENT, **sent[0])


@pytest.mark.parametrize('case', ['wrong-peer', 'wrong-request', 'wrong-checker', 'uncertain'])
def test_local_decision_handoff_denies_mismatch_or_reports_unknown(ingress, monkeypatch, case):
    import os
    import socket
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy.exc import SQLAlchemyError

    from scripts.devcontainer import inventory_editor_decision_ipc as ipc

    monkeypatch.setattr(ipc, 'commit_inventory_approval_with_proof', ingress.commit)
    uid = os.geteuid()
    client, reviewer = socket.socketpair()
    kwargs = dict(checker_id=11, session_generation=7, request_event_id=19,
                  expected_request='b' * 64, proof_handle=PROOF)
    if case == 'wrong-request':
        kwargs['request_event_id'] = 20
    elif case == 'wrong-checker':
        kwargs['checker_id'] = 8
    elif case == 'uncertain':
        ingress.commit.side_effect = SQLAlchemyError('internal database detail')
    with client, reviewer, ThreadPoolExecutor(max_workers=1) as pool:
        if case == 'wrong-peer':
            assert not ipc.receive_inventory_decision(
                reviewer, authentication_uid=uid + 1, database_app=Flask('reviewer-local'), pending=ingress.pending,
            )
            with pytest.raises(ipc.ActionProofDenied):
                ipc.send_inventory_decision(client, reviewer_uid=uid + 1, **kwargs)
        else:
            result = pool.submit(ipc.receive_inventory_decision, reviewer, authentication_uid=uid,
                                 database_app=Flask('reviewer-local'), pending=ingress.pending)
            if case == 'uncertain':
                with pytest.raises(OSError, match='read committed state') as error:
                    ipc.send_inventory_decision(client, reviewer_uid=uid, **kwargs)
                assert 'internal database detail' not in str(error.value)
            else:
                with pytest.raises(ipc.ActionProofDenied):
                    ipc.send_inventory_decision(client, reviewer_uid=uid, **kwargs)
            assert result.result(timeout=3) is False
    if case == 'uncertain':
        ingress.commit.assert_called_once()
    else:
        ingress.commit.assert_not_called()

def test_reviewer_listener_owns_socket_and_cleans_up(tmp_path, monkeypatch):
    import os
    import socket
    import stat

    from scripts.devcontainer import inventory_editor_decision_ipc as ipc

    uid, gid = os.geteuid(), os.getegid()
    channel = tmp_path / 'private'
    channel.mkdir(mode=0o700)
    channel.chmod(0o2710)
    path = channel / 'decision.sock'
    with ipc.reviewer_decision_listener(channel, reviewer_uid=uid, authentication_gid=gid) as listener:
        assert listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        mode = path.lstat()
        assert (mode.st_uid, mode.st_gid, stat.S_IMODE(mode.st_mode)) == (uid, gid, 0o660)
        with pytest.raises(OSError):
            with ipc.reviewer_decision_listener(channel, reviewer_uid=uid, authentication_gid=gid):
                pytest.fail('existing installer socket must be preserved')
        assert path.is_socket()
    assert not path.exists()
    channel.chmod(0o2770)
    with pytest.raises(ValueError, match='directory'):
        with ipc.reviewer_decision_listener(channel, reviewer_uid=uid, authentication_gid=gid):
            pytest.fail('group writable directory must be refused')


@pytest.mark.parametrize('case', ['delivered', 'delivery_unknown', 'commit_unknown', 'wrong_request'])
def test_pending_decision_delivers_only_after_committed_proof(ingress, monkeypatch, case):
    import os
    import socket
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy.exc import SQLAlchemyError

    from scripts.devcontainer import inventory_editor_decision_ipc as ipc

    decision = {'review_event_id': 25, 'publication_authorized': False}
    order = []

    def commit(*args, **kwargs):
        order.append('commit')
        if case == 'commit_unknown':
            raise SQLAlchemyError('fixture')
        return decision

    def deliver(record):
        assert record is decision
        order.append('deliver')
        if case == 'delivery_unknown':
            raise OSError('fixture')

    monkeypatch.setattr(ipc, 'commit_inventory_approval_with_proof', commit)
    uid = os.geteuid()
    client, reviewer = socket.socketpair()
    with client, reviewer, ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(ipc.receive_inventory_decision, reviewer, authentication_uid=uid,
                             database_app=Flask('reviewer-local'), pending=ingress.pending, after_commit=deliver)
        fields = dict(reviewer_uid=uid, checker_id=11, session_generation=7,
                      request_event_id=20 if case == 'wrong_request' else 19,
                      expected_request='b' * 64, proof_handle=PROOF)
        if case in ('commit_unknown', 'wrong_request'):
            with pytest.raises(OSError if case == 'commit_unknown' else ipc.ActionProofDenied):
                ipc.send_inventory_decision(client, **fields)
            assert result.result(timeout=3) is False
        else:
            ipc.send_inventory_decision(client, **fields)
            assert result.result(timeout=3) is True
    assert order == {'delivered': ['commit', 'deliver'], 'delivery_unknown': ['commit', 'deliver'],
                     'commit_unknown': ['commit'], 'wrong_request': []}[case]


@pytest.mark.parametrize('case', ['valid', 'other-request', 'other-snapshot', 'unknown'])
def test_reviewer_observation_is_bound_and_cannot_approve(ingress, monkeypatch, case):
    import os
    import socket
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime, timedelta

    from sqlalchemy.exc import SQLAlchemyError

    from app.access.authentication.action_proof import InventoryDecisionProofBinding
    from app.infrastructure_automation.kubernetes.inventory_review_confirmation import InventoryReviewSnapshot
    from scripts.devcontainer import inventory_editor_decision_ipc as ipc

    expires = datetime.now(UTC) + timedelta(seconds=30)
    observe = Mock(return_value=(InventoryDecisionProofBinding(11, 7, 'd' * 64), expires,
                                 InventoryReviewSnapshot('e' * 64, 1, 2)))
    if case == 'unknown':
        observe.side_effect = SQLAlchemyError('fixture unavailable')
    monkeypatch.setattr(ipc, 'observe_inventory_approval_snapshot', observe)
    monkeypatch.setattr(ipc, 'commit_inventory_approval_with_proof', ingress.commit)
    after_commit = Mock()
    client, reviewer = socket.socketpair()
    with client, reviewer, ThreadPoolExecutor(max_workers=1) as pool:
        client.settimeout(3)
        result = pool.submit(
            ipc.receive_inventory_decision, reviewer, authentication_uid=os.geteuid(),
            database_app=Flask('reviewer-local'), pending=ingress.pending, after_commit=after_commit,
        )
        ipc.send_frame(client, dict(operation='observe-binding', checker_id=11, session_generation=7,
                                   request_event_id=18 if case == 'other-request' else 19,
                                   expected_request='a' * 64 if case == 'other-snapshot' else 'b' * 64))
        expected = {'status': 'binding', 'digest': 'd' * 64, 'expires': int(expires.timestamp()),
                    'fingerprint': 'e' * 64, 'control_planes': 1, 'workers': 2}
        if case != 'valid':
            expected = {'status': 'unknown' if case == 'unknown' else 'refused'}
        assert ipc.read_frame(client) == expected
        assert result.result(timeout=3) is False
    if case in ('valid', 'unknown'):
        observe.assert_called_once_with(INTENT, checker_id=11, session_generation=7, request_event_id=19,
                                        expected_request='b' * 64)
    else:
        observe.assert_not_called()
    ingress.commit.assert_not_called()
    after_commit.assert_not_called()


@pytest.mark.parametrize('case', ['grant', 'not_ready'])
def test_canonical_checker_closes_decision_channel_before_deferred_signer(tmp_path, monkeypatch, ingress, case):
    from contextlib import contextmanager
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer import inventory_editor_decision_ipc as ipc

    events = []
    decision = {'review_event_id': 20}

    class Listener:
        def settimeout(self, value):
            pass

        def accept(self):
            return connection(), None

    @contextmanager
    def connection():
        yield object()

    @contextmanager
    def listener(*args, **kwargs):
        events.append('checker-open')
        yield Listener()
        events.append('checker-closed')

    def receive(*args, after_commit, **kwargs):
        events.append('decision-committed')
        after_commit(decision)
        events.append('ack-sent')
        return True

    def sign(observed):
        assert observed == decision
        assert events == ['checker-open', 'decision-committed', 'ack-sent', 'checker-closed']
        events.append('signer-wait')
        if case == 'not_ready':
            raise ValueError('maker readiness expired')

    monkeypatch.setattr(ipc, 'reviewer_decision_listener', listener)
    monkeypatch.setattr(ipc, 'receive_inventory_decision', receive)
    monkeypatch.setattr(ipc, 'observe_pending_review_expiry', lambda *a, **k: datetime.now(UTC) + timedelta(minutes=1))
    assert ipc.serve_pending_decision(
        directory=tmp_path, reviewer_uid=1202, authentication_uid=1000, authentication_gid=1000,
        database_app=Flask('fixture'), pending=ingress.pending, stop_requested=lambda: False,
        after_commit=sign, defer_after_commit=True,
    ) is (case == 'grant')
    assert events[-1] == 'signer-wait'
