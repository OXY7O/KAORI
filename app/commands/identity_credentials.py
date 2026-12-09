"""Explicit isolated LDAP native publication and reader qualification."""

from __future__ import annotations

import os
from dataclasses import asdict
from uuid import UUID

import click
from flask.cli import with_appcontext

from app.access.authentication.identity_provider.adapters.ldap.client import LdapDirectoryClient
from app.access.authentication.identity_provider.openbao_credentials import _current_scope, scope_for_provider
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import (
    ENDPOINT,
    verify_registered_internal,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import internal_provider_enabled
from app.models import IdentityProvider


@click.command('ldap-credentials-store')
@click.option('--action', type=click.Choice(['publish', 'verify-candidate']), required=True)
@click.option('--provider-id', type=click.IntRange(1, 2_147_483_647), required=True)
@click.option('--cluster-id', required=True)
@with_appcontext
def ldap_credentials_store(action: str, provider_id: int, cluster_id: str) -> None:
    """Qualify an existing committed provider; no registry write or activation."""
    try:
        mode = os.getenv('KAORI_LDAP_NATIVE_OPERATOR')
        if (
            mode != action
            or os.getenv('APP_ENV') != 'production'
            or not internal_provider_enabled()
            or str(UUID(cluster_id)) != cluster_id
        ):
            raise ValueError('Unqualified LDAP operator context')
        store_id = verify_registered_internal(cluster_id)
        provider = db.session.get(IdentityProvider, provider_id)
        if provider is None or not provider.enabled or provider.adapter_key != 'ldap':
            raise ValueError('Enabled committed LDAP provider required')
        # Historical native candidate was qualified for system trust only.
        if (provider.configuration_json or {}).get('tls_trust_mode', 'system') != 'system':
            raise ValueError('Native candidate requires system TLS trust')
        scope = scope_for_provider(provider)
        if _current_scope(provider_id) != scope:
            raise ValueError('Committed scope differs')
        prefix = f'KAORI_IDP_{provider_id}_'
        if action == 'publish':
            if not all(click.get_text_stream(name).isatty() for name in ('stdin', 'stdout', 'stderr')):
                raise ValueError('Private terminal required')
            secret = click.prompt('LDAP service bind password', hide_input=True, confirmation_prompt=True)
            # Validate the existing committed TLS target and service principal.
            LdapDirectoryClient(provider, allow_plaintext=False).validate_supplied_service_secret(secret)
            if _current_scope(provider_id) != scope:
                raise ValueError('Committed scope changed')
            if not click.confirm(
                f'Publish virgin LDAP credential for committed provider {provider_id}, revision {scope.authentication_revision}?'
            ):
                raise ValueError('Publication not confirmed')
            if _current_scope(provider_id) != scope:
                raise ValueError('Committed scope changed before publication')
            from scripts.report_native_publication import publish_as_native_workload

            transport = KV2HTTPTransport(
                endpoint=ENDPOINT,
                policy=KV2TransportPolicy(
                    provider_label='OpenBao',
                    allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
                    ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
                ),
            )
            result = publish_as_native_workload(
                transport,
                cluster_id=cluster_id,
                payload={**asdict(scope), 'schema': scope.schema, 'secret': secret},
                scope=f'ldap-{provider_id}',
                identity_scope=scope,
            )
            if result.version != 1 or _current_scope(provider_id) != scope:
                raise ValueError('Publication outcome or committed scope changed; inspect, do not replay')
        else:
            # Only the one-shot job selects this exact provider. No global
            # deployment settings, fallback or database mutation.
            if os.getenv('KAORI_LDAP_NATIVE_CANDIDATE') != 'true':
                raise ValueError('Explicit candidate required')
            for key, value in {
                'CREDENTIAL_SOURCE': 'openbao',
                'OPENBAO_PROVIDER_ID': str(store_id),
                'OPENBAO_VERSION': '1',
                'OPENBAO_ROLE_ID': f'kaori-ldap-{provider_id}-reader-jwt',
                'OPENBAO_SECRET_ID_FILE': f'/run/kaori/identity-openbao/{provider_id}/secret-id',
            }.items():
                os.environ[prefix + key] = value
            os.environ['KAORI_LDAP_NATIVE_PROVIDER_ID'] = str(provider_id)
            os.environ['KAORI_LDAP_NATIVE_CLUSTER_ID'] = cluster_id
            LdapDirectoryClient(provider, allow_plaintext=False).validate()
            if _current_scope(provider_id) != scope:
                raise ValueError('Committed scope changed')
    except Exception:
        raise click.ClickException(
            'LDAP operator admission failed; inspect committed scope, TLS and native state. Never replay uncertain publication.'
        ) from None
    click.echo(
        f'LDAP_NATIVE_{action.upper().replace("-", "_")}=PASS; provider={provider_id}; revision={scope.authentication_revision}; store={store_id}; version=1; not activated'
    )
