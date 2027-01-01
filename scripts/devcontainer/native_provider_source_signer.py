"""Protected, create-only independent source signer workload.

The native administrator provisions separately approved exact JWT roles.
The protected signer consumes only an exact current source identity statement
from the independently selected owner/catalog/source context. No UI token,
generic signing route, key export, rotation or provider registration.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from app.common.credential_version_proof import canonical_statement as canonical
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    decode_transit_signature,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao import (
    bootstrap,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao import (
    runtime_workload_identity as native,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from scripts.devcontainer.combined_native_installation_package import _window
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
from scripts.devcontainer.native_provider_key_bootstrap import require_native_audit
from scripts.devcontainer.native_provider_metadata_cohort import derive_metadata_cohort
from scripts.devcontainer.native_provider_source_signer_public import (
    FLAGS,
    IDENTITY,
    _deny,
    _digest,
    derive_signer_public,
    signer_admin_payload,
    signer_contract,
    signer_policy,
    source_receipt_statement,
)


@dataclass(frozen=True, slots=True, repr=False)
class SignerEntry:
    acl: str
    enrollment: native.WorkloadEnrollment


@dataclass(frozen=True, slots=True, repr=False)
class SignerCohort:
    public: dict
    entries: dict

    @property
    def fingerprint(self):
        return self.public['cohort_fingerprint']


def derive_signer_cohort(packet, *, now):
    try:
        public = derive_signer_public(packet, now=now)
        if derive_metadata_cohort(packet['metadata'], now=now).public != packet['metadata_presentation']:
            raise _deny()
        scope = public['scope']
        entries = {}
        for purpose, row in public['roles'].items():
            key = serialization.load_pem_public_key(packet['signers'][purpose]['public_key'].encode('ascii'))
            if not isinstance(key, rsa.RSAPublicKey) or key.key_size != 3072:
                raise _deny()
            authority, policy, _, _ = signer_contract(scope['project'], purpose)
            enrollment = native._enrollment(
                authority=authority, cluster_id=scope['cluster'], key=key, role='signer', policy=policy
            )
            if (
                enrollment.mount != row['jwt_mount']
                or enrollment.role_config['token_policies'] != [policy]
                or enrollment.role_config['token_type'] != 'batch'
                or enrollment.role_config['token_ttl'] != 300
                or enrollment.role_config['token_max_ttl'] != 300
            ):
                raise _deny()
            entries[purpose] = SignerEntry(signer_policy(scope['project'], purpose), enrollment)
        return SignerCohort(public, entries)
    except Exception:
        raise _deny() from None


def signer_admin_approval(packet, plan, *, now):
    if type(plan) is not SignerCohort or derive_signer_cohort(packet, now=now) != plan:
        raise _deny()
    return signer_admin_payload(packet, plan.public, now=now)


def provision_approved_signer_cohort(
    packet, *, transport, root, read_current_packet, read_owner_pin, read_approval_wire, clock
):
    """Create exact separated signer policies and JWT mounts, once, after owner approval.

    Caller owns the protected native installer lifecycle lock and admin retirement.
    This creates no provider key and never signs any data.
    """
    try:
        frozen = canonical(packet)
        plan = derive_signer_cohort(packet, now=clock())
        scope = plan.public['scope']
        owner = read_owner_pin()
        wire = read_approval_wire()
        expected = signer_admin_approval(packet, plan, now=clock())

        def approval():
            if (
                canonical(packet) != frozen
                or canonical(read_current_packet()) != frozen
                or not _timestamp(plan.public['issued_at']) <= clock() < _timestamp(plan.public['expires_at'])
                or type(owner) is not bytes
                or owner.hex() != plan.public['owner_public_key']
                or read_owner_pin() != owner
                or read_approval_wire() != wire
                or _verify_envelope(wire, owner) != expected
                or canonical(read_current_packet()) != frozen
                or read_owner_pin() != owner
                or read_approval_wire() != wire
                or canonical(packet) != frozen
                or not _timestamp(plan.public['issued_at']) <= clock() < _timestamp(plan.public['expires_at'])
            ):
                raise _deny()

        def target():
            if (
                transport.endpoint != bootstrap.ENDPOINT
                or transport.namespace
                or os.getenv('APP_ENV') != 'development'
                or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != scope['project']
                or os.getenv('KAORI_SERVER_NATIVE_TARGET')
            ):
                raise _deny()

        def current():
            approval()
            target()
            _require_current_cluster(transport, cluster_id=scope['cluster'])
            require_native_audit(transport, root)
            info = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
            if info is None or info.get('policies') != ['root']:
                raise _deny()
            for purpose, row in plan.public['roles'].items():
                _, _, mount, key = signer_contract(scope['project'], purpose)
                pin = bytes.fromhex(row['public_key'])
                binding = TransitIssuerBinding(
                    'openbao', bootstrap.ENDPOINT, scope['cluster'], '', mount, key, 1, sha256(pin).hexdigest()
                )
                if (
                    qualify_transit_public_key(bootstrap._data(transport, root, f'/v1/{mount}/keys/{key}'), binding)
                    != pin
                ):
                    raise _deny()
            approval()
            target()

        approval()
        current()
        # Preflight every role before the first irreversible native write.
        auth = bootstrap._read_metadata(transport, root, '/v1/sys/auth')
        for purpose, row in plan.public['roles'].items():
            entry = plan.entries[purpose]
            if (
                entry.enrollment.mount + '/' in auth
                or bootstrap._data(transport, root, '/v1/sys/policies/acl/' + row['policy']) is not None
            ):
                raise _deny()
        current()
        for purpose, row in plan.public['roles'].items():
            entry = plan.entries[purpose]
            mount = entry.enrollment.mount
            policy_path = '/v1/sys/policies/acl/' + row['policy']
            if (
                mount + '/' in bootstrap._read_metadata(transport, root, '/v1/sys/auth')
                or bootstrap._data(transport, root, policy_path) is not None
            ):
                raise _deny()
            current()
            bootstrap._write(transport, root, policy_path, {'policy': entry.acl})
            current()
            if not bootstrap._policy_matches(bootstrap._data(transport, root, policy_path) or {}, entry.acl):
                raise _deny()
            if mount + '/' in bootstrap._read_metadata(transport, root, '/v1/sys/auth'):
                raise _deny()
            current()
            bootstrap._write(transport, root, '/v1/sys/auth/' + mount, {'type': 'jwt'})
            for path, desired in (
                ('/v1/auth/' + mount + '/config', entry.enrollment.config),
                ('/v1/auth/' + mount + '/role/signer', entry.enrollment.role_config),
            ):
                current()
                if bootstrap._data(transport, root, path) is not None and not path.endswith('/config'):
                    raise _deny()
                current()
                bootstrap._write(transport, root, path, desired)
                observed = bootstrap._data(transport, root, path)
                if observed is None or not (
                    bootstrap._jwt_config_readback_matches(observed, desired)
                    if path.endswith('/config')
                    else all(observed.get(k) == v for k, v in desired.items())
                ):
                    raise _deny()
        current()
        # All native roles must still be exact after all writes.
        for purpose, row in plan.public['roles'].items():
            entry = plan.entries[purpose]
            mount = entry.enrollment.mount
            policy = bootstrap._data(transport, root, '/v1/sys/policies/acl/' + row['policy'])
            config = bootstrap._data(transport, root, '/v1/auth/' + mount + '/config')
            role = bootstrap._data(transport, root, '/v1/auth/' + mount + '/role/signer')
            if (
                policy is None
                or not bootstrap._policy_matches(policy, entry.acl)
                or config is None
                or not bootstrap._jwt_config_readback_matches(config, entry.enrollment.config)
                or role is None
                or not all(role.get(k) == v for k, v in entry.enrollment.role_config.items())
            ):
                raise _deny()
        current()
        return dict(cohort_fingerprint=plan.fingerprint, roles=plan.public['roles'], **FLAGS)
    except Exception:
        raise _deny() from None


def acquire_signer(*, project, purpose, cluster_id, expected_public_sha256):
    authority, policy, _, _ = signer_contract(project, purpose)
    key = native._protected_runtime_key(IDENTITY)
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if not _digest(expected_public_sha256) or sha256(public).hexdigest() != expected_public_sha256:
        raise _deny()
    transport = KV2HTTPTransport(
        endpoint=bootstrap.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    if transport.namespace:
        raise _deny()
    token = native._runtime_login(
        transport, cluster_id=cluster_id, key=key, authority=authority, role='signer', policy=policy
    )
    status, result = transport._request('/v1/auth/token/lookup-self', token=token)
    row = result.get('data')
    if (
        status != 200
        or type(row) is not dict
        or row.get('policies') != [policy]
        or row.get('identity_policies') not in (None, [])
        or row.get('renewable') is not False
        or row.get('type') != 'batch'
        or type(row.get('ttl')) is not int
        or not 0 < row['ttl'] <= 300
    ):
        raise _deny()
    return transport, token


def sign_source_receipt(*, context, statement, read_current, clock):
    """Exact source-identity sign port; no token returned, no arbitrary signing input.

    The protected caller independently supplies its selected context. Read ports
    must requalify the source, owner/catalog and signer installation, never
    derive authority from the caller's statement.
    """
    try:
        expected = canonical(source_receipt_statement(context))

        def current():
            if (
                type(statement) is not bytes
                or statement != expected
                or read_current() != context
                or canonical(source_receipt_statement(context)) != expected
                or not _window(context.issued_at, context.expires_at, clock())
                or context.expires_at > context.issued_at + timedelta(minutes=10)
            ):
                raise _deny()

        current()
        project, cluster, purpose = context.scope['project'], context.scope['cluster'], context.purpose
        _, _, mount, key = signer_contract(project, purpose)
        transport, token = acquire_signer(
            project=project, purpose=purpose, cluster_id=cluster, expected_public_sha256=context.workload_public_sha256
        )
        if transport.namespace or transport.endpoint != bootstrap.ENDPOINT:
            raise _deny()
        _require_current_cluster(transport, cluster_id=cluster)
        current()
        code, response = transport._request(
            f'/v1/{mount}/sign/{key}',
            token=token,
            method='POST',
            payload={'input': base64.b64encode(statement).decode('ascii'), 'key_version': 1},
        )
        data = response.get('data')
        signature = (
            decode_transit_signature(data.get('signature'), key_version=1)
            if code == 200 and type(data) is dict
            else None
        )
        if signature is None:
            raise _deny()
        ed25519.Ed25519PublicKey.from_public_bytes(bytes.fromhex(context.public_key)).verify(signature, statement)
        _require_current_cluster(transport, cluster_id=cluster)
        current()
        return signature
    except Exception:
        raise _deny() from None
