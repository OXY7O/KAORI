"""Purpose-only independent Transit provider public metadata; no signing or enrollment action."""

from __future__ import annotations

import re
from hashlib import sha256
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_workload_identity as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from scripts.devcontainer.native_provider_key_plan import provider_mount_key

PURPOSES = {
    'dns_resolution': 'dns',
    'network_path_policy': 'network',
    'privileged_identity': 'privilege',
    'independent_clock_reference': 'clock',
}
IDENTITY = '/run/kaori/native-provider-metadata/identity.pem'


def _deny():
    return ValueError('Independent native source metadata unavailable')


def provider_metadata_contract(project, purpose):
    match = re.fullmatch(r'kaori-dev-fresh-vscode-([a-f0-9]{16})', project) if type(project) is str else None
    if match is None or purpose not in PURPOSES:
        raise _deny()
    suffix = match.group(1)
    short = PURPOSES[purpose]
    authority = f'native-provider-{suffix}-{short}-metadata'
    mount, key = provider_mount_key(project, purpose)
    return authority, 'kaori-' + authority, mount, key


def provider_metadata_policy(project, purpose):
    _, _, mount, key = provider_metadata_contract(project, purpose)
    return (
        'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
        f'path "{mount}/keys/{key}" {{ capabilities = ["read"] }}\n'
    )


def provider_metadata_enrollment(*, project, purpose, cluster_id, public_key):
    """Public contract only. Independent native owner must install it explicitly."""
    authority, policy, _, _ = provider_metadata_contract(project, purpose)
    if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size != 3072:
        raise _deny()
    return native._enrollment(
        authority=authority, cluster_id=cluster_id, key=public_key, role='metadata', policy=policy
    )


def provider_metadata_reference(project, purpose, cluster_id):
    _, _, mount, key = provider_metadata_contract(project, purpose)
    if str(UUID(cluster_id)) != cluster_id:
        raise _deny()
    return sha256(canonical_statement(dict(cluster=cluster_id, mount=mount, key=key, version=1))).hexdigest()


def acquire_provider_metadata_token(*, project, purpose, cluster_id, expected_public_sha256):
    """Authenticate through an already enrolled, separate, read-only workload."""
    authority, policy, _, _ = provider_metadata_contract(project, purpose)
    key = native._protected_runtime_key(IDENTITY)
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if type(expected_public_sha256) is not str or sha256(public).hexdigest() != expected_public_sha256:
        raise _deny()
    transport = KV2HTTPTransport(
        endpoint='https://secret-store:8200',
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    token = native._runtime_login(
        transport, cluster_id=cluster_id, key=key, authority=authority, role='metadata', policy=policy
    )
    status, response = transport._request('/v1/auth/token/lookup-self', token=token)
    data = response.get('data')
    if (
        status != 200
        or type(data) is not dict
        or data.get('policies') != [policy]
        or data.get('identity_policies') not in (None, [])
        or data.get('renewable') is not False
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= 300
    ):
        raise _deny()
    return transport, token


def read_provider_metadata(
    *,
    project,
    purpose,
    cluster_id,
    expected_public_sha256,
    public_key,
    authority_ref,
    acquire=acquire_provider_metadata_token,
):
    """Exact native cluster/key/version metadata, never a sign or key lifecycle request."""
    _, _, mount, key = provider_metadata_contract(project, purpose)
    if (
        type(public_key) is not str
        or re.fullmatch(r'[a-f0-9]{64}', public_key) is None
        or authority_ref != provider_metadata_reference(project, purpose, cluster_id)
    ):
        raise _deny()
    # Even a cached bounded token must not mask drift of the one protected workload.
    local_key = native._protected_runtime_key(IDENTITY)
    local_public = local_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    if sha256(local_public).hexdigest() != expected_public_sha256:
        raise _deny()
    transport, token = acquire(
        project=project, purpose=purpose, cluster_id=cluster_id, expected_public_sha256=expected_public_sha256
    )
    _require_current_cluster(transport, cluster_id=cluster_id)
    raw = bytes.fromhex(public_key)
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', cluster_id, '', mount, key, 1, sha256(raw).hexdigest()
    )
    status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
    if status != 200 or qualify_transit_public_key(response.get('data'), binding) != raw:
        raise _deny()
    for other in PURPOSES:
        if other == purpose:
            continue
        _, _, m, k = provider_metadata_contract(project, other)
        if transport._request(f'/v1/{m}/keys/{k}', token=token)[0] != 403:
            raise _deny()
    _, _, m, k = native.worker_custody_contract(project, 'technical-clock')
    if transport._request(f'/v1/{m}/keys/{k}', token=token)[0] != 403:
        raise _deny()
    _require_current_cluster(transport, cluster_id=cluster_id)
    return dict(public_key=public_key, authority_ref=authority_ref)
