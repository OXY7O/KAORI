"""Standalone operator-only first Report S3 publication; never run in a web process."""

from __future__ import annotations

import os
import re
import sys
from getpass import getpass
from uuid import UUID

from app.access.authentication.identity_provider.credential_material import (
    IdentityCredentialScope,
    qualify_identity_service_credential,
)
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    SCHEMA as ARCHIVE_SCHEMA,
)
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    qualify_archive_s3_credential_payload,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    ARCHIVE_PUBLISHER_POLICY,
    REPORT_PUBLISHER_POLICY,
    acquire_archive_publisher_token,
    acquire_ldap_publisher_token,
    acquire_report_publisher_token,
    publisher_policy,
)
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA,
    qualify_report_s3_credential_payload,
)
from app.reports.storage.native_publication import (
    PUBLISH_POLICY,
    ReportPublicationEvidence,
    ReportPublicationRejected,
    ReportPublicationUncertain,
    publish_first_report_material,
)


def require(condition: bool) -> None:
    if not condition:
        raise ValueError('Unqualified independent operator authority')


def verify_policy(transport: KV2HTTPTransport, root: str, cluster_id: str) -> None:
    _require_current_cluster(transport, cluster_id=cluster_id)
    authority = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
    require(
        authority is not None
        and authority.get('policies') == ['root']
        and authority.get('identity_policies') in (None, [])
    )
    policy = bootstrap._data(transport, root, '/v1/sys/policies/acl/' + PUBLISH_POLICY)
    require(policy is not None and bootstrap._policy_matches(policy, bootstrap.POLICIES[PUBLISH_POLICY]))


def publish_as_operator(
    transport: KV2HTTPTransport,
    *,
    root: str,
    cluster_id: str,
    payload: object,
) -> ReportPublicationEvidence:
    """Transient root only checks policy, issues/retires token; never writes the pair."""
    try:
        require(
            str(UUID(cluster_id)) == cluster_id
            and not transport.namespace
            and transport.endpoint == bootstrap.ENDPOINT
            and bool(root)
        )
        qualify_report_s3_credential_payload(payload)
        verify_policy(transport, root, cluster_id)
    except Exception:
        raise ReportPublicationRejected('Operator preflight rejected; no token or material write attempted.') from None
    accessor = None
    try:
        code, response = transport._request(
            '/v1/auth/token/create',
            method='POST',
            token=root,
            payload={
                'policies': [PUBLISH_POLICY],
                'no_default_policy': True,
                'ttl': '5m',
                'explicit_max_ttl': '5m',
                'renewable': False,
                'type': 'service',
            },
        )
        auth = response.get('auth')
        require(isinstance(auth, dict))
        raw_accessor = auth.get('accessor')
        if isinstance(raw_accessor, str) and raw_accessor:
            accessor = raw_accessor
        require(code == 200 and accessor is not None)
        token = auth.get('client_token')
        require(isinstance(token, str) and bool(token))
        verify_policy(transport, root, cluster_id)
        return publish_first_report_material(transport, token=token, cluster_id=cluster_id, payload=payload)
    except ReportPublicationRejected:
        raise
    except ReportPublicationUncertain:
        raise
    except Exception:
        raise ReportPublicationUncertain(
            'Operator issuance or publication incomplete; inspect native state before any retry.'
        ) from None
    finally:
        if accessor is not None:
            try:
                _require_current_cluster(transport, cluster_id=cluster_id)
                bootstrap._write(transport, root, '/v1/auth/token/revoke-accessor', {'accessor': accessor})
                code, _ = transport._request(
                    '/v1/auth/token/lookup-accessor', method='POST', token=root, payload={'accessor': accessor}
                )
                require(code in (400, 404))
            except Exception:
                raise ReportPublicationUncertain(
                    'Writer retirement not confirmed; preserve state and inspect native audit. Do not activate.'
                ) from None


def publish_as_native_workload(
    transport: KV2HTTPTransport,
    *,
    cluster_id: str,
    payload: object,
    scope: str = 'report',
    identity_scope: IdentityCredentialScope | None = None,
) -> ReportPublicationEvidence:
    """Use a fresh scoped native service token and confirm self-revocation."""
    try:
        require(
            str(UUID(cluster_id)) == cluster_id and not transport.namespace and transport.endpoint == bootstrap.ENDPOINT
        )
        if identity_scope is not None:
            require(identity_scope.adapter_key == 'ldap' and scope == f'ldap-{identity_scope.provider_id}')
            qualify_identity_service_credential(payload, scope=identity_scope)
            token = acquire_ldap_publisher_token(
                transport, cluster_id=cluster_id, provider_id=identity_scope.provider_id
            )
            policy = publisher_policy(scope)
        elif scope == 'archive':
            qualify_archive_s3_credential_payload(payload)
            token = acquire_archive_publisher_token(transport, cluster_id=cluster_id)
            policy = ARCHIVE_PUBLISHER_POLICY
        elif scope == 'report':
            qualify_report_s3_credential_payload(payload)
            token = acquire_report_publisher_token(transport, cluster_id=cluster_id)
            policy = REPORT_PUBLISHER_POLICY
        else:
            raise ValueError('Unsupported publication scope')
    except Exception:
        raise ReportPublicationRejected('Native publisher preflight rejected; no material write attempted.') from None
    try:
        return publish_first_report_material(
            transport,
            token=token,
            cluster_id=cluster_id,
            payload=payload,
            policy=policy,
            scope=scope,
            identity_scope=identity_scope,
        )
    finally:
        try:
            _require_current_cluster(transport, cluster_id=cluster_id)
            bootstrap._write(transport, token, '/v1/auth/token/revoke-self', {})
            code, _ = transport._request('/v1/auth/token/lookup-self', token=token)
            require(code == 403)
        except Exception:
            raise ReportPublicationUncertain(
                'Native writer retirement not confirmed; preserve state and inspect audit. Do not activate.'
            ) from None


def main() -> None:
    try:
        require(len(sys.argv) in (2, 3) and all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)))
        legacy = len(sys.argv) == 3 and sys.argv[2] == '--legacy-root'
        archive = len(sys.argv) == 3 and sys.argv[2] == '--archive'
        require(len(sys.argv) == 2 or legacy or archive)
        scope = 'archive' if archive else 'report'
        cluster_id = sys.argv[1]
        require(str(UUID(cluster_id)) == cluster_id)
        environment = os.getenv('APP_ENV')
        if environment == 'production':
            target = os.getenv('KAORI_SERVER_NATIVE_TARGET', '')
            require(re.fullmatch(r'kaori-app-[a-z0-9]+(?:-[a-z0-9]+)*', target) is not None)
            require(input(f'Confirm independently isolated target {target}: ') == target)
        else:
            require(environment == 'development')
        require(bool(os.getenv('INTEGRATION_OPENBAO_CA_BUNDLE', '').strip()))
        require(input(f'Confirm independently observed cluster {cluster_id}: ') == cluster_id)
        transport = KV2HTTPTransport(
            endpoint=bootstrap.ENDPOINT,
            policy=KV2TransportPolicy(
                provider_label='OpenBao',
                allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
                ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
            ),
        )
        if legacy:
            root = getpass('Transient independent operator root token: ')
            verify_policy(transport, root, cluster_id)
        label = scope.title()
        payload = {
            'schema': ARCHIVE_SCHEMA if archive else SCHEMA,
            'access_key_id': getpass(f'{label} S3 access key: '),
            'secret_access_key': getpass(f'{label} S3 secret key: '),
        }
        require(input(f'Type PUBLISH to create the virgin {label} path: ') == 'PUBLISH')
        if legacy:
            result = publish_as_operator(transport, root=root, cluster_id=cluster_id, payload=payload)
        else:
            result = publish_as_native_workload(transport, cluster_id=cluster_id, payload=payload, scope=scope)
    except (ReportPublicationRejected, ReportPublicationUncertain) as error:
        raise SystemExit(str(error)) from None
    except Exception:
        raise SystemExit('ABORT: Report operator input or authority rejected; inspect prerequisites.') from None
    print(
        f'{scope.upper()}_NATIVE_PUBLICATION=PASS; cluster={result.cluster_id}; version={result.version}; writer retired; not activated'
    )


if __name__ == '__main__':
    main()
