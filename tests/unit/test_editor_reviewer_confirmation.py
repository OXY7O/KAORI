import re
from dataclasses import replace

import pytest

from scripts.devcontainer.inventory_editor_reviewer_confirmation import create_reviewer_confirmation_app
from tests.unit.test_editor_inventory_publish_authority import INTENT

ORIGIN = 'https://reviewer.localhost:5444'


@pytest.mark.parametrize(
    'case', ['valid', 'cross_origin', 'wrong_password', 'changed_snapshot', 'replayed', 'unsafe_host']
)
def test_browser_confirmation_is_isolated_and_bound_to_displayed_snapshot(case):
    state = {'intent': INTENT}
    observed = []
    app = create_reviewer_confirmation_app(
        resolve=lambda: state['intent'],
        authenticate=lambda candidate: candidate == b'fixture-passphrase-reader',
        deliver=lambda intent, authenticated_at: observed.append(intent.fingerprint),
    )
    with app.test_client() as client:
        if case == 'unsafe_host':
            assert client.get('/confirm', base_url='https://localhost:5443').status_code == 403
            return
        preview = client.get('/confirm', base_url=ORIGIN)
        assert preview.status_code == 200
        assert preview.headers['Cache-Control'] == 'no-store'
        assert INTENT.fingerprint in preview.get_data(as_text=True)
        assert not preview.headers.get('Set-Cookie')
        token = re.search(r'name="challenge" value="([^"]+)"', preview.get_data(as_text=True))[1]
        if case == 'changed_snapshot':
            state['intent'] = replace(INTENT, fingerprint='b' * 64)
        data = {
            'challenge': token,
            'reviewer_passphrase': (
                'a-valid-length-but-wrong-password' if case == 'wrong_password' else 'fixture-passphrase-reader'
            ),
        }
        headers = {'Origin': 'https://localhost:5443' if case == 'cross_origin' else ORIGIN}
        first = client.post('/confirm', base_url=ORIGIN, data=data, headers=headers)
        if case in ('cross_origin', 'wrong_password', 'changed_snapshot'):
            assert first.status_code == {'cross_origin': 403, 'wrong_password': 403, 'changed_snapshot': 409}[case]
            assert not observed
        else:
            assert first.status_code == 200
            assert observed == [INTENT.fingerprint]
            if case == 'replayed':
                second = client.post('/confirm', base_url=ORIGIN, data=data, headers=headers)
                assert second.status_code == 409
                assert observed == [INTENT.fingerprint]


def test_bound_form_authenticates_and_delivers_only_the_exact_signed_snapshot(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import (
        verify_editor_publication_grant,
    )
    from scripts.devcontainer import inventory_editor_reviewer_confirmation as service
    from scripts.devcontainer.inventory_editor_reviewer_credential import enroll_reviewer_credential
    from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding, prepare_reviewer_identity

    binding = ReviewerBinding('kaori-dev-fresh-vscode-' + 'a' * 16, INTENT.cluster, INTENT.connection, 11)
    home = tmp_path / 'home'
    home.mkdir(mode=0o700)
    pin = prepare_reviewer_identity(home, binding)
    custody = home / '.kaori-inventory-reviewers' / binding.project
    secret = b'fixture-independent-reviewer'
    enroll_reviewer_credential(custody, secret, secret)
    current = replace(INTENT, expires=datetime.now(UTC) + timedelta(minutes=4))
    monkeypatch.setattr(service, 'load_current_editor_review', lambda _: (current, 11))
    delivered = []
    app = service.create_bound_reviewer_confirmation_app(
        custody=custody,
        binding=binding,
        dispatch=current.dispatch,
        deliver_grant=lambda intent, raw: delivered.append((intent, raw)),
    )
    with app.test_client() as client:
        preview = client.get('/confirm', base_url=ORIGIN)
        token = re.search(r'name="challenge" value="([^"]+)"', preview.get_data(as_text=True))[1]
        response = client.post(
            '/confirm',
            base_url=ORIGIN,
            headers={'Origin': ORIGIN},
            data={
                'challenge': token,
                'reviewer_passphrase': secret.decode(),
            },
        )
        assert response.status_code == 200
        assert secret not in response.data and b'signature' not in response.data
    ((intent, raw),) = delivered
    assert intent == current
    assert verify_editor_publication_grant(intent, raw=raw, pin=pin, now=datetime.now(UTC)) is not None
    monkeypatch.setattr(service, 'load_current_editor_review', lambda _: (current, 12))
    with app.test_client() as client:
        assert client.get('/confirm', base_url=ORIGIN).status_code == 409


def test_reviewer_refuses_nonloopback_peers_and_proxy_headers():
    app = create_reviewer_confirmation_app(
        resolve=lambda: INTENT, authenticate=lambda _: False, deliver=lambda *_: None
    )
    with app.test_client() as client:
        assert (
            client.get('/confirm', base_url=ORIGIN, environ_overrides={'REMOTE_ADDR': '192.0.2.12'}).status_code == 403
        )
        assert client.get('/confirm', base_url=ORIGIN, headers={'X-Forwarded-For': '127.0.0.1'}).status_code == 403
        assert client.get('/confirm', base_url=ORIGIN, headers={'Forwarded': 'for=127.0.0.1'}).status_code == 403


def test_reviewer_refuses_challenge_expiring_during_authentication(monkeypatch):
    from scripts.devcontainer import inventory_editor_reviewer_confirmation as service

    stamp = [0.0]
    delivered = []
    monkeypatch.setattr(service, 'monotonic', lambda: stamp[0])

    def authenticate(_):
        stamp[0] = 121.0
        return True

    app = create_reviewer_confirmation_app(
        resolve=lambda: INTENT,
        authenticate=authenticate,
        deliver=lambda *_: delivered.append(True),
    )
    with app.test_client() as client:
        page = client.get('/confirm', base_url=ORIGIN).get_data(as_text=True)
        token = re.search(r'name="challenge" value="([^"]+)"', page)[1]
        assert (
            client.post(
                '/confirm',
                base_url=ORIGIN,
                headers={'Origin': ORIGIN},
                data={
                    'challenge': token,
                    'reviewer_passphrase': 'fixture-passphrase-reader',
                },
            ).status_code
            == 409
        )
    assert not delivered
