"""Explicit isolated LDAP native publication and reader qualification."""
from __future__ import annotations

import os
from dataclasses import asdict, replace
from uuid import UUID

import click
from flask.cli import with_appcontext
from werkzeug.datastructures import MultiDict

from app.access.authentication.identity_provider.adapters.ldap.client import LdapDirectoryClient
from app.access.authentication.identity_provider.openbao_credentials import _current_scope, scope_for_provider
from app.access.authentication.identity_provider.credential_source import native_ldap_owned
from app.access.identity_providers.forms import IdentityProviderForm, configuration_from_form
from app.access.identity_providers.service import create_identity_provider
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import (
    ENDPOINT,
    verify_registered_internal,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import internal_provider_enabled
from app.models import IdentityProvider


def _require_private_terminal() -> None:
    if not all(click.get_text_stream(name).isatty() for name in ('stdin', 'stdout', 'stderr')):
        raise ValueError('Private terminal required')


def _register_candidate() -> IdentityProvider:
    """Allocate the real database ID only after a private, secured bind proof."""
    _require_private_terminal()
    values = {
        'provider_key': 'ldap_directory',
        'key': click.prompt('Provider key'),
        'display_name': click.prompt('Display name'),
        'server_uri': click.prompt('LDAP server URI'),
        'base_dn': click.prompt('Base DN'),
        'bind_dn': click.prompt('Service bind DN'),
        'tls_mode': click.prompt('TLS mode', type=click.Choice(['ldaps', 'starttls']), default='ldaps'),
        'user_filter': click.prompt('User search filter', default='(sAMAccountName=*{query}*)'),
        'username_attribute': click.prompt('Username attribute', default='sAMAccountName'),
        'email_attribute': click.prompt('Email attribute', default='mail'),
        'display_name_attribute': click.prompt('Display name attribute', default='displayName'),
        'stable_id_attribute': click.prompt('Stable ID attribute', default='objectGUID'),
    }
    form = IdentityProviderForm(formdata=MultiDict(values), meta={'csrf': False})
    form.default_role_id.choices = [(0, 'Not configured')]
    if not form.validate():
        raise ValueError('Invalid LDAP configuration')
    configuration = configuration_from_form(form)
    configuration = replace(
        configuration,
        configuration={**configuration.configuration, 'credential_source': 'openbao'},
    )
    secret = click.prompt('LDAP service bind password', hide_input=True, confirmation_prompt=True)
    if not click.confirm('Test secured service bind and register a disabled native LDAP candidate?'):
        raise ValueError('Registration not confirmed')
    return create_identity_provider(configuration, native_ldap_secret=secret)


@click.command('ldap-credentials-store')
@click.option('--action', type=click.Choice(['register', 'publish', 'verify-candidate']), required=True)
@click.option('--provider-id', type=click.IntRange(1, 2_147_483_647))
@click.option('--cluster-id', required=True)
@with_appcontext
def ldap_credentials_store(action: str, provider_id: int | None, cluster_id: str) -> None:
    """Register or qualify a disabled candidate; never activate it."""
    try:
        mode = os.getenv('KAORI_LDAP_NATIVE_OPERATOR')
        if (mode != action or os.getenv('APP_ENV') != 'production'
                or not internal_provider_enabled() or str(UUID(cluster_id)) != cluster_id
                or os.getenv('KAORI_LDAP_CA_BUNDLE')):
            raise ValueError('Unqualified LDAP operator context')
        store_id = verify_registered_internal(cluster_id)
        if action == 'register':
            if provider_id is not None:
                raise ValueError('Registration must use database allocation')
            provider = _register_candidate()
            click.echo(f'LDAP_NATIVE_REGISTER=PASS; provider={provider.id}; revision={provider.authentication_revision}; disabled; not enrolled or activated')
            return
        if provider_id is None:
            raise ValueError('Exact committed provider required')
        os.environ['KAORI_LDAP_NATIVE_PROVIDER_ID'] = str(provider_id)
        provider = db.session.get(IdentityProvider, provider_id)
        if provider is None or provider.adapter_key != 'ldap' or (not provider.enabled and not native_ldap_owned(provider)):
            raise ValueError('Committed LDAP provider or disabled native candidate required')
        scope = scope_for_provider(provider)
        if _current_scope(provider_id) != scope:
            raise ValueError('Committed scope differs')
        prefix = f'KAORI_IDP_{provider_id}_'
        if action == 'publish':
            _require_private_terminal()
            secret = click.prompt('LDAP service bind password', hide_input=True, confirmation_prompt=True)
            # Validate the existing committed TLS target and service principal.
            LdapDirectoryClient(provider, allow_plaintext=False).validate_supplied_service_secret(secret)
            if _current_scope(provider_id) != scope:
                raise ValueError('Committed scope changed')
            if not click.confirm(f'Publish virgin LDAP credential for committed provider {provider_id}, revision {scope.authentication_revision}?'):
                raise ValueError('Publication not confirmed')
            if _current_scope(provider_id) != scope:
                raise ValueError('Committed scope changed before publication')
            from scripts.report_native_publication import publish_as_native_workload

            transport = KV2HTTPTransport(endpoint=ENDPOINT, provider_label='OpenBao',
                allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
                ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE')
            result = publish_as_native_workload(
                transport, cluster_id=cluster_id,
                payload={**asdict(scope), 'schema': scope.schema, 'secret': secret},
                scope=f'ldap-{provider_id}', identity_scope=scope,
            )
            if result.version != 1 or _current_scope(provider_id) != scope:
                raise ValueError('Publication outcome or committed scope changed; inspect, do not replay')
        else:
            # Only the one-shot job selects this exact provider. No global
            # deployment settings, fallback or database mutation.
            if os.getenv('KAORI_LDAP_NATIVE_CANDIDATE') != 'true':
                raise ValueError('Explicit candidate required')
            for key, value in {
                'CREDENTIAL_SOURCE': 'openbao', 'OPENBAO_PROVIDER_ID': str(store_id),
                'OPENBAO_VERSION': '1', 'OPENBAO_ROLE_ID': f'kaori-ldap-{provider_id}-reader-jwt',
                'OPENBAO_SECRET_ID_FILE': f'/run/kaori/identity-openbao/{provider_id}/secret-id',
            }.items():
                os.environ[prefix + key] = value
            os.environ['KAORI_LDAP_NATIVE_PROVIDER_ID'] = str(provider_id)
            os.environ['KAORI_LDAP_NATIVE_CLUSTER_ID'] = cluster_id
            LdapDirectoryClient(provider, allow_plaintext=False).validate()
            if _current_scope(provider_id) != scope:
                raise ValueError('Committed scope changed')
    except Exception:
        db.session.rollback()
        raise click.ClickException(
            'LDAP operator admission failed; inspect committed scope, TLS and native state. Never replay uncertain publication.'
        ) from None
    click.echo(f'LDAP_NATIVE_{action.upper().replace("-", "_")}=PASS; provider={provider_id}; revision={scope.authentication_revision}; store={store_id}; version=1; not activated')
