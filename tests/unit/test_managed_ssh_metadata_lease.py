"""Dedicated metadata lease, no shared SSH material authority."""

from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload, metadata_plan
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.fixture(scope='module')
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


@pytest.mark.parametrize(
    'state',
    ['valid', 'wrong-policy', 'unknown-child', 'collection-failure', 'authority-lost', 'expired', 'retirement-failure'],
)
def test_metadata_parent_and_child_bounded_and_retired(authority, key, monkeypatch, state):  # noqa: F811
    from scripts.devcontainer import managed_ssh_metadata_lease as lease

    issuer, receipt, now, root = authority
    plan = metadata_plan(issuer, receipt, now=now)
    public_pin = sha256(
        key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()
    body = metadata_payload(issuer, receipt, public_pin, now=now)
    raw = canonical_statement({'payload': body, 'signature': root.sign(canonical_statement(body)).hex()})
    alive = set()
    calls = []
    collected = []

    class Fixture:
        endpoint = lease.native.ENDPOINT
        namespace = ''

        def _request(self, path, *, method='GET', token=None, payload=None):
            calls.append((path, method))
            if path.endswith('/login'):
                alive.add('fixture-parent')
                return 200, {
                    'auth': {
                        'client_token': 'fixture-parent',
                        'policies': [plan.parent_policy],
                        'lease_duration': 180,
                        'renewable': True,
                    }
                }
            if path == '/v1/auth/token/create/' + plan.child_role_name:
                alive.add('fixture-child')
                if state == 'unknown-child':
                    raise RuntimeError('ambiguous fixture')
                return 200, {
                    'auth': {
                        'client_token': 'fixture-child',
                        'token_policies': [plan.child_policy],
                        'renewable': False,
                        'lease_duration': 119,
                    }
                }
            if path == '/v1/auth/token/lookup-self':
                return (200, {}) if token in alive else (403, {})
            if path == '/v1/auth/token/revoke-self':
                if state == 'retirement-failure':
                    return 500, {}
                alive.clear()
                return 204, {}
            raise AssertionError(path)

    def read(_transport, token, path):
        if path == '/v1/auth/token/lookup-self':
            if token == 'fixture-parent':
                return {
                    'policies': ['wrong'] if state == 'wrong-policy' else [plan.parent_policy],
                    'type': 'service',
                    'orphan': True,
                    'renewable': True,
                    'explicit_max_ttl': 180,
                    'ttl': 180,
                }
            return {
                'policies': [plan.child_policy],
                'type': 'service',
                'orphan': False,
                'renewable': False,
                'explicit_max_ttl': 120,
                'ttl': 119,
            }
        if path == '/v1/sys/policies/acl/' + plan.parent_policy:
            return {'policy': plan.parent_acl}
        if path == '/v1/sys/policies/acl/' + plan.child_policy:
            return {'policy': plan.child_acl}
        if path == '/v1/auth/token/roles/' + plan.child_role_name:
            return {'name': plan.child_role_name, **plan.child_role}
        raise AssertionError(path)

    monkeypatch.setattr(lease.native, '_data', read)
    monkeypatch.setattr(lease.native, '_require_current_cluster', lambda *a, **k: None)
    checks = 0

    def current():
        nonlocal checks
        checks += 1
        return state != 'authority-lost' or checks < 3

    def collect(child, check):
        collected.append(True)
        assert child == 'fixture-child'
        assert check()
        if state == 'collection-failure':
            raise RuntimeError('fixture collection failed')
        return 2

    kwargs = dict(
        issuer=issuer,
        receipt=receipt,
        key=key,
        raw=raw,
        pin=root.public_key().public_bytes_raw(),
        transport=Fixture(),
        authority_current=current,
        deadline=now if state == 'expired' else now + timedelta(seconds=150),
        collect=collect,
        clock=lambda: now,
    )
    if state == 'valid':
        assert lease.with_metadata_child(**kwargs) == 2
        assert collected == [True]
    else:
        with pytest.raises(Exception, match='Managed SSH metadata'):
            lease.with_metadata_child(**kwargs)
    if state != 'retirement-failure':
        assert not alive
    assert not any('/data/' in path or '/sign/' in path for path, _ in calls)
