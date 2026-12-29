"""Managed SSH installer contract; no live credentials or provider."""

from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.fixture(scope='module')
def identities():
    return tuple(rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for _ in range(2))


def _pin(key):
    return sha256(
        key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()


def test_public_enrollments_are_separate_and_bounded(identities):
    from scripts.devcontainer.managed_ssh_evidence_install import managed_enrollments

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    enrolled = managed_enrollments(plan, value, identities)
    assert enrolled[0].mount != enrolled[1].mount
    for e, role, key in zip(enrolled, plan.roles, identities, strict=True):
        assert e.role_config['token_policies'] == [role.parent_policy]
        assert e.role_config['token_type'] == 'service'
        assert e.role_config['token_no_default_policy'] is True
        assert e.role_config['token_explicit_max_ttl'] == 120
        assert e.role_config['token_ttl'] == 120
        assert e.role_config['token_max_ttl'] == 120
        assert e.config['jwt_validation_pubkeys'] == [
            key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        ]
    with pytest.raises(Exception, match='Managed SSH'):
        managed_enrollments(plan, value, (identities[0], identities[0]))


@pytest.mark.parametrize(
    'state',
    [
        'absent',
        'legacy-absent',
        'legacy-complete',
        'legacy-partial',
        'complete',
        'partial',
        'conflict',
        'unknown',
        'invalid-permit',
        'authority-lost',
        'extra-role',
        'wrong-key',
        'stale-version',
    ],
)
def test_create_only_reconciliation(state, identities, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_install as install

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    enrolled = install.managed_enrollments(plan, value, identities)
    owner = Ed25519PrivateKey.generate()
    payload = {
        'schema': 'kaori.local.managed_ssh_evidence_install.v1',
        'state': 'active',
        'purpose': 'publish-typed-public-ssh-evidence',
        'project': PROJECT,
        'connection_id': 2,
        'plan_fingerprint': plan.fingerprint,
        'source_sha': 'a' * 40,
        'job_image': 'sha256:' + 'b' * 64,
        'sign_identity_sha256': _pin(identities[0]),
        'inspect_identity_sha256': _pin(identities[1]),
        'key_sha256': value.native.deployment.transit.key_sha256,
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=30)).isoformat(),
    }
    raw = canonical_statement({'payload': payload, 'signature': owner.sign(canonical_statement(payload)).hex()})
    pin = owner.public_key().public_bytes_raw().hex().encode()
    if state == 'invalid-permit':
        pin = Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex().encode()

    class Fixture:
        endpoint = install.native.ENDPOINT
        namespace = ''

        def _request(self, path, *, method, token):
            assert method == 'LIST'
            assert token == 'synthetic'
            return 200, {'data': {'keys': ['issuer', 'unexpected'] if state == 'extra-role' else ['issuer']}}

    data = {'/v1/auth/token/lookup-self': {'policies': ['root']}}
    binding = value.native.deployment.transit
    metadata, _, _ = install._paths(value.native)
    data[f'/v1/{binding.transit_mount}/keys/{binding.key_name}'] = {'fixture': 'public'}
    data['/v1/' + metadata] = {'fixture': 'metadata'}
    monkeypatch.setattr(
        install,
        'qualify_transit_public_key',
        lambda data, binding: None if state == 'wrong-key' else bytes.fromhex(value.verification_key_hex),
    )

    def qualify_metadata(selector, response):
        assert response == {'data': {'fixture': 'metadata'}}
        if state == 'stale-version':
            raise ValueError('fixture stale metadata')

    monkeypatch.setattr(install, 'qualify_native_ssh_metadata', qualify_metadata)

    mounts = {}
    writes = []
    if state in ('complete', 'legacy-complete', 'partial', 'legacy-partial', 'conflict', 'extra-role'):
        for role, enrollment in zip(plan.roles, enrolled, strict=True):
            data['/v1/auth/token/roles/' + role.child_policy] = {'name': role.child_policy, **role.child_role}
            data['/v1/sys/policies/acl/' + role.parent_policy] = {'policy': role.parent_acl}
            data['/v1/sys/policies/acl/' + role.child_policy] = {'policy': role.child_acl}
            mounts[enrollment.mount + '/'] = {'type': 'jwt'}
            data['/v1/auth/' + enrollment.mount + '/config'] = enrollment.config
            data['/v1/auth/' + enrollment.mount + '/role/' + enrollment.role] = enrollment.role_config
        if state in ('partial', 'legacy-partial'):
            data.pop('/v1/sys/policies/acl/' + plan.roles[1].child_policy)
        if state == 'conflict':
            data['/v1/auth/token/roles/' + plan.roles[1].child_policy]['orphan'] = True

    def read(_transport, _token, path):
        if state == 'unknown' and path.startswith('/v1/auth/token/roles/'):
            raise RuntimeError('simulated unavailable provider')
        return data.get(path)

    def metadata(_transport, _token, path):
        return {
            '/v1/sys/auth': mounts,
            '/v1/sys/audit': {},
            '/v1/sys/mounts': {'kaori-automation/': {'type': 'kv', 'options': {'version': '2'}}},
        }[path]

    def write(_transport, _token, path, body):
        writes.append(path)
        if path.startswith('/v1/sys/auth/'):
            mounts[path.removeprefix('/v1/sys/auth/') + '/'] = body
        elif path.startswith('/v1/auth/token/roles/'):
            data[path] = {'name': path.rsplit('/', 1)[-1], **body}
        else:
            assert path not in data
            data[path] = body

    monkeypatch.setattr(install.native, '_data', read)
    monkeypatch.setattr(install.native, '_read_metadata', metadata)
    monkeypatch.setattr(install.native, '_write', write)
    monkeypatch.setattr(install.native, '_verify_internal_audit', lambda _: None)
    monkeypatch.setattr(install.native, '_require_current_cluster', lambda *a, **k: None)
    calls = 0

    def current(ref):
        nonlocal calls
        calls += 1
        assert len(ref) == 64
        return state != 'authority-lost' or calls < 2

    kwargs = dict(
        project=PROJECT,
        connection_id=2,
        identities=identities,
        raw=raw,
        pin=pin,
        source=payload['source_sha'],
        image=payload['job_image'],
        transport=Fixture(),
        bootstrap_root='synthetic',
        authority_current=current,
        clock=lambda: now,
    )
    if state.startswith('legacy-'):
        kwargs['require_existing'] = True
    if state in ('absent', 'complete', 'legacy-complete'):
        assert install.install_managed_evidence(value, **kwargs) == 'complete'
        assert len(writes) == (12 if state == 'absent' else 0)
        writes.clear()
        assert install.install_managed_evidence(value, **kwargs) == 'complete'
        assert not writes
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            install.install_managed_evidence(value, **kwargs)
        assert not writes
