"""Create-only metadata workload enrollment for an existing independent source.

The protected native installer supplies its current administrative custody
and an independently approved exact public plan. This is not a generic
bootstrap, a new provider key, a signing route or an application grant.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from hashlib import sha256

from cryptography.hazmat.primitives import serialization

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
from app.integrations.secrets_management.secrets_pki.providers.openbao import (
    native_provider_metadata_identity as metadata,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    WorkloadEnrollment,
)


def _deny():
    return ValueError('Exact native provider metadata enrollment refused; preserve target')


@dataclass(frozen=True, slots=True, repr=False)
class ProviderMetadataPlan:
    project: str
    cluster_id: str
    purpose: str
    provider_public_key: str
    authority_ref: str
    source_fingerprint: str
    workload_public_sha256: str
    workload_pem: str
    policy: str
    acl: str
    enrollment: WorkloadEnrollment
    fingerprint: str


def plan_provider_metadata(*, project, cluster_id, purpose, provider_public_key, source_fingerprint, workload):
    if any(
        type(k) is not str or re.fullmatch(r'[a-f0-9]{64}', k) is None
        for k in (provider_public_key, source_fingerprint)
    ):
        raise _deny()
    _, policy, _, _ = metadata.provider_metadata_contract(project, purpose)
    enrollment = metadata.provider_metadata_enrollment(
        project=project, purpose=purpose, cluster_id=cluster_id, public_key=workload
    )
    der = workload.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    pem = workload.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode(
        'ascii'
    )
    values = dict(
        project=project,
        cluster_id=cluster_id,
        purpose=purpose,
        provider_public_key=provider_public_key,
        authority_ref=metadata.provider_metadata_reference(project, purpose, cluster_id),
        source_fingerprint=source_fingerprint,
        workload_public_sha256=sha256(der).hexdigest(),
        workload_pem=pem,
        policy=policy,
        acl=metadata.provider_metadata_policy(project, purpose),
        enrollment=enrollment,
    )
    fingerprint = sha256(
        canonical_statement(
            dict(
                schema='kaori.automation.native_provider_metadata_enrollment.v1',
                **dict(values, enrollment=asdict(enrollment)),
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()
    return ProviderMetadataPlan(**values, fingerprint=fingerprint)


def provision_provider_metadata(*, transport, root, plan, authority_current):
    """Enroll only the exact read-only role. Never create/rotate/sign with a source key."""
    if (
        type(plan) is not ProviderMetadataPlan
        or not callable(authority_current)
        or transport.endpoint != bootstrap.ENDPOINT
    ):
        raise _deny()
    workload = serialization.load_pem_public_key(plan.workload_pem.encode('ascii'))
    expected = plan_provider_metadata(
        project=plan.project,
        cluster_id=plan.cluster_id,
        purpose=plan.purpose,
        provider_public_key=plan.provider_public_key,
        source_fingerprint=plan.source_fingerprint,
        workload=workload,
    )
    if expected != plan:
        raise _deny()
    _, _, mount, key = metadata.provider_metadata_contract(plan.project, plan.purpose)
    native_path = f'/v1/{mount}/keys/{key}'
    native_pin = bytes.fromhex(plan.provider_public_key)
    binding = TransitIssuerBinding(
        'openbao', bootstrap.ENDPOINT, plan.cluster_id, '', mount, key, 1, sha256(native_pin).hexdigest()
    )

    def current():
        if authority_current(plan.fingerprint) is not True:
            raise _deny()
        _require_current_cluster(transport, cluster_id=plan.cluster_id)
        actual = bootstrap._data(transport, root, native_path)
        if qualify_transit_public_key(actual, binding) != native_pin:
            raise _deny()

    def write(path, payload):
        current()
        bootstrap._write(transport, root, path, payload)

    current()
    authority = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
    if authority is None or authority.get('policies') != ['root']:
        raise _deny()
    policy_path = '/v1/sys/policies/acl/' + plan.policy
    auth_path = '/v1/auth/' + plan.enrollment.mount
    auth = bootstrap._read_metadata(transport, root, '/v1/sys/auth')
    if plan.enrollment.mount + '/' in auth or bootstrap._data(transport, root, policy_path) is not None:
        raise _deny()
    if bootstrap._data(transport, root, policy_path) is not None:
        raise _deny()
    write(policy_path, {'policy': plan.acl})
    observed = bootstrap._data(transport, root, policy_path)
    if observed is None or not bootstrap._policy_matches(observed, plan.acl):
        raise _deny()
    if plan.enrollment.mount + '/' in bootstrap._read_metadata(transport, root, '/v1/sys/auth'):
        raise _deny()
    write('/v1/sys/auth/' + plan.enrollment.mount, {'type': 'jwt'})
    for endpoint, desired in (
        (auth_path + '/config', plan.enrollment.config),
        (auth_path + '/role/' + plan.enrollment.role, plan.enrollment.role_config),
    ):
        write(endpoint, desired)
        observed = bootstrap._data(transport, root, endpoint)
        if observed is None or not (
            bootstrap._jwt_config_readback_matches(observed, desired)
            if endpoint.endswith('/config')
            else all(observed.get(k) == v for k, v in desired.items())
        ):
            raise _deny()
    current()
    return dict(
        purpose=plan.purpose,
        workload_public_sha256=plan.workload_public_sha256,
        public_key=plan.provider_public_key,
        authority_ref=plan.authority_ref,
        execution_authorized=False,
        mutation_authorized=False,
    )
