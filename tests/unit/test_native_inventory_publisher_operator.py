"""Native publisher enrollment follows installer create-or-compare semantics."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publication_review import inventory_publisher_policy_name

REF = InventoryStoreReference(1, 'openbao', 'c4aaae88-0a9c-49d8-95a3-a38b48f46763', 'kaori-automation', 3, 'a' * 64)
POLICY = inventory_publisher_policy_name(REF) + '-enroll'


@pytest.fixture(scope='module')
def public_key():
    return (
        rsa.generate_private_key(public_exponent=65537, key_size=3072)
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode('ascii')
    )


def _fixture(monkeypatch, public_key, *, existing=False, drift=False, policies=None, credential_overrides=None):
    from app.bootstrap import inventory_publisher_operator as operator

    bootstrap = operator.native
    transport = SimpleNamespace()
    calls = []

    def md(_transport, _token, path):
        if path == '/v1/sys/mounts':
            return {'kaori-automation/': {'type': 'kv', 'options': {'version': '2'}}}
        if path == '/v1/sys/audit':
            return {'audit': {}}
        assert path == '/v1/sys/auth'
        return {'kaori-inv-3-' + 'a' * 32 + '-jwt/': {'type': 'jwt'}} if existing else {}

    monkeypatch.setattr(bootstrap, '_transport', lambda cluster: transport)
    policy_name, acl = operator.native_inventory_enrollment_operator_acl(REF, public_key)
    assert policy_name == POLICY
    assert '*' not in acl and '/data/' not in acl and 'delete' not in acl

    def data(_transport, _token, path):
        if path == '/v1/sys/policies/acl/' + POLICY:
            return {'policy': 'unexpected'} if (credential_overrides or {}).get('bad_acl') else {'policy': acl}
        assert path == '/v1/auth/token/lookup-self'
        return {
            'policies': [POLICY] if policies is None else policies,
            'identity_policies': [],
            'ttl': 100,
            'renewable': False,
        } | (credential_overrides or {})

    monkeypatch.setattr(bootstrap, '_data', data)
    monkeypatch.setattr(bootstrap, '_read_metadata', md)
    monkeypatch.setattr(bootstrap, '_verify_internal_audit', lambda _: calls.append('audit'))
    monkeypatch.setattr(bootstrap, '_require_current_cluster', lambda *_a, **_k: calls.append('cluster'))

    def verify(_transport, _token, expected, _enrollment):
        if drift:
            raise bootstrap._deny()
        calls.append('preexisting' if not expected else 'readback')

    def plan(_transport, _token, _mounts, expected, enrollments, pending):
        if (credential_overrides or {}).get('partial'):
            pending.append(('/v1/sys/policies/acl/' + next(iter(expected)), {'policy': next(iter(expected.values()))}))
            return
        assert list(expected) == [POLICY.removesuffix('-enroll')]
        (e,) = enrollments
        if not existing:
            pending.extend(
                [
                    ('/v1/sys/policies/acl/' + next(iter(expected)), {'policy': next(iter(expected.values()))}),
                    ('/v1/sys/auth/' + e.mount, {'type': 'jwt'}),
                    ('/v1/auth/' + e.mount + '/config', e.config),
                    ('/v1/auth/' + e.mount + '/role/' + e.role, e.role_config),
                ]
            )

    monkeypatch.setattr(bootstrap, '_verify_runtime_reader_enrollment', verify)
    monkeypatch.setattr(bootstrap, '_plan_runtime_reader_enrollment', plan)
    monkeypatch.setattr(bootstrap, '_write', lambda _, __, path, ___: calls.append(path))
    return operator, calls


@pytest.mark.parametrize('existing', [False, True])
def test_native_enrollment_is_exact_and_read_back(monkeypatch, public_key, existing):
    operator, calls = _fixture(monkeypatch, public_key, existing=existing)
    result = operator.enroll_native_inventory_publisher(REF, public_key, token='owned-scoped-token')
    writes = [path for path in calls if path.startswith('/v1/')]
    assert len(writes) == (0 if existing else 4)
    assert all('/data/' not in path for path in writes)
    assert calls[0] == 'audit'
    assert calls[-2:] == ['readback', 'cluster']
    assert result.objects_created == len(writes)
    assert result.publication_authorized is False and result.execution_authorized is False


@pytest.mark.parametrize(
    'policies,drift,overrides',
    [
        (['root'], False, {}),
        (['other'], False, {}),
        ([POLICY, 'default'], False, {}),
        (None, True, {}),
        (None, False, {'ttl': 301}),
        (None, False, {'renewable': True}),
        (None, False, {'identity_policies': ['other']}),
        (None, False, {'bad_acl': True}),
        (None, False, {'partial': True}),
    ],
)
def test_broad_expired_or_drifted_authority_never_writes(monkeypatch, public_key, policies, drift, overrides):
    operator, calls = _fixture(
        monkeypatch, public_key, existing=True, drift=drift, policies=policies, credential_overrides=overrides
    )
    with pytest.raises(operator.SecretProviderError):
        operator.enroll_native_inventory_publisher(REF, public_key, token='owned-scoped-token')
    assert not [path for path in calls if path.startswith('/v1/')]
