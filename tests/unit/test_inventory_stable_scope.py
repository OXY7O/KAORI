"""A stable writer must not require operators to stage per-review authority."""

import json

from app.infrastructure_automation.kubernetes import inventory_publication_handoff as handoff


def payload():
    return {
        'cluster': 'c4aaae88-0a9c-49d8-95a3-a38b48f46762',
        'connection': 4,
        'provider_id': 12,
        'web_uid': 1001,
        'writer_uid': 1002,
    }


def test_one_service_scope_supports_two_review_ids_without_rewriting_authority(monkeypatch):
    config = payload()
    monkeypatch.setattr(handoff, 'read_authority_file', lambda *a, **kw: json.dumps(config).encode())
    monkeypatch.setattr(handoff, 'socket_ready', lambda *_: True)
    first = handoff.for_review(actor=3, connection=4, review_event=5)
    second = handoff.for_review(actor=3, connection=4, review_event=6)
    assert first is not None and second is not None and first.scope == second.scope
    assert first.request()['review_event'] == 5 and second.request()['review_event'] == 6
    assert handoff.for_review(actor=3, connection=5, review_event=6) is None
    assert handoff.for_review(actor=True, connection=4, review_event=6) is None


def test_service_scope_does_not_accept_token_or_snapshot_data(monkeypatch):
    for extras in ({'token': 'synthetic'}, {'fingerprint': 'a' * 64}, {'provider_id': True}, {'web_uid': 1002}):
        data = payload() | extras
        monkeypatch.setattr(handoff, 'read_authority_file', lambda *a, d=data, **kw: json.dumps(d).encode())
        assert handoff.publisher_scope() is None


def test_two_requests_use_same_real_socket_protocol_without_a_new_scope_file(monkeypatch):
    import socket
    from types import SimpleNamespace

    from app.security.local_publication_ipc import read_frame, send_frame

    scope = handoff.PublisherScope(**payload())
    monkeypatch.setattr(handoff, 'publisher_scope', lambda: scope)
    monkeypatch.setattr(handoff.os, 'geteuid', lambda: scope.writer_uid)
    monkeypatch.setattr(handoff, 'peer_uid', lambda *_: scope.web_uid)
    for review_id, fingerprint in [(5, 'a' * 64), (6, 'b' * 64)]:
        expected = handoff.PublicationDispatch(scope, 3, review_id)
        writer, client = socket.socketpair()
        with writer, client:
            send_frame(client, expected.request())

            def publish(dispatch):
                assert dispatch == expected
                return SimpleNamespace(fingerprint=fingerprint, version=1, execution_authorized=False)

            handoff.serve_one(writer, scope, publish=publish)
            assert read_frame(client) == expected.receipt(fingerprint)
