"""Operator-only local Secret Store status and explicitly authorized bootstrap."""

from __future__ import annotations

import json
import os

import click
from flask import current_app
from flask.cli import with_appcontext

from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import (
    REGISTRATION_JWT_MOUNT,
    _registered,
    apply_bootstrap,
    enroll_runtime_readers,
    enroll_native_registration_proxy,
    retire_initial_root,
    rotate_registration,
    verify_registered_internal,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_registration import REGISTRATION_AUTH_MOUNT
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import internal_provider_enabled
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import (
    OpenBaoQualificationTarget,
    inspect_registration_candidate,
)


@click.command('secret-store-status', short_help='Read internal secret store initialization and seal status.')
@with_appcontext
def secret_store_status() -> None:
    """Use only the deployment-selected internal HTTPS endpoint and approved CA."""
    endpoint = _internal_endpoint()
    try:
        health = OpenBaoClient.probe_health(endpoint=endpoint)
    except ValueError as exc:
        raise click.ClickException(
            'Internal secret store status unavailable; verify approved endpoint and TLS.'
        ) from exc

    status = health['status']
    initialized = health['initialized']
    sealed = health['sealed']
    click.echo(
        f'Secret store provider=openbao, status={status}, '
        f'initialized={str(initialized).lower()}, sealed={str(sealed).lower()}'
    )
    click.echo('Health observation only; credential and bootstrap readiness are not admitted.')


@click.command('verify-secret-store', short_help='Verify the selected internal secret store active health and version.')
@click.option('--registration-proxy-cluster-id', help='Observe a private native registration Proxy candidate.')
@with_appcontext
def verify_secret_store(registration_proxy_cluster_id: str | None = None) -> None:
    """Read-only pre-bootstrap gate; not credential, storage or recovery admission."""
    endpoint = _internal_endpoint()
    if registration_proxy_cluster_id is not None:
        if not internal_provider_enabled():
            raise click.ClickException('Qualified internal deployment is required.')
        from app.integrations.secrets_management.secrets_pki.providers.openbao.native_registration import (
            verify_native_registration_proxy,
        )

        try:
            verify_native_registration_proxy(registration_proxy_cluster_id)
        except ValueError:
            raise click.ClickException('Native registration Proxy observation denied.') from None
        click.echo('NATIVE_REGISTRATION_PROXY_OBSERVATION=PASS; activation and custody admission remain pending.')
        return
    try:
        OpenBaoClient.verify_internal_active_health(endpoint=endpoint)
    except ValueError as exc:
        raise click.ClickException(
            'Internal secret store verification failed; require approved TLS, active unsealed state and version 2.7.3.'
        ) from exc
    click.echo('Secret store health verification PASS: provider=openbao, version=2.7.3, status=active.')
    click.echo(
        'Health only; storage, image identity, policy, audit, credential and recovery admission remain required.'
    )


def _internal_endpoint() -> str:
    if os.getenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER', '').strip() != 'openbao':
        raise click.ClickException('Internal secret store provider is missing or unsupported.')
    endpoint = os.getenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT', '').strip()
    if endpoint != 'https://secret-store:8200':
        raise click.ClickException('Internal secret store verification requires the approved private service origin.')
    if not os.getenv('INTEGRATION_OPENBAO_CA_BUNDLE', '').strip():
        raise click.ClickException('Internal secret store verification requires explicit provider CA trust.')
    return endpoint


@click.command('bootstrap-secret-store', short_help='Inspect the internal Secret Store before governed bootstrap.')
@click.option('--plan', is_flag=True, help='Read-only inspection; no provider or database writes.')
@click.option('--apply', 'apply_changes', is_flag=True, help='Explicit create-or-compare internal bootstrap on a qualified target.')
@click.option('--cluster-id', help='Independently observed native cluster UUID; required for apply.')
@click.option('--installer-stdin', is_flag=True, help='Fresh isolated installer only; transient authority via stdin.')
@click.option('--enroll-native-proxy', is_flag=True, help='Fresh create-only native public certificate enrollment.')
@click.option('--native-proxy', is_flag=True, help='Use the qualified private native registration Proxy.')
@with_appcontext
def bootstrap_secret_store(plan: bool, apply_changes: bool, cluster_id: str | None,
                           installer_stdin: bool = False, enroll_native_proxy: bool = False,
                           native_proxy: bool = False) -> None:
    if (enroll_native_proxy or native_proxy) and (not installer_stdin or not apply_changes or plan):
        raise click.ClickException('Native Proxy requires explicit fresh installer authority.')
    if enroll_native_proxy and native_proxy:
        raise click.ClickException('Enrollment and registration must be separate phases.')
    if installer_stdin and not apply_changes:
        raise click.ClickException('Installer authority requires explicit apply.')
    if plan == apply_changes:
        raise click.ClickException('Only --plan or explicit --apply is permitted; select one.')
    if apply_changes:
        _internal_endpoint()
        if not internal_provider_enabled() or not cluster_id:
            raise click.ClickException('Apply requires a qualified internal target and independently observed cluster UUID.')
        readers = None
        if installer_stdin:
            stream = click.get_text_stream('stdin')
            if stream.isatty() or (
                os.getenv('APP_ENV') == 'development'
                and not os.getenv('KAORI_DEV_SESSION_NAMESPACE', '').startswith('kaori-dev-fresh-')
            ):
                raise click.ClickException('Fresh isolated installer transport required.')
            token = stream.readline(4098).removesuffix('\n')
            if not 1 <= len(token) <= 4096 or not all(33 <= ord(c) <= 126 for c in token):
                raise click.ClickException('Installer authority transport invalid.')
            manifest = stream.read(65_537)
            if manifest:
                try:
                    if len(manifest) > 65_536:
                        raise ValueError()
                    readers = json.loads(manifest)
                    if not isinstance(readers, list) or not readers:
                        raise ValueError()
                except (ValueError, TypeError):
                    raise click.ClickException('Installer reader enrollment manifest invalid.') from None
        else:
            if os.getenv('APP_ENV') == 'production':
                target = os.environ['KAORI_SERVER_NATIVE_TARGET']
                if click.prompt(f'Confirm isolated server target {target}') != target:
                    raise click.ClickException('Target confirmation failed.')
            click.confirm('Create missing exact bootstrap objects and register this internal cluster?', abort=True)
            token = click.prompt('Transient native bootstrap root token', hide_input=True)
        try:
            if enroll_native_proxy:
                if readers is not None:
                    raise ValueError('Optional reader enrollment is not permitted in native Proxy enrollment.')
                enroll_native_registration_proxy(cluster_id, token)
                click.echo('NATIVE_REGISTRATION_CERT_ENROLLMENT=PASS; root retained for governed registration.')
                return
            if installer_stdin:
                if native_proxy:
                    if readers is not None:
                        raise ValueError('Custom JWT reader enrollment is not permitted in the native Proxy path.')
                    identity, created = apply_bootstrap(cluster_id, token, native_proxy=True)
                else:
                    identity, created = apply_bootstrap(cluster_id, token, native_workload=True)
                if readers is not None:
                    enrolled = enroll_runtime_readers(cluster_id, token, readers)
                    click.echo(f'OPTIONAL_READER_ENROLLMENT={enrolled}; delivery and functional admission remain separate.')
                retire_initial_root(cluster_id, token)
            else:
                identity, created = apply_bootstrap(cluster_id, token)
        except Exception:
            raise click.ClickException('Bootstrap blocked; inspect exact existing resources and registration. No destructive repair.') from None
        finally:
            del token
        click.echo(f'Internal bootstrap: PASS; canonical integration ID {identity}; created resources={created}.')
        if installer_stdin:
            if native_proxy:
                click.echo('REGISTRATION_AUTH_METHOD=native_proxy; ROOT_TOKEN_RETIREMENT=PASS')
            else:
                click.echo('REGISTRATION_NATIVE_WORKLOAD=PASS; ROOT_TOKEN_RETIREMENT=PASS')
            click.echo('Optional consumer readiness remains separate.')
        else:
            click.echo('Recovery custody, root retirement, credential rotation and consumer readiness remain separate.')
        return
    if cluster_id is not None:
        raise click.ClickException('--cluster-id is for explicit apply; plan remains read-only.')
    endpoint = _internal_endpoint()
    try:
        OpenBaoClient.verify_internal_active_health(endpoint=endpoint)
    except ValueError as exc:
        raise click.ClickException('Bootstrap inspection requires verified active internal health.') from exc

    token = click.prompt('Short-lived non-root inspection token', hide_input=True)
    try:
        summary = OpenBaoClient.inspect_internal_bootstrap(endpoint=endpoint, token=token)
    except ValueError as exc:
        raise click.ClickException(
            'Bootstrap inspection denied or unavailable; verify scoped authority and audit.'
        ) from exc
    finally:
        del token
    click.echo(
        'Bootstrap inspection: expected audit configuration=observed, '
        f'KV v2 mounts={summary[0]}, AppRole mounts={summary[1]}.'
    )
    click.echo('PLAN ONLY: no provider writes; mount, policy, identity and runtime admission remain pending.')

@click.command('qualify-openbao', short_help='Inspect a local OpenBao registration candidate without activating it.')
@click.option('--ownership', type=click.Choice(['internal', 'external']), required=True)
@click.option('--endpoint', help='Approved external HTTPS origin; omit for the deployment-owned internal store.')
@click.option('--cluster-id', required=True, help='Expected native cluster UUID from independent operator evidence.')
@click.option('--kv-mount', required=True, help='Independently approved exact KV v2 mount segment.')
@click.option('--auth-mount', required=True, help='Independently approved exact AppRole mount segment.')
@click.option('--audit-mount', required=True, help='Independently approved exact audit device mount segment.')
@with_appcontext
def qualify_openbao(
    ownership: str,
    endpoint: str | None,
    cluster_id: str,
    kv_mount: str,
    auth_mount: str,
    audit_mount: str,
) -> None:
    """Local inspection only: no provider writes, registration, credential use or authorization."""
    if os.getenv('APP_ENV') != 'development' or current_app.config.get('APP_ENV') != 'development':
        raise click.ClickException('OpenBao candidate qualification is restricted to explicit local development.')
    if ownership == 'internal':
        if endpoint is not None:
            raise click.ClickException('The internal endpoint is deployment-owned; omit --endpoint.')
        endpoint = _internal_endpoint()
    elif endpoint is None:
        raise click.ClickException('An approved external HTTPS origin is required.')
    target = OpenBaoQualificationTarget(
        ownership=ownership,
        endpoint=endpoint,
        cluster_id=cluster_id,
        kv_mount=kv_mount,
        auth_mount=auth_mount,
        audit_mount=audit_mount,
    )
    token = click.prompt('Short-lived non-root inspection token', hide_input=True)
    try:
        evidence = inspect_registration_candidate(target, token=token)
    except ValueError as exc:
        raise click.ClickException(
            'OpenBao inspection blocked; review approved TLS, cluster, version, token and exact mounts.'
        ) from exc
    finally:
        del token
    click.echo(f'OpenBao {ownership} candidate: observed active version {evidence.version}.')
    click.echo('Cluster match, bounded token, exact KV v2/AppRole mounts and audit configuration: observed.')
    click.echo(f'Observation reference: {evidence.evidence_ref} at {evidence.observed_at.isoformat()}')
    click.echo('REGISTRATION PENDING: independent identity, policy, audit delivery and human acceptance required.')


@click.command('verify-internal-openbao-registration', short_help='Verify the existing internal cluster and scoped registration.')
@click.option('--cluster-id', required=True)
@with_appcontext
def verify_internal_openbao_registration(cluster_id: str) -> None:
    _internal_endpoint()
    try:
        identity = verify_registered_internal(cluster_id)
        row = _registered(cluster_id)
        if row is None or row.integration_instance_id != identity:
            raise ValueError('Registration identity changed during verification.')
        method = (
            'native_proxy' if row.auth_mount == REGISTRATION_AUTH_MOUNT
            else 'jwt' if row.auth_mount == REGISTRATION_JWT_MOUNT else 'approle'
        )
    except Exception:
        raise click.ClickException('Existing internal registration is unavailable or unqualified; no automatic replacement.') from None
    click.echo(f'Existing internal registration: PASS; canonical integration ID {identity}.')
    click.echo(f'REGISTRATION_AUTH_METHOD={method}')


@click.command('rotate-internal-openbao-registration', short_help='Recover the exact internal registration SecretID.')
@click.option('--cluster-id', required=True)
@click.option('--server-recovery', is_flag=True, help='Explicit isolated native server recovery only.')
@with_appcontext
def rotate_internal_openbao_registration(cluster_id: str, server_recovery: bool) -> None:
    _internal_endpoint()
    if server_recovery:
        if os.getenv('APP_ENV') != 'production' or not internal_provider_enabled():
            raise click.ClickException('Explicit isolated native server recovery is required.')
        target = os.environ['KAORI_SERVER_NATIVE_TARGET']
        if click.prompt(f'Confirm isolated server target {target}') != target:
            raise click.ClickException('Target confirmation failed.')
    elif os.getenv('APP_ENV') != 'development' or current_app.config.get('APP_ENV') != 'development':
        raise click.ClickException('Explicit local development is required.')
    click.confirm('Replace the existing scoped registration credential without replacing provider identity?', abort=True)
    token = click.prompt('Transient native recovery root token', hide_input=True)
    try:
        identity, retired = rotate_registration(cluster_id, token, server_recovery=server_recovery)
    except Exception:
        raise click.ClickException('Registration rotation blocked; inspect native issuance and stored identity.') from None
    finally:
        del token
    click.echo(f'Registration rotation committed: canonical integration ID {identity}.')
    if not retired:
        click.echo('Old SecretID retirement not confirmed; review native expiry/revocation independently.')
        raise click.ClickException('Rotation committed but retirement remains pending.')
    click.echo('Old SecretID retirement request accepted; native lifecycle evidence remains required.')


@click.command('registration-workload-candidate', short_help='Run one isolated registration workload qualification phase.')
@click.option('--cluster-id', required=True)
@click.option('--enroll', is_flag=True, help='One-time explicit enrollment and initial receipt adoption.')
@click.option('--status', is_flag=True, help='Observe lifetime without issuance or receipt mutation.')
@click.option('--qualification-rotate', is_flag=True, help='Explicit early replacement on a disposable target.')
@with_appcontext
def registration_workload_candidate(cluster_id: str, enroll: bool, status: bool, qualification_rotate: bool) -> None:
    import re
    from datetime import timedelta
    from pathlib import Path

    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_registration_handover import (
        enroll_registration,
        registration_cycle,
        registration_lifetime_status,
        registration_rotation_evidence,
    )

    target = os.getenv('KAORI_DEV_SESSION_NAMESPACE', '')
    if (
        os.getenv('APP_ENV') != 'development'
        or current_app.config.get('APP_ENV') != 'development'
        or not re.fullmatch(r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}', target)
        or os.getenv('KAORI_REGISTRATION_WORKLOAD_CANDIDATE') != 'true'
    ):
        raise click.ClickException('Explicit isolated registration workload candidate required.')
    _internal_endpoint()
    root = Path('/run/kaori/registration-state')
    if sum((enroll, status, qualification_rotate)) > 1:
        raise click.ClickException('Choose enrollment, observation or qualification replacement.')
    try:
        if enroll:
            if click.prompt(f'Confirm isolated target {target}') != target:
                raise ValueError
            token = click.prompt('Transient native enrollment root token', hide_input=True)
            try:
                identity = enroll_registration(root=root, cluster_id=cluster_id, token=token)
            finally:
                del token
            click.echo(f'REGISTRATION_WORKLOAD_ENROLLMENT=PASS; canonical integration ID {identity}')
            return
        row = _registered(cluster_id)
        if row is None:
            raise ValueError
        if status:
            lifetime = registration_lifetime_status(
                root=root, cluster_id=cluster_id, provider_id=row.integration_instance_id,
            )
            click.echo(f'REGISTRATION_LIFETIME={lifetime.upper()}')
            evidence = lifetime == 'healthy' and registration_rotation_evidence(
                root=root, cluster_id=cluster_id, provider_id=row.integration_instance_id,
            )
            click.echo('REGISTRATION_ROTATION_EVIDENCE=' + ('PASS' if evidence else 'NOT_PROVEN'))
            return
        if qualification_rotate and click.prompt(f'Confirm early replacement on isolated target {target}') != target:
            raise ValueError
        state = registration_cycle(
            root=root, cluster_id=cluster_id, provider_id=row.integration_instance_id,
            execution_budget=timedelta(hours=1), qualification_rotate=qualification_rotate,
        )
        click.echo(f'REGISTRATION_WORKLOAD_CYCLE={state.state}')
    except Exception:
        raise click.ClickException('Registration workload candidate blocked; preserve private custody.') from None
