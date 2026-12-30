"""Separate role authentication without legacy/root fallback; synthetic only."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan, verify_managed_install_permit
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.fixture(scope='module')
def keys():
    return [rsa.generate_private_key(public_exponent=65537, key_size=3072) for _ in range(2)]


def pin(key):
    return sha256(
        key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()


@pytest.mark.parametrize(
    'failure',
    ['none', 'wrong-key', 'wrong-purpose', 'expired', 'wrong-policy', 'bad-lease', 'drift', 'bad-role-readback'],
)
def test_only_exact_role_may_obtain_a_parent(failure, keys, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_identity_job as job

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    root = Ed25519PrivateKey.generate()
    root_pin = root.public_key().public_bytes_raw().hex().encode()
    pins = [pin(k) for k in keys]
    install = dict(
        schema='kaori.local.managed_ssh_evidence_install.v1',
        state='active',
        purpose='publish-typed-public-ssh-evidence',
        project=PROJECT,
        connection_id=2,
        plan_fingerprint=plan.fingerprint,
        source_sha='a' * 40,
        job_image='sha256:' + 'b' * 64,
        sign_identity_sha256=pins[0],
        inspect_identity_sha256=pins[1],
        key_sha256=value.native.deployment.transit.key_sha256,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
    )

    def sign(payload):
        return canonical_statement(dict(payload=payload, signature=root.sign(canonical_statement(payload)).hex()))

    raw_install = sign(install)
    verified = verify_managed_install_permit(
        raw_install,
        root_pin,
        selection=value,
        plan=plan,
        source=install['source_sha'],
        image=install['job_image'],
        sign_identity_sha256=pins[0],
        inspect_identity_sha256=pins[1],
        now=now,
    )
    assert verified
    raw_attempt = sign(
        dict(
            schema='kaori.local.managed_ssh_evidence_attempt.v1',
            state='active',
            purpose='prepare-typed-public-ssh-evidence',
            project=PROJECT,
            connection_id=2,
            plan_fingerprint=plan.fingerprint,
            install_ref=verified.evidence_ref,
            source_sha=install['source_sha'],
            job_image=install['job_image'],
            cohort_ref=value.cohort_ref,
            issuer_evidence_ref=value.issuer_evidence_ref,
            issuer_revision=value.native.selector.issuer_revision,
            attempt_nonce='e' * 64,
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=60)).isoformat(),
        )
    )
    calls = []
    role = plan.roles[0]

    class Transport:
        endpoint = job.native.ENDPOINT
        namespace = ''

        def _request(self, path, *, method='GET', payload=None, token=None):
            if path.endswith('/login'):
                calls.append('login')
                assert path.endswith('/issuer/login') is False
                assert path.startswith('/v1/auth/kaori-runtime-managed-ssh-sign-')
                assert payload['role'] == 'issuer'
                return 200, {
                    'auth': {
                        'client_token': 'parent',
                        'policies': ['wrong'] if failure == 'wrong-policy' else [role.parent_policy],
                        'lease_duration': 121 if failure == 'bad-lease' else 120,
                        'renewable': True,
                        'identity_policies': [],
                    }
                }
            if path == '/v1/auth/token/lookup-self':
                return (
                    (403, {})
                    if 'retire' in calls
                    else (
                        200,
                        {
                            'data': {
                                'policies': [role.parent_policy],
                                'identity_policies': [],
                                'renewable': True,
                                'type': 'service',
                                'orphan': True,
                                'explicit_max_ttl': 120,
                                'ttl': 120,
                            }
                        },
                    )
                )
            if path == '/v1/auth/token/revoke-self':
                calls.append('retire')
                return 204, {}
            if path == '/v1/sys/policies/acl/' + role.parent_policy:
                return 200, {'data': {'policy': role.parent_acl}}
            if path == '/v1/sys/policies/acl/' + role.child_policy:
                return 200, {'data': {'policy': role.child_acl}}
            if path == '/v1/auth/token/roles/' + role.child_policy:
                return 200, {
                    'data': {'name': role.child_policy, **role.child_role, 'orphan': failure == 'bad-role-readback'}
                }
            raise AssertionError(path)

    monkeypatch.setattr(job.native, '_require_current_cluster', lambda *a, **k: None)
    if failure == 'expired':
        now += timedelta(seconds=60)
    if failure == 'drift':
        value = replace(value, cohort_ref='0' * 64)
    kwargs = dict(
        selection=value,
        raw_attempt=raw_attempt,
        raw_install=raw_install,
        pin=root_pin,
        project=PROJECT,
        connection_id=2,
        source=install['source_sha'],
        image=install['job_image'],
        identity_pins=tuple(pins),
        nonce='e' * 64,
        purpose='other' if failure == 'wrong-purpose' else 'sign',
        key=keys[1 if failure == 'wrong-key' else 0],
        transport=Transport(),
        now=lambda: now,
    )
    if failure == 'none':
        assert job.acquire_parent(**kwargs) == 'parent'
        assert calls == ['login']
    else:
        from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage

        with FailureStage('sign-login') as diagnostic:
            with pytest.raises(Exception, match='Managed SSH'):
                job.acquire_parent(**kwargs)
            assert (
                diagnostic.stage
                == {
                    'wrong-key': 'identity-bind',
                    'wrong-purpose': 'identity-bind',
                    'expired': 'identity-bind',
                    'drift': 'identity-bind',
                    'wrong-policy': 'identity-login',
                    'bad-lease': 'identity-login',
                    'bad-role-readback': 'identity-role',
                }[failure]
            )
        if failure in ('wrong-key', 'wrong-purpose', 'expired', 'drift'):
            assert calls == []
        else:
            assert calls == ['login', 'retire']
