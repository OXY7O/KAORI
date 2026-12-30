"""Private purpose-separated parent login operation, never a web API.

The future dedicated isolated process reads only its own protected key, exact
public installation/attempt and provider trust. Its parent handle is returned
only over a controller-owned private pipe, not printed or persisted. No
generic token creation, root fallback, provider data read or signature.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from cryptography.hazmat.primitives.asymmetric import rsa

from app.bootstrap.ssh_material_broker import _check_role
from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    _assertion,
    _identity,
)
from scripts.devcontainer.credential_evidence_intake import PublicationSelection
from scripts.devcontainer.managed_ssh_evidence_attempt import verify_managed_attempt
from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage, mark_stage
from scripts.devcontainer.managed_ssh_evidence_install import _public_pin
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan


def _deny() -> SecretProviderError:
    return SecretProviderError('Managed SSH evidence identity is unavailable or unqualified.')


def _token(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 4096 and all(33 <= ord(c) <= 126 for c in value)


def retire_parent(transport: KV2HTTPTransport, *, cluster: str, token: str) -> None:
    """Retire exact known parent including its descendants; already gone is safe."""
    if not _token(token) or transport.endpoint != native.ENDPOINT or transport.namespace:
        raise _deny()
    native._require_current_cluster(transport, cluster_id=cluster)
    status, _ = transport._request('/v1/auth/token/lookup-self', token=token)
    if status == 403:
        return
    if status != 200:
        raise _deny()
    status, _ = transport._request('/v1/auth/token/revoke-self', method='POST', token=token, payload={})
    if status != 204 or transport._request('/v1/auth/token/lookup-self', token=token)[0] != 403:
        raise _deny()


def acquire_parent(
    *,
    selection: PublicationSelection,
    raw_attempt: bytes,
    raw_install: bytes,
    pin: bytes,
    project: str,
    connection_id: int,
    source: str,
    image: str,
    identity_pins: tuple[str, str],
    nonce: str,
    purpose: str,
    key: rsa.RSAPrivateKey,
    transport: KV2HTTPTransport,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Validate both permits and exact protected identity before native login.

    The caller must own the private reserved attempt and ensure that only the
    matching purpose-specific process can run. An ambiguous login is held
    until its native bounded lifetime expires, never automatically retried.
    """
    token = None
    try:
        mark_stage('identity-bind')
        if (
            purpose not in ('sign', 'inspect')
            or not isinstance(key, rsa.RSAPrivateKey)
            or key.key_size != 3072
            or transport.endpoint != native.ENDPOINT
            or transport.namespace
            or _public_pin(key.public_key()) != identity_pins[0 if purpose == 'sign' else 1]
        ):
            raise _deny()
        started = now()
        cluster = selection.native.deployment.transit.cluster_id
        plan = managed_evidence_plan(selection, project=project, connection_id=connection_id, now=started)
        role = plan.roles[0 if purpose == 'sign' else 1]
        last = started
        attempt = verify_managed_attempt(
            raw_attempt,
            raw_install,
            pin,
            selection=selection,
            project=project,
            connection_id=connection_id,
            source=source,
            image=image,
            sign_identity_sha256=identity_pins[0],
            inspect_identity_sha256=identity_pins[1],
            nonce=nonce,
            now=started,
        )
        if attempt is None:
            raise _deny()

        def current():
            nonlocal last
            mark_stage('identity-current')
            observed = now()
            if (
                observed < last
                or verify_managed_attempt(
                    raw_attempt,
                    raw_install,
                    pin,
                    selection=selection,
                    project=project,
                    connection_id=connection_id,
                    source=source,
                    image=image,
                    sign_identity_sha256=identity_pins[0],
                    inspect_identity_sha256=identity_pins[1],
                    nonce=nonce,
                    now=observed,
                )
                != attempt
            ):
                raise _deny()
            mark_stage('native-cluster')
            native._require_current_cluster(transport, cluster_id=cluster)
            last = now()
            if not observed <= last < attempt.expires_at:
                raise _deny()

        current()
        mark_stage('identity-login')
        authority = f'managed-ssh-{purpose}-{plan.fingerprint}'
        mount, _, _ = _identity(authority, cluster)
        assertion = _assertion(authority=authority, cluster_id=cluster, key=key)
        code, response = transport._request(
            f'/v1/auth/{mount}/login', method='POST', payload={'role': 'issuer', 'jwt': assertion}
        )
        auth = response.get('auth')
        if isinstance(auth, dict) and _token(auth.get('client_token')):
            token = auth['client_token']
        if (
            code != 200
            or token is None
            or auth.get('policies') != [role.parent_policy]
            or auth.get('identity_policies') not in (None, [])
            or type(auth.get('lease_duration')) is not int
            or not 0 < auth['lease_duration'] <= 120
            or type(auth.get('renewable')) is not bool
        ):
            raise _deny()
        mark_stage('identity-policy')
        principal = native._data(transport, token, '/v1/auth/token/lookup-self')
        acl = native._data(transport, token, '/v1/sys/policies/acl/' + role.parent_policy)
        if (
            principal is None
            or principal.get('policies') != [role.parent_policy]
            or principal.get('identity_policies') not in (None, [])
            or principal.get('orphan') is not True
            or principal.get('type') != 'service'
            or type(principal.get('renewable')) is not bool
            or principal.get('explicit_max_ttl') != 120
            or type(principal.get('ttl')) is not int
            or not 0 < principal['ttl'] <= 120
            or acl is None
            or not native._policy_matches(acl, role.parent_acl)
        ):
            raise _deny()
        mark_stage('identity-role')
        _check_role(transport, token, role)
        current()
        return token
    except Exception:
        if token is not None:
            try:
                retire_parent(transport, cluster=selection.native.deployment.transit.cluster_id, token=token)
            except Exception:
                pass
        raise _deny() from None


def role_job(operation: str, purpose: str, reader, writer) -> None:
    """Private role subprocess entry; fixed pin, CA, receipt and identity mount."""
    import json

    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2TransportPolicy
    from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        _protected_runtime_key,
    )
    from scripts.devcontainer.managed_ssh_evidence_job_packet import verify_packet
    from scripts.devcontainer.managed_ssh_evidence_protocol import decode, frame, write

    if purpose not in ('sign', 'inspect') or operation not in ('login', 'retire'):
        raise _deny()
    mark_stage('packet-frame')
    message = frame(reader)
    required = {'schema', 'packet'} | ({'parent'} if operation == 'retire' else set())
    if message is None or set(message) != required or message['schema'] != 'kaori.local.managed_ssh_role.request.v1':
        raise _deny()
    raw = decode(message['packet'], 65536)
    observed = datetime.now(UTC)
    verify_at = observed
    if operation == 'retire':
        # Cleanup can outlive the 90s attempt; validate its original signed
        # historical binding, never mint or renew from an expired permit.
        attempt_raw = decode(json.loads(raw)['attempt'], 16384)
        verify_at = datetime.fromisoformat(json.loads(attempt_raw)['payload']['issued_at'])
        if verify_at > observed:
            raise _deny()
    packet = verify_packet(raw, now=verify_at)
    mark_stage('transport')
    transport = KV2HTTPTransport(
        endpoint=native.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env,
        ),
    )
    selection = packet.selection
    cluster = selection.native.deployment.transit.cluster_id
    if operation == 'retire':
        mark_stage('parent-retirement')
        token = message['parent']
        if not _token(token):
            raise _deny()
        native._require_current_cluster(transport, cluster_id=cluster)
        status, response = transport._request('/v1/auth/token/lookup-self', token=token)
        if status != 403:
            identity = response.get('data')
            role = managed_evidence_plan(
                selection, project=packet.project, connection_id=packet.connection_id, now=verify_at
            ).roles[0 if purpose == 'sign' else 1]
            if (
                status != 200
                or not isinstance(identity, dict)
                or identity.get('policies') != [role.parent_policy]
                or identity.get('identity_policies') not in (None, [])
                or identity.get('type') != 'service'
                or identity.get('orphan') is not True
                or identity.get('explicit_max_ttl') != 120
            ):
                raise _deny()
            retire_parent(transport, cluster=cluster, token=token)
        write(
            writer,
            {
                'schema': 'kaori.local.managed_ssh_role.retired.v1',
                'attempt_ref': packet.attempt.evidence_ref,
                'purpose': purpose,
            },
        )
        return
    mark_stage('identity-key')
    key = _protected_runtime_key('/run/kaori/managed-ssh-role/identity.pem')
    token = acquire_parent(
        selection=selection,
        raw_attempt=packet.raw_attempt,
        raw_install=packet.raw_install,
        pin=packet.pin,
        project=packet.project,
        connection_id=packet.connection_id,
        source=packet.source,
        image=packet.image,
        identity_pins=packet.identity_pins,
        nonce=packet.nonce,
        purpose=purpose,
        key=key,
        transport=transport,
    )
    try:
        mark_stage('parent-frame')
        write(
            writer,
            {
                'schema': 'kaori.local.managed_ssh_role.parent.v1',
                'attempt_ref': packet.attempt.evidence_ref,
                'purpose': purpose,
                'parent': token,
            },
        )
    except Exception:
        try:
            retire_parent(transport, cluster=cluster, token=token)
        finally:
            raise _deny() from None


def main() -> int:
    import os
    import sys

    try:
        if (
            len(sys.argv) != 3
            or os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_MANAGED_SSH_ROLE_JOB') != '1'
            or os.geteuid() != 1000
            or os.getpid() != 1
            or sys.stdin.isatty()
            or sys.stdout.isatty()
        ):
            raise _deny()
        if os.getenv('KAORI_MANAGED_SSH_PREWARM') == '1':
            from scripts.devcontainer.managed_ssh_evidence_protocol import write

            if sys.argv[1] not in ('login', 'retire') or sys.argv[2] not in ('sign', 'inspect'):
                raise _deny()
            write(
                sys.stdout.buffer,
                {'schema': 'kaori.local.managed_ssh_job.ready.v1', 'job': sys.argv[2] + '-' + sys.argv[1]},
            )
        if sys.argv[1] not in ('login', 'retire') or sys.argv[2] not in ('sign', 'inspect'):
            raise _deny()
        with FailureStage(sys.argv[2] + '-' + sys.argv[1]) as diagnostic:
            try:
                role_job(sys.argv[1], sys.argv[2], sys.stdin.buffer, sys.stdout.buffer)
            except Exception:
                if os.getenv('KAORI_MANAGED_SSH_PREWARM') == '1':
                    diagnostic.emit(sys.stdout.buffer)
                raise
        return 0
    except Exception:
        print('MANAGED_SSH_ROLE_JOB=REFUSED; preserve target.', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
