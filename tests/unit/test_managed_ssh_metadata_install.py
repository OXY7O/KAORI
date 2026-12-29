"""Exact initial metadata enrollment; synthetic native authority only."""

from datetime import datetime
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload, metadata_plan
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.fixture(scope='module')
def identity():
    return rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()


@pytest.mark.parametrize(
    'state',
    ['absent', 'existing-policy', 'complete', 'partial', 'conflict', 'wrong-record', 'unknown', 'authority-lost'],
)
def test_metadata_native_install_is_create_only(authority, identity, monkeypatch, state):  # noqa: F811
    from scripts.devcontainer import managed_ssh_metadata_install as install

    issuer, receipt, now, root = authority
    plan = metadata_plan(issuer, receipt, now=now)
    pin = sha256(
        identity.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()
    body = metadata_payload(issuer, receipt, pin, now=now)
    raw = canonical_statement({'payload': body, 'signature': root.sign(canonical_statement(body)).hex()})
    enrollment = install.metadata_enrollment(plan, issuer, identity)
    assert enrollment.role_config['token_policies'] == [plan.parent_policy]
    assert enrollment.role_config['token_explicit_max_ttl'] == 180
    data = {'/v1/auth/token/lookup-self': {'policies': ['root']}}
    mounts = {}
    writes = []
    if state in ('existing-policy', 'complete', 'partial', 'conflict'):
        data['/v1/sys/policies/acl/' + plan.child_policy] = {'policy': plan.child_acl}
    if state in ('complete', 'conflict', 'partial'):
        data['/v1/sys/policies/acl/' + plan.parent_policy] = {'policy': plan.parent_acl}
        if state != 'partial':
            data['/v1/auth/token/roles/' + plan.child_role_name] = {'name': plan.child_role_name, **plan.child_role}
            mounts[enrollment.mount + '/'] = {'type': 'jwt'}
            data['/v1/auth/' + enrollment.mount + '/config'] = enrollment.config
            data['/v1/auth/' + enrollment.mount + '/role/' + enrollment.role] = enrollment.role_config
        if state == 'conflict':
            data['/v1/auth/token/roles/' + plan.child_role_name]['orphan'] = True

    class Fixture:
        endpoint = install.native.ENDPOINT
        namespace = ''

        def _request(self, path, *, method='GET', token):
            if method == 'LIST':
                return 200, {'data': {'keys': ['collector']}}
            if path == '/v1/kaori-automation/metadata/ssh-enrollment/' + receipt.record:
                return 200, {
                    'data': {
                        'current_version': 2 if state == 'wrong-record' else 1,
                        'versions': {
                            '1': {
                                'destroyed': False,
                                'deletion_time': '',
                                'created_time': datetime.fromisoformat(receipt.created_at).isoformat(),
                            }
                        },
                    }
                }
            raise AssertionError(path)

    def read(_transport, _token, path):
        if state == 'unknown' and path.startswith('/v1/auth/token/roles/'):
            raise RuntimeError('synthetic unavailable')
        return data.get(path)

    def metadata(_transport, _token, path):
        return {
            '/v1/sys/auth': mounts,
            '/v1/sys/audit': {},
            '/v1/sys/mounts': {'kaori-automation/': {'type': 'kv', 'options': {'version': '2'}}},
        }[path]

    def write(_transport, _token, path, payload):
        writes.append(path)
        if path.startswith('/v1/sys/auth/'):
            mounts[path.removeprefix('/v1/sys/auth/') + '/'] = payload
        elif path.startswith('/v1/auth/token/roles/'):
            data[path] = {'name': path.rsplit('/', 1)[-1], **payload}
        else:
            assert path not in data
            data[path] = payload

    monkeypatch.setattr(install.native, '_data', read)
    monkeypatch.setattr(install.native, '_read_metadata', metadata)
    monkeypatch.setattr(install.native, '_write', write)
    monkeypatch.setattr(install.native, '_verify_internal_audit', lambda _: None)
    monkeypatch.setattr(install.native, '_require_current_cluster', lambda *a, **k: None)
    calls = 0

    def current(ref):
        nonlocal calls
        calls += 1
        return len(ref) == 64 and (state != 'authority-lost' or calls < 2)

    kwargs = dict(
        issuer=issuer,
        receipt=receipt,
        identity=identity,
        raw=raw,
        pin=root.public_key().public_bytes_raw(),
        transport=Fixture(),
        bootstrap_root='synthetic',
        authority_current=current,
        clock=lambda: now,
    )
    if state in ('absent', 'existing-policy', 'complete'):
        assert install.install_metadata_identity(**kwargs) == 'complete'
        assert len(writes) == {'absent': 6, 'existing-policy': 5, 'complete': 0}[state]
        writes.clear()
        assert install.install_metadata_identity(**kwargs) == 'complete'
        assert not writes
    else:
        with pytest.raises(Exception, match='Managed SSH metadata'):
            install.install_metadata_identity(**kwargs)
        assert not writes
