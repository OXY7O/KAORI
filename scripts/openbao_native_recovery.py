"""Independent native OpenBao recovery operator (source candidate, #5968).

No KAORI database connection, application context or root token file.
Operator credentials remain in process memory; native provider owns authentication,
quorum and token issuance. Only the fixed private server origin is admitted.
Explicit bundled material recovery reuses the existing protected envelope writer.
"""
from __future__ import annotations

import base64
import binascii
import os
import re
import stat
import sys
import warnings
from collections.abc import Callable
from contextlib import redirect_stdout
from getpass import GetPassWarning, getpass
from io import StringIO
from typing import TextIO
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient, _read_metadata, _verify_internal_audit,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster

MOUNT = 'kaori-operator-userpass'
POLICY = 'kaori-operator-root-recovery'
USER = 'recovery-operator'
ATTEMPT = '/v1/sys/generate-root-token/attempt'
UPDATE = '/v1/sys/generate-root-token/update'
LOOKUP = '/v1/auth/token/lookup-self'
REVOKE = '/v1/auth/token/revoke-self'
TTL = 600
MAX_TTL = 900
RULES = (
    ('auth/token/lookup-self', ('read',)),
    ('auth/token/revoke-self', ('update',)),
    ('sys/generate-root-token/attempt', ('read', 'update', 'delete')),
    ('sys/generate-root-token/update', ('update',)),
)
POLICY_TEXT = '\n\n'.join(
    'path "' + path + '" {\n  capabilities = [' + ', '.join('"' + cap + '"' for cap in caps) + ']\n}'
    for path, caps in RULES
) + '\n'
USER_SETTINGS = {
    'token_policies': [POLICY], 'token_no_default_policy': True,
    'token_type': 'service', 'token_ttl': TTL, 'token_max_ttl': MAX_TTL,
    'token_explicit_max_ttl': MAX_TTL, 'token_period': 0, 'token_num_uses': 0,
}


def require(condition: bool) -> None:
    if not condition:
        raise SecretProviderError('Independent native recovery authority is unqualified.')


def valid_token(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r'[!-~]{1,4096}', value) is not None


def data(transport, path: str, *, token: str, method: str = 'GET', payload: dict | None = None) -> dict:
    code, body = transport._request(path, method=method, token=token, payload=payload)
    result = body.get('data')
    require(code == 200 and isinstance(result, dict))
    return result


def write(transport, path: str, *, token: str, payload: dict) -> None:
    code, _ = transport._request(path, method='POST', token=token, payload=payload)
    require(code in (200, 204))


def root_authority(transport, token: str) -> None:
    require(valid_token(token))
    observed = data(transport, LOOKUP, token=token)
    require(observed.get('policies') == ['root'] and observed.get('identity_policies') in (None, []))


def revoke(transport, token: str) -> None:
    write(transport, REVOKE, token=token, payload={})
    code, _ = transport._request(LOOKUP, token=token)
    require(code == 403)


def operator_login(transport, password: str) -> str:
    code, body = transport._request(
        f'/v1/auth/{MOUNT}/login/{USER}', method='POST', payload={'password': password},
    )
    auth = body.get('auth')
    token = auth.get('client_token') if isinstance(auth, dict) else None
    require(code == 200 and valid_token(token))
    try:
        observed = data(transport, LOOKUP, token=token)
        require(
            observed.get('policies') == [POLICY]
            and observed.get('identity_policies') in (None, [])
            and observed.get('path') == f'auth/{MOUNT}/login/{USER}'
            and observed.get('type') == 'service'
            and type(observed.get('ttl')) is int and 0 < observed['ttl'] <= TTL
            and observed.get('creation_ttl') == TTL
            and observed.get('explicit_max_ttl') == MAX_TTL
        )
    except (Exception, KeyboardInterrupt):
        revoke(transport, token)
        raise
    return token


def enroll(transport, cluster_id: str, initial_root: str, password: str) -> None:
    """Create exact operator identity once; never overwrite an existing mount."""
    require(re.fullmatch(r'[!-~]{32,64}', password) is not None and password != initial_root)
    _require_current_cluster(transport, cluster_id=cluster_id)
    root_authority(transport, initial_root)
    audits = _read_metadata(transport, initial_root, '/v1/sys/audit')
    _verify_internal_audit(audits)
    require(set(audits) == {'kaori-operator/'})
    auth = _read_metadata(transport, initial_root, '/v1/sys/auth')
    policy_path = '/v1/sys/policies/acl/' + POLICY
    require(MOUNT + '/' not in auth and transport._request(policy_path, token=initial_root)[0] == 404)
    write(transport, policy_path, token=initial_root, payload={'policy': POLICY_TEXT})
    write(transport, '/v1/sys/auth/' + MOUNT, token=initial_root, payload={'type': 'userpass'})
    write(transport, f'/v1/auth/{MOUNT}/users/{USER}', token=initial_root,
          payload={'password': password, **USER_SETTINGS})
    verify_enrolled_identity(transport, cluster_id, initial_root)
    token = operator_login(transport, password)
    try:
        verify_operator_boundary(transport, token)
    finally:
        revoke(transport, token)


def verify_enrolled_identity(transport, cluster_id: str, root: str) -> None:
    """Fixed read-only recovery authority proof; no KV or identity repair."""
    _require_current_cluster(transport, cluster_id=cluster_id)
    root_authority(transport, root)
    audits = _read_metadata(transport, root, '/v1/sys/audit')
    _verify_internal_audit(audits)
    require(set(audits) == {'kaori-operator/'})
    policy = data(transport, '/v1/sys/policies/acl/' + POLICY, token=root)
    require(policy.get('policy', '').strip() == POLICY_TEXT.strip())
    auth = _read_metadata(transport, root, '/v1/sys/auth')
    require(auth.get(MOUNT + '/', {}).get('type') == 'userpass')
    user = data(transport, f'/v1/auth/{MOUNT}/users/{USER}', token=root)
    require(all(user.get(key) == value for key, value in USER_SETTINGS.items()))
    _require_current_cluster(transport, cluster_id=cluster_id)


def require_idle(transport, token: str) -> dict:
    status = data(transport, ATTEMPT, token=token)
    require(status.get('started') is False and status.get('complete') is False
            and status.get('progress') == 0 and status.get('required') == 3
            and type(status.get('otp_length')) is int and 16 <= status['otp_length'] <= 128)
    return status


def verify_operator_boundary(transport, token: str) -> dict:
    status = require_idle(transport, token)
    for path in (ATTEMPT, '/v1/sys/generate-root/attempt'):
        code, _ = transport._request(path)
        require(code in (403, 404))
    # Nonmutating denial probe against policy administration. No secret
    # material path is read and no privileged mutation is attempted.
    code, _ = transport._request('/v1/sys/policies/acl/root', token=token)
    require(code == 403)
    return status


def decode_native_token(encoded: str, otp: str) -> str:
    """Modern native RawStdEncoding/XOR format, per pinned SDK; no legacy UUID mode."""
    require(isinstance(encoded, str) and re.fullmatch(r'[A-Za-z0-9+/]{1,256}', encoded) is not None)
    require(isinstance(otp, str) and re.fullmatch(r'[A-Za-z0-9]{16,128}', otp) is not None)
    try:
        raw = base64.b64decode(encoded + '=' * (-len(encoded) % 4), validate=True)
        require(len(raw) == len(otp))
        token = bytes(a ^ b for a, b in zip(raw, otp.encode('ascii'), strict=True)).decode('ascii')
        require(valid_token(token))
        return token
    except (ValueError, UnicodeError, binascii.Error):
        raise SecretProviderError('Native encoded token format is unqualified.') from None


def startup_recovery_preflight(references: list[str]) -> None:
    """Validate the existing bundled recovery boundary before generating root."""
    from scripts.devcontainer import provision_native_startup as startup

    startup._server_target()
    startup._recovery_versions(references, server=True)
    info = startup.OUTPUT.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700 and not any(startup.OUTPUT.iterdir()))
    # These inputs are independently custodied and only mounted in the
    # existing material recovery job, never the CA-only operator job.
    lines = startup._private_file(startup.DB_ROOT).splitlines()
    require(len(lines) == 1 and re.fullmatch(r'KAORI_RUNTIME_PASSWORD=[A-Za-z0-9_-]{32,256}', lines[0]) is not None)
    startup._server_redis_password()


def recover_startup_material(transport, cluster_id: str, root: str, references: list[str]) -> None:
    """Reuse the bundled exact-version delivery and comparison; no legacy fallback."""
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint
    from scripts.devcontainer import provision_native_startup as startup

    startup_recovery_preflight(references)
    _require_current_cluster(transport, cluster_id=cluster_id)
    root_authority(transport, root)
    mounts = _read_metadata(transport, root, '/v1/sys/auth')
    require(mounts.get(native_checkpoint.MOUNT + '/', {}).get('type') == 'cert')
    require(startup.CHECKPOINT_MOUNT + '/' not in mounts)
    for path in (
        '/v1/' + startup.CHECKPOINT_DATA_PATH.replace('/data/', '/metadata/'),
        '/v1/sys/policies/acl/' + startup.CHECKPOINT_POLICY,
    ):
        require(transport._request(path, token=root)[0] == 404)
    # Do not print the existing delivery marker before the final comparison
    # and generated-root/operator retirement have completed.
    with redirect_stdout(StringIO()):
        startup.recover(cluster_id, root, references, server=True)
        versions = startup._recovery_versions(references, server=True)
        require({path.name for path in startup.OUTPUT.iterdir()} ==
                {f'{scope}.json' for scope in versions})
        startup.recover(cluster_id, root, references, server=True, compare_only=True)
    _require_current_cluster(transport, cluster_id=cluster_id)


def prove_quorum(
    transport, cluster_id: str, operator_token: str, prompt: Callable[[str], str],
    *, verify_identity: bool = False, startup_references: list[str] | None = None,
) -> None:
    """Generate, perform the fixed admitted operation, then retire root."""
    if startup_references is not None:
        require(verify_identity)
        startup_recovery_preflight(startup_references)
    _require_current_cluster(transport, cluster_id=cluster_id)
    idle = verify_operator_boundary(transport, operator_token)
    import secrets
    import string

    otp = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(idle['otp_length']))
    started = data(transport, ATTEMPT, token=operator_token, method='POST', payload={'otp': otp})
    nonce = started.get('nonce')
    require(isinstance(nonce, str) and str(UUID(nonce)) == nonce)
    seen: set[bytes] = set()
    generated = None
    try:
        require(started.get('started') is True and started.get('complete') is False
                and started.get('progress') == 0 and started.get('required') == 3
                and started.get('otp_length') == len(otp))
        for index in range(1, 4):
            share = prompt(f'Independent custodian share {index}/3: ')
            # Normalize the decoded bytes, not textual encodings, to detect duplicates.
            try:
                raw = bytes.fromhex(share) if re.fullmatch(r'[0-9a-fA-F]+', share) else base64.b64decode(share, validate=True)
            except (ValueError, binascii.Error):
                raise SecretProviderError('Recovery share format denied.') from None
            require(16 <= len(raw) <= 128 and raw not in seen)
            seen.add(raw)
            _require_current_cluster(transport, cluster_id=cluster_id)
            result = data(transport, UPDATE, token=operator_token, method='POST',
                          payload={'key': raw.hex(), 'nonce': nonce})
            del share, raw
            require(result.get('nonce') == nonce and result.get('required') == 3
                    and result.get('progress') == index and result.get('complete') is (index == 3))
            if index < 3:
                require(not result.get('encoded_token'))
            else:
                generated = decode_native_token(result['encoded_token'], otp)
        require(generated is not None)
        root_authority(transport, generated)
        if verify_identity:
            verify_enrolled_identity(transport, cluster_id, generated)
        if startup_references is not None:
            recover_startup_material(transport, cluster_id, generated, startup_references)
        retiring = generated
        generated = None
        revoke(transport, retiring)
        del retiring
        require_idle(transport, operator_token)
        _require_current_cluster(transport, cluster_id=cluster_id)
    finally:
        seen.clear()
        # Never cancel an attempt whose nonce was not observed as ours.
        # Uncertain generation/revocation must be treated as failed custody.
        # A revocation already attempted above is never replayed automatically.
        if generated is not None:
            root_authority(transport, generated)
            revoke(transport, generated)
        status = data(transport, ATTEMPT, token=operator_token)
        if status.get('started') is True and status.get('nonce') == nonce:
            code, _ = transport._request(ATTEMPT, method='DELETE', token=operator_token)
            require(code == 204)
            require_idle(transport, operator_token)


def hidden(prompt: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter('error', GetPassWarning)
        return getpass(prompt)


def installer_handoff(stream: TextIO, target: str) -> tuple[str, str]:
    """Consume one private installer pipe; do not accept a terminal or a replay file."""
    require(not stream.isatty())
    # The trusted installer must provide a bounded pipe and close its writer.
    # Validate all framing before any provider mutation.
    frame = stream.read(4609)
    require(len(frame) < 4609)
    fields = frame.split('\n')
    require(len(fields) == 5 and fields[-1] == '' and fields[0] == target)
    root, password, confirmation = fields[1:4]
    require(valid_token(root) and re.fullmatch(r'[!-~]{32,64}', password) is not None
            and password == confirmation and root != password)
    return root, password


def main() -> None:
    try:
        require(len(sys.argv) in (3, 8))
        action, cluster_id = sys.argv[1:3]
        require(action in ('enroll', 'enroll-installer-stdin', 'verify', 'rehearse', 'verify-recovery',
                           'recover-startup'))
        require(len(sys.argv) == (8 if action == 'recover-startup' else 3))
        references = sys.argv[3:] if action == 'recover-startup' else None
        require(str(UUID(cluster_id)) == cluster_id)
        installer = action == 'enroll-installer-stdin'
        if installer:
            require(stat.S_ISFIFO(os.fstat(sys.stdin.fileno()).st_mode))
        else:
            require(sys.stdin.isatty() and sys.stdout.isatty())
        require(os.getenv('APP_ENV') == 'production'
                and re.fullmatch(r'kaori-app-[a-z0-9]+(?:-[a-z0-9]+)*',
                                 os.getenv('KAORI_SERVER_NATIVE_TARGET', '')) is not None
                and os.getenv(OpenBaoClient.allowed_origins_env) == 'https://secret-store:8200'
                and os.getenv(OpenBaoClient.ca_bundle_env) == '/run/kaori/operator-ca.crt'
                and not any(os.getenv(key) for key in (
                    'BAO_TOKEN', 'VAULT_TOKEN', 'DATABASE_URL', 'KAORI_DB_MIGRATION_URL',
                    'BAO_PG_CONNECTION_URL', 'ADMIN_PASSWORD', 'REDIS_PASSWORD',
                )))
        target = os.environ['KAORI_SERVER_NATIVE_TARGET']
        if not installer:
            require(input(f'Confirm isolated target {target}: ') == target)
        transport = KV2HTTPTransport(endpoint='https://secret-store:8200',
                                    provider_label=OpenBaoClient.provider_label,
                                    allowed_origins_env=OpenBaoClient.allowed_origins_env,
                                    ca_bundle_env=OpenBaoClient.ca_bundle_env)
        if installer:
            initial_root, password = installer_handoff(sys.stdin, target)
            try:
                enroll(transport, cluster_id, initial_root, password)
            finally:
                del initial_root, password
            print('NATIVE_OPERATOR_ENROLLMENT=PASS; root retirement not admitted')
            return
        _require_current_cluster(transport, cluster_id=cluster_id)
        if references is not None:
            startup_recovery_preflight(references)
        password = hidden('Independent OpenBao operator password: ')
        if action == 'enroll':
            require(password == hidden('Confirm independent operator password: '))
            enroll(transport, cluster_id, hidden('Transient initial root: '), password)
            print('NATIVE_OPERATOR_ENROLLMENT=PASS; root retirement not admitted')
            return
        token = operator_login(transport, password)
        del password
        try:
            verify_operator_boundary(transport, token)
            if action in ('rehearse', 'verify-recovery', 'recover-startup'):
                confirmation = 'RECOVER' if references is not None else 'REHEARSE'
                require(input(f'Confirm independent three-share operation [{confirmation}]: ') == confirmation)
                prove_quorum(transport, cluster_id, token, hidden,
                             verify_identity=action != 'rehearse', startup_references=references)
        finally:
            revoke(transport, token)
        print({
            'verify': 'NATIVE_OPERATOR_LOGIN=PASS',
            'rehearse': 'NATIVE_OPERATOR_REHEARSAL=PASS',
            'verify-recovery': 'NATIVE_RECOVERY_IDENTITY=PASS; metadata only',
            'recover-startup': 'NATIVE_INDEPENDENT_STARTUP_RECOVERY=PASS; five exact envelopes; tokens retired',
        }[action])
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: native recovery incomplete; preserve target and independent custody. No automatic retry.') from None


if __name__ == '__main__':
    main()
