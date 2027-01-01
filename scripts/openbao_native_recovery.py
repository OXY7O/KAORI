"""Independent native OpenBao recovery operator (source candidate, #5968).

No KAORI database connection, application context or root token file.
Operator credentials remain in process memory; native provider owns authentication,
quorum and token issuance. Only the fixed private server origin is admitted.
Explicit bundled material recovery reuses the existing protected envelope writer.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import stat
import sys
import time
import warnings
from collections.abc import Callable
from contextlib import contextmanager, redirect_stdout
from dataclasses import dataclass
from datetime import UTC, datetime
from getpass import GetPassWarning, getpass
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, TextIO
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
    SecretProviderError,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient,
    _read_metadata,
    _verify_internal_audit,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster

if TYPE_CHECKING:
    from app.bootstrap.ssh_credential_enrollment import SSHEnrollmentReceipt
    from scripts.devcontainer.native_five_key_dispatch_native import NativeFiveKeyRecovery
    from scripts.issuer_native_recovery import IssuerRecovery
    from scripts.managed_issuer_upgrade_recovery import ManagedIssuerUpgradeRecovery
    from scripts.managed_ssh_evidence_install_recovery import ManagedSSHInstallRecovery
    from scripts.ssh_evidence_delegation import SSHEvidenceDelegation
    from scripts.ssh_material_broker_recovery import BrokerRecovery
    from scripts.ssh_metadata_delegation import MetadataDelegation
    from scripts.ssh_native_enrollment import SSHRecoveryIntake
    from scripts.worker_custody_recovery import WorkerCustodyRecovery

_INVENTORY_RECOVERY_ACTION = 'recover-inventory-publisher'
_SSH_RECOVERY_ACTION = 'recover-ssh-enrollment'
_SSH_METADATA_ACTION = 'delegate-ssh-metadata'
_SSH_EVIDENCE_ACTION = 'delegate-ssh-evidence'
_ISSUER_INSPECTION_ACTION = 'delegate-issuer-inspection'
_ISSUER_POSSESSION_ACTION = 'sign-issuer-possession'
_MANAGED_ISSUER_INSTALL_ACTION = 'install-managed-issuer-identities'
_MANAGED_SSH_INSTALL_ACTION = 'install-managed-ssh-evidence-identities'
_ISSUER_ACTIONS = (
    _ISSUER_INSPECTION_ACTION,
    _ISSUER_POSSESSION_ACTION,
    _MANAGED_ISSUER_INSTALL_ACTION,
    _MANAGED_SSH_INSTALL_ACTION,
)
# One action set controls both pre-authentication share collection and proof dispatch.
# An action must never reach operator login without the required quorum input.
_QUORUM_ACTIONS = (
    'rehearse',
    'verify-recovery',
    'recover-startup',
    'recover-external-startup',
    'recover-certificates',
    'recover-certificates-negative',
    _INVENTORY_RECOVERY_ACTION,
    _SSH_RECOVERY_ACTION,
    _SSH_METADATA_ACTION,
    _SSH_EVIDENCE_ACTION,
    *_ISSUER_ACTIONS,
)
_INVENTORY_RECOVERY_INTAKE = '/run/kaori/inventory-enrollment-admission.json'


def _inventory_recovery_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class InventoryRecoveryAdmission:
    target: str
    source: str
    image: str
    cluster: str
    raw: str
    local: bool = False

    def validate(self):
        from scripts.inventory_native_enrollment import parse_admission

        return parse_admission(
            self.raw,
            target=self.target,
            source=self.source,
            image=self.image,
            cluster=self.cluster,
            now=_inventory_recovery_now(),
            local=self.local,
        )

    def enroll(self, transport: KV2HTTPTransport, temporary_root: str) -> None:
        from scripts.inventory_native_enrollment import run_installer_enrollment

        reference, public_key = self.validate()
        run_installer_enrollment(transport, reference, public_key, bootstrap_root=temporary_root)


def inventory_recovery_admission(target: str, cluster: str) -> InventoryRecoveryAdmission:
    require(os.getenv('KAORI_NATIVE_INVENTORY_RECOVERY') == '1')
    local = target == os.getenv('KAORI_LOCAL_RECOVERY_TARGET', '')
    if local:
        require(
            not os.getenv('KAORI_SERVER_NATIVE_TARGET')
            and os.geteuid() == 1000
            and os.getenv('KAORI_LOCAL_INVENTORY_RECOVERY') == '1'
        )
    else:
        require(target.startswith('kaori-app-uat-'))
    fd = os.open(_INVENTORY_RECOVERY_INTAKE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == (1000 if local else 0)
            and stat.S_IMODE(info.st_mode) == 0o444
            and info.st_nlink == 1
            and 0 < info.st_size <= 32768
            and bool(os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY)
        )
        raw = stream.read(32769).decode('ascii')
    admission = InventoryRecoveryAdmission(
        target,
        os.getenv('APP_BUILD_SHA', ''),
        os.getenv('KAORI_NATIVE_RECOVERY_IMAGE', ''),
        cluster,
        raw,
        local=local,
    )
    admission.validate()
    return admission


def ssh_recovery_admission(target: str, cluster: str):
    from scripts.ssh_native_enrollment import SSHRecoveryIntake

    server = os.getenv('KAORI_SERVER_NATIVE_TARGET', '')
    local_target = os.getenv('KAORI_LOCAL_RECOVERY_TARGET', '')
    local = bool(local_target)
    require(
        os.getenv('KAORI_NATIVE_SSH_RECOVERY') == '1'
        and recovery_target(server, local_target, _SSH_RECOVERY_ACTION, local_ssh=_local_ssh_recovery_enabled())
        == target
        and os.geteuid() == (1000 if local else 0)
    )
    intake = SSHRecoveryIntake(
        target=target,
        source=os.getenv('APP_BUILD_SHA', ''),
        image=os.getenv('KAORI_NATIVE_RECOVERY_IMAGE', ''),
        cluster=cluster,
        digest=os.getenv('KAORI_NATIVE_SSH_ADMISSION_DIGEST', ''),
        local=local,
    )
    intake.validate()
    return intake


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
POLICY_TEXT = (
    '\n\n'.join(
        'path "' + path + '" {\n  capabilities = [' + ', '.join('"' + cap + '"' for cap in caps) + ']\n}'
        for path, caps in RULES
    )
    + '\n'
)
USER_SETTINGS = {
    'token_policies': [POLICY],
    'token_no_default_policy': True,
    'token_type': 'service',
    'token_ttl': TTL,
    'token_max_ttl': MAX_TTL,
    'token_explicit_max_ttl': MAX_TTL,
    'token_period': 0,
    'token_num_uses': 0,
}


class RecoveryStageError(SecretProviderError):
    """Fixed stage label only; never carries provider response or secret input."""


@contextmanager
def recovery_stage(label: str):
    try:
        yield
    except RecoveryStageError:
        raise
    except (Exception, KeyboardInterrupt):
        raise RecoveryStageError(label) from None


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


class InvalidOperatorPassword(SecretProviderError):
    """OpenBao explicitly rejected a login without issuing authority."""


def operator_login(transport, password: str) -> str:
    code, body = transport._request(
        f'/v1/auth/{MOUNT}/login/{USER}',
        method='POST',
        payload={'password': password},
    )
    auth = body.get('auth')
    if (
        code == 400
        and auth is None
        and body.get('errors')
        in (
            ['invalid credentials'],
            ['invalid username or password'],
        )
    ):
        raise InvalidOperatorPassword('Independent OpenBao operator password rejected.')
    token = auth.get('client_token') if isinstance(auth, dict) else None
    require(code == 200 and valid_token(token))
    try:
        observed = data(transport, LOOKUP, token=token)
        require(
            observed.get('policies') == [POLICY]
            and observed.get('identity_policies') in (None, [])
            and observed.get('path') == f'auth/{MOUNT}/login/{USER}'
            and observed.get('type') == 'service'
            and type(observed.get('ttl')) is int
            and 0 < observed['ttl'] <= TTL
            and observed.get('creation_ttl') == TTL
            and observed.get('explicit_max_ttl') == MAX_TTL
        )
    except (Exception, KeyboardInterrupt):
        revoke(transport, token)
        raise
    return token


def install_operator_login(transport) -> str:
    # Fresh local verification only. Do not retry ambiguous responses, token
    # validation, retired authority, quorum submissions, or privilege changes.
    for attempt in range(3):
        try:
            return operator_login(transport, hidden('Re-enter the OpenBao recovery password (not the KAORI login): '))
        except InvalidOperatorPassword:
            if attempt == 2:
                raise
            print('OpenBao rejected the recovery password. Please try again.', file=sys.stderr, flush=True)
    raise AssertionError('unreachable')


def enroll(transport, cluster_id: str, initial_root: str, password: str) -> None:
    """Create exact operator identity once; never overwrite an existing mount."""
    with recovery_stage('recovery operator input validation'):
        require(re.fullmatch(r'[!-~]{32,64}', password) is not None and password != initial_root)
    with recovery_stage('provider identity and initial authority verification'):
        _require_current_cluster(transport, cluster_id=cluster_id)
        root_authority(transport, initial_root)
    with recovery_stage('audit configuration verification'):
        audits = _read_metadata(transport, initial_root, '/v1/sys/audit')
        _verify_internal_audit(audits)
        require(set(audits) == {'kaori-operator/'})
    policy_path = '/v1/sys/policies/acl/' + POLICY
    with recovery_stage('existing recovery operator and policy check'):
        auth = _read_metadata(transport, initial_root, '/v1/sys/auth')
        require(MOUNT + '/' not in auth and transport._request(policy_path, token=initial_root)[0] == 404)
    with recovery_stage('recovery policy creation'):
        write(transport, policy_path, token=initial_root, payload={'policy': POLICY_TEXT})
    with recovery_stage('recovery authentication mount creation'):
        write(transport, '/v1/sys/auth/' + MOUNT, token=initial_root, payload={'type': 'userpass'})
    with recovery_stage('recovery operator account creation'):
        write(
            transport,
            f'/v1/auth/{MOUNT}/users/{USER}',
            token=initial_root,
            payload={'password': password, **USER_SETTINGS},
        )
    with recovery_stage('recovery operator configuration readback'):
        verify_enrolled_identity(transport, cluster_id, initial_root)
    with recovery_stage('recovery operator authentication'):
        token = operator_login(transport, password)
    try:
        with recovery_stage('recovery access boundary verification'):
            verify_operator_boundary(transport, token)
    finally:
        with recovery_stage('temporary operator token retirement'):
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
    require(
        status.get('started') is False
        and status.get('complete') is False
        and status.get('progress') == 0
        and status.get('required') == 3
        and type(status.get('otp_length')) is int
        and 16 <= status['otp_length'] <= 128
    )
    return status


def verify_operator_boundary(transport, token: str) -> dict:
    with recovery_stage('authenticated recovery status verification'):
        status = require_idle(transport, token)
    with recovery_stage('anonymous authenticated-route denial'):
        code, _ = transport._request(ATTEMPT)
        require(code in (403, 404))
    # OpenBao 2.7.3 handleDisabledPath returns 405 for disabled legacy
    # generate-root routes. Do not extend that allowance to authenticated
    # generation or policy administration. The reviewed listener disables
    # both legacy handlers; these are read-only status probes.
    with recovery_stage('legacy recovery route denial'):
        code, _ = transport._request('/v1/sys/generate-root/attempt')
        require(code in (403, 404, 405))
    # Nonmutating denial probe against policy administration. No secret
    # material path is read and no privileged mutation is attempted.
    with recovery_stage('root policy administration denial'):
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


def startup_recovery_preflight(
    references: list[str],
    *,
    external_source: str | None = None,
    cluster_id: str | None = None,
) -> None:
    """Validate the exact recovery boundary before generating root."""
    from scripts.devcontainer import provision_native_startup as startup

    startup._server_target()
    startup._recovery_versions(references, server=True)
    info = startup.OUTPUT.lstat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700
        and not any(startup.OUTPUT.iterdir())
    )
    if external_source is not None:
        from scripts.server_database_boundary import external_committed_recovery_database_admission

        require(cluster_id is not None)
        assert cluster_id is not None
        startup.external_recovery_read_scopes(cluster_id, external_source)
        # Live read-only re-admission in the same operator immediately before quorum.
        external_committed_recovery_database_admission(cluster_id, external_source)
        return
    # These inputs are independently custodied and only mounted in the
    # existing material recovery job, never the CA-only operator job.
    lines = startup._private_file(startup.DB_ROOT).splitlines()
    require(len(lines) == 1 and re.fullmatch(r'KAORI_RUNTIME_PASSWORD=[A-Za-z0-9_-]{32,256}', lines[0]) is not None)
    startup._server_redis_password()


def recover_startup_material(
    transport,
    cluster_id: str,
    root: str,
    references: list[str],
    *,
    external_source: str | None = None,
) -> None:
    """Reuse exact-version delivery and comparison; no legacy fallback."""
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint
    from scripts.devcontainer import provision_native_startup as startup

    if external_source is None:
        startup_recovery_preflight(references)
    else:
        startup_recovery_preflight(references, external_source=external_source, cluster_id=cluster_id)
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
        if external_source is None:
            startup.recover(cluster_id, root, references, server=True)
        else:
            startup.recover(cluster_id, root, references, server=True, external_source=external_source)
        versions = startup._recovery_versions(references, server=True)
        require({path.name for path in startup.OUTPUT.iterdir()} == {f'{scope}.json' for scope in versions})
        if external_source is None:
            startup.recover(cluster_id, root, references, server=True, compare_only=True)
        else:
            startup.recover(
                cluster_id, root, references, server=True, compare_only=True, external_source=external_source
            )
        fd = os.open(startup.OUTPUT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    _require_current_cluster(transport, cluster_id=cluster_id)


def certificate_recovery_inputs(fingerprints: list[str]) -> tuple[str, str]:
    """Require exact original and replacement host-approved leaf fingerprints."""
    from cryptography.hazmat.primitives import hashes, serialization

    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint, native_registration

    require(
        len(fingerprints) == 4
        and len(set(fingerprints)) == 4
        and all(re.fullmatch(r'[0-9a-f]{64}', value) is not None for value in fingerprints)
    )
    leaves = (
        native_registration.read_public_leaf(native_checkpoint.PUBLIC_LEAF),
        native_registration.registration_leaf(),
    )
    certificates = [native_registration.exact_registration_leaf(pem) for pem in leaves]
    require([cert.fingerprint(hashes.SHA256()).hex() for cert in certificates] == fingerprints[2:])
    keys = [
        cert.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        for cert in certificates
    ]
    require(keys[0] != keys[1])
    return leaves


def retired_credential_response(code: int, body: dict, *, kind: str) -> bool:
    """Pinned provider rejection classes; never treat transport failure as denial."""
    errors = body.get('errors')
    if type(errors) is not list or not errors or not all(isinstance(item, str) for item in errors):
        return False
    if kind == 'certificate':
        return code == 400 and any(
            item.lower()
            in (
                'invalid certificate or no client certificate supplied',
                'no chain matching all constraints could be found for this login certificate',
            )
            for item in errors
        )
    if kind == 'token':
        return code == 403 and any(item.lower() in ('permission denied', 'invalid token') for item in errors)
    if kind == 'accessor':
        return code == 400 and any(item.lower() == 'invalid accessor' for item in errors)
    return False


def previous_token_live(ttl: object, elapsed: float) -> bool:
    """Same conservative expiry margin as the disposable negative fixture."""
    return type(ttl) is int and 15 < ttl <= 300 and 0 <= elapsed < ttl - 5


def negative_certificate_inputs(fingerprints: list[str]) -> dict[str, tuple[str, str]]:
    """Only the explicit custody overlay supplies the four matched private pairs."""
    from cryptography.hazmat.primitives import hashes, serialization

    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration

    certificate_recovery_inputs(fingerprints)
    result = {}
    keys = []
    for name, fingerprint in zip(
        ('old-checkpoint', 'old-registration', 'new-checkpoint', 'new-registration'), fingerprints, strict=True
    ):
        directory = Path('/run/kaori/negative-custody') / name
        leaf, key = directory / 'client.crt', directory / 'client.key'
        for path, mode in ((leaf, 0o644), (key, 0o600)):
            info = path.lstat()
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == mode
                and info.st_nlink == 1
                and 0 < info.st_size <= 16384
                and bool(os.statvfs(path).f_flag & os.ST_RDONLY)
            )
        cert = native_registration.exact_registration_leaf(leaf.read_text(encoding='ascii'))
        require(cert.fingerprint(hashes.SHA256()).hex() == fingerprint)
        private = serialization.load_pem_private_key(key.read_bytes(), password=None)
        public = cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        require(
            private.public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            == public
        )
        keys.append(public)
        result[name] = (str(leaf), str(key))
    require(len(set(keys)) == 4)
    return result


def negative_certificate_login(mount: str, role: str, pair: tuple[str, str]) -> tuple[int, dict]:
    """Fixed private endpoint, verified TLS, bounded JSON; no ambient auth or redirects."""
    import requests

    require((mount, role) in (('kaori-checkpoint-cert', 'checkpoint'), ('kaori-registration-cert', 'registration')))
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.post(
                'https://secret-store:8200/v1/auth/' + mount + '/login',
                json={'name': role},
                cert=pair,
                verify='/run/kaori/operator-ca.crt',
                timeout=5,
                allow_redirects=False,
                stream=True,
            ) as response:
                content = bytearray()
                for chunk in response.iter_content(chunk_size=8192):
                    content.extend(chunk)
                    require(len(content) <= 262144)
                body = json.loads(content)
                require(isinstance(body, dict) and not response.is_redirect)
                return response.status_code, body
    except (requests.RequestException, OSError, ValueError):
        raise SecretProviderError('Native recovery certificate request failed; no denial admitted.') from None


def negative_token_identity(transport, token: str, accessor: str, mount: str, policy: str) -> int:
    observed = data(transport, LOOKUP, token=token)
    ttl = observed.get('ttl')
    require(
        observed.get('accessor') == accessor
        and observed.get('path') == f'auth/{mount}/login'
        and observed.get('policies') == [policy]
        and observed.get('identity_policies') in (None, [])
        and observed.get('type') == 'service'
        and observed.get('renewable') is True
        and observed.get('creation_ttl') == 300
        and observed.get('explicit_max_ttl') == 900
        and previous_token_live(ttl, 0)
    )
    assert type(ttl) is int
    return ttl


def prove_native_role_retirement(
    transport,
    root: str,
    mount: str,
    role: str,
    policy: str,
    old_pair: tuple[str, str],
    new_pair: tuple[str, str],
    replace: Callable[[], None],
) -> None:
    """Mint a bounded witness from the original leaf, replace once, deny, then retire positive control."""
    issued: list[tuple[str, str]] = []

    def login(pair: tuple[str, str], *, denied: bool = False) -> tuple[str, str] | None:
        code, body = negative_certificate_login(mount, role, pair)
        auth = body.get('auth')
        if code == 200 and isinstance(auth, dict):
            token, accessor = auth.get('client_token'), auth.get('accessor')
            require(valid_token(token) and valid_token(accessor))
            assert isinstance(token, str) and isinstance(accessor, str)
            issued.append((token, accessor))
        if denied:
            require(retired_credential_response(code, body, kind='certificate'))
            return None
        require(code == 200 and isinstance(auth, dict) and bool(issued))
        token, accessor = issued[-1]
        negative_token_identity(transport, token, accessor, mount, policy)
        return token, accessor

    try:
        old = login(old_pair)
        require(old is not None)
        assert old is not None
        started = time.monotonic()
        ttl = negative_token_identity(transport, *old, mount, policy)
        replace()
        login(old_pair, denied=True)
        code, body = transport._request(LOOKUP, token=old[0])
        require(
            retired_credential_response(code, body, kind='token')
            and previous_token_live(ttl, time.monotonic() - started)
        )
        code, body = transport._request(
            '/v1/auth/token/lookup-accessor', method='POST', token=root, payload={'accessor': old[1]}
        )
        require(retired_credential_response(code, body, kind='accessor'))
        fresh = login(new_pair)
        require(fresh is not None and fresh[0] != old[0] and fresh[1] != old[1])
        assert fresh is not None
        login(old_pair, denied=True)
        negative_token_identity(transport, *fresh, mount, policy)
    finally:
        # Retire only tokens issued by this proof; no token/accessor is persisted or displayed.
        for token, accessor in issued:
            code, body = transport._request(LOOKUP, token=token)
            if code == 200:
                require(body.get('data', {}).get('accessor') == accessor)
                write(transport, '/v1/auth/token/revoke-accessor', token=root, payload={'accessor': accessor})
                code, body = transport._request(LOOKUP, token=token)
            require(retired_credential_response(code, body, kind='token'))
        issued.clear()


def replace_native_certificate_roles(
    transport, cluster_id: str, root: str, fingerprints: list[str], *, negative_proof: bool = False
) -> None:
    """Replace only the two existing exact leaf pins; never create a mount or policy."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.x509.oid import ExtendedKeyUsageOID

    from app.integrations.secrets_management.secrets_pki.providers.openbao import (
        bootstrap,
        native_checkpoint,
        native_registration,
    )
    from scripts.devcontainer import provision_native_startup as startup

    leaves = certificate_recovery_inputs(fingerprints)
    custody = negative_certificate_inputs(fingerprints) if negative_proof else None
    _require_current_cluster(transport, cluster_id=cluster_id)
    root_authority(transport, root)
    mounts = _read_metadata(transport, root, '/v1/sys/auth')
    require(startup.CHECKPOINT_MOUNT + '/' not in mounts and bootstrap.REGISTRATION_JWT_MOUNT + '/' not in mounts)
    rules = [('auth/token/lookup-self', ('read',)), ('auth/token/renew-self', ('update',))]
    checkpoint_rules = list(rules)
    for path, _ in startup._startup_read_scopes(server=True).values():
        checkpoint_rules.extend([(path.replace('/data/', '/metadata/'), ('read',)), (path, ('read',))])
    specs = (
        (
            native_checkpoint.MOUNT,
            native_checkpoint.ROLE,
            native_checkpoint.POLICY,
            bootstrap._policy(*checkpoint_rules),
        ),
        (
            native_registration.REGISTRATION_AUTH_MOUNT,
            native_registration.REGISTRATION_ROLE,
            native_registration.REGISTRATION_POLICY,
            bootstrap._policy(*rules),
        ),
    )
    old_keys = []
    new_keys = []
    plan = []
    for (mount, role, policy, policy_text), leaf, old_fingerprint in zip(specs, leaves, fingerprints[:2], strict=True):
        require(mounts.get(mount + '/', {}).get('type') == 'cert')
        require(bootstrap._policy_matches(data(transport, '/v1/sys/policies/acl/' + policy, token=root), policy_text))
        prefix = f'/v1/auth/{mount}'
        code, body = transport._request(prefix + '/certs', method='LIST', token=root)
        require(code == 200 and body.get('data', {}).get('keys') == [role])
        config = data(transport, prefix + '/config', token=root)
        require(config.get('disable_binding') is False)
        role_path = prefix + '/certs/' + role
        observed = data(transport, role_path, token=root)
        payload = bootstrap._native_registration_role_payload(leaf)
        payload['token_policies'] = [policy]
        require(all(observed.get(key) == value for key, value in payload.items() if key != 'certificate'))
        # Do not silently remove additional constraints or accept a CA/bundle.
        require(
            all(
                observed.get(key) in (None, [], '')
                for key in (
                    'allowed_names',
                    'allowed_common_names',
                    'allowed_dns_sans',
                    'allowed_email_sans',
                    'allowed_uri_sans',
                    'allowed_organizational_units',
                    'required_extensions',
                    'allowed_metadata_extensions',
                    'token_bound_cidrs',
                    'ocsp_ca_certificates',
                    'ocsp_servers_override',
                )
            )
            and all(
                observed.get(key) in (None, False)
                for key in (
                    'ocsp_enabled',
                    'ocsp_fail_open',
                    'ocsp_query_all_servers',
                )
            )
        )
        pem = observed.get('certificate')
        require(isinstance(pem, str) and 0 < len(pem) <= 16_384)
        old = x509.load_pem_x509_certificate(pem.encode('ascii'))
        require(
            old.public_bytes(serialization.Encoding.PEM).strip() == pem.strip().encode('ascii').replace(b'\r\n', b'\n')
            and not old.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            and list(old.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value)
            == [ExtendedKeyUsageOID.CLIENT_AUTH]
            and old.fingerprint(hashes.SHA256()).hex() == old_fingerprint
        )
        new = native_registration.exact_registration_leaf(leaf)
        for certificate, keys in ((old, old_keys), (new, new_keys)):
            keys.append(
                certificate.public_key().public_bytes(
                    serialization.Encoding.DER,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )
        plan.append((mount, role_path, payload))
    require(len(set(old_keys + new_keys)) == 4)
    require(certificate_recovery_inputs(fingerprints) == leaves)

    # Validate both roles completely before the first mutation. Existing
    # stopped-source/target writer fence is a mandatory host qualification.
    def replace_one(mount, role_path, payload):
        _require_current_cluster(transport, cluster_id=cluster_id)
        write(transport, role_path, token=root, payload=payload)
        current = data(transport, role_path, token=root)
        require(
            native_registration.same_registration_leaf(current.get('certificate', ''), payload['certificate'])
            and all(current.get(key) == value for key, value in payload.items() if key != 'certificate')
        )
        # Native service tokens issued by the previous leaf survive a role
        # update unless the exact auth-mount leases are retired.
        lease_prefix = f'auth/{mount}/'
        write(transport, '/v1/sys/leases/revoke-prefix/' + lease_prefix, token=root, payload={'sync': True})
        code, body = transport._request('/v1/sys/leases/lookup/' + lease_prefix, method='LIST', token=root)
        require(code == 404 or (code == 200 and body.get('data', {}).get('keys') == []))

    for (mount, role_path, payload), (_, role, policy, _) in zip(plan, specs, strict=True):
        if custody is None:
            replace_one(mount, role_path, payload)
        else:
            prove_native_role_retirement(
                transport,
                root,
                mount,
                role,
                policy,
                custody['old-' + role],
                custody['new-' + role],
                lambda: replace_one(mount, role_path, payload),
            )
    _require_current_cluster(transport, cluster_id=cluster_id)


# Pinned OpenBao 2.7.3 recovery endpoint: AES barrier maximum key
# length plus one Shamir share byte (verified native provider contract).
_MIN_RECOVERY_SHARE_BYTES = 16
_MAX_RECOVERY_SHARE_BYTES = 33


def _decode_recovery_share(share: str) -> bytes:
    try:
        return bytes.fromhex(share) if re.fullmatch(r'[0-9a-fA-F]+', share) else base64.b64decode(share, validate=True)
    except (ValueError, binascii.Error):
        return b''


def collect_recovery_shares(prompt: Callable[[str], str]) -> tuple[bytes, ...]:
    """Validate local input before creating an attempt; never echo secrets."""
    shares: list[bytes] = []
    while len(shares) < 3:
        share = prompt(f'Independent custodian share {len(shares) + 1}/3: ')
        raw = _decode_recovery_share(share)
        del share
        if not _MIN_RECOVERY_SHARE_BYTES <= len(raw) <= _MAX_RECOVERY_SHARE_BYTES:
            print(
                'Invalid share format or length. Enter the original recovery share again.', file=sys.stderr, flush=True
            )
            continue
        if raw in shares:
            print('That share was already entered. Use a different original share.', file=sys.stderr, flush=True)
            continue
        shares.append(raw)
        print(f'Share {len(shares)}/3 received.', flush=True)
    return tuple(shares)


def prove_quorum(
    transport,
    cluster_id: str,
    operator_token: str,
    prompt: Callable[[str], str],
    *,
    verify_identity: bool = False,
    startup_references: list[str] | None = None,
    certificate_fingerprints: list[str] | None = None,
    external_source: str | None = None,
    negative_proof: bool = False,
    prepared_shares: tuple[bytes, ...] | None = None,
    inventory_enrollment: InventoryRecoveryAdmission | None = None,
    ssh_enrollment: SSHRecoveryIntake | None = None,
    ssh_metadata: MetadataDelegation | None = None,
    issuer_recovery: IssuerRecovery | ManagedIssuerUpgradeRecovery | ManagedSSHInstallRecovery | None = None,
    ssh_evidence: SSHEvidenceDelegation | None = None,
    worker_custody: WorkerCustodyRecovery | BrokerRecovery | None = None,
    five_key_recovery: NativeFiveKeyRecovery | None = None,
) -> SSHEnrollmentReceipt | None:
    """Generate, perform the fixed admitted operation, then retire root."""
    require(startup_references is None or certificate_fingerprints is None)
    require(external_source is None or startup_references is not None)
    require(not negative_proof or certificate_fingerprints is not None)
    if five_key_recovery is not None:
        from scripts.devcontainer.native_five_key_dispatch_native import NativeFiveKeyRecovery

        require(
            type(five_key_recovery) is NativeFiveKeyRecovery
            and verify_identity
            and five_key_recovery.cluster == cluster_id
            and all(
                value is None
                for value in (
                    inventory_enrollment,
                    ssh_enrollment,
                    ssh_metadata,
                    issuer_recovery,
                    ssh_evidence,
                    worker_custody,
                    startup_references,
                    certificate_fingerprints,
                    external_source,
                )
            )
            and not negative_proof
        )
        five_key_recovery.validate()
    if worker_custody is not None:
        require(
            verify_identity
            and worker_custody.cluster == cluster_id
            and all(
                value is None
                for value in (
                    inventory_enrollment,
                    ssh_enrollment,
                    ssh_metadata,
                    issuer_recovery,
                    ssh_evidence,
                    startup_references,
                    certificate_fingerprints,
                    external_source,
                )
            )
            and not negative_proof
        )
        worker_custody.validate()
    if ssh_evidence is not None:
        require(
            verify_identity
            and ssh_evidence.cluster == cluster_id
            and inventory_enrollment is None
            and ssh_enrollment is None
            and ssh_metadata is None
            and issuer_recovery is None
            and startup_references is None
            and certificate_fingerprints is None
        )
        ssh_evidence.validate()
    if issuer_recovery is not None:
        require(
            verify_identity
            and issuer_recovery.cluster == cluster_id
            and inventory_enrollment is None
            and ssh_enrollment is None
            and ssh_metadata is None
            and startup_references is None
            and certificate_fingerprints is None
        )
        issuer_recovery.validate()
    if ssh_metadata is not None:
        require(
            verify_identity
            and ssh_enrollment is None
            and inventory_enrollment is None
            and startup_references is None
            and certificate_fingerprints is None
            and ssh_metadata.expected.cluster_id == cluster_id
        )
    if ssh_enrollment is not None:
        require(
            verify_identity
            and inventory_enrollment is None
            and startup_references is None
            and certificate_fingerprints is None
            and ssh_enrollment.cluster == cluster_id
        )
        ssh_enrollment.validate()
    if inventory_enrollment is not None:
        require(
            verify_identity
            and startup_references is None
            and certificate_fingerprints is None
            and inventory_enrollment.cluster == cluster_id
        )
        inventory_enrollment.validate()
    if startup_references is not None:
        require(verify_identity)
        if external_source is None:
            startup_recovery_preflight(startup_references)
        else:
            startup_recovery_preflight(startup_references, external_source=external_source, cluster_id=cluster_id)
    if certificate_fingerprints is not None:
        require(verify_identity)
        certificate_recovery_inputs(certificate_fingerprints)
        if negative_proof:
            negative_certificate_inputs(certificate_fingerprints)
    _require_current_cluster(transport, cluster_id=cluster_id)
    idle = verify_operator_boundary(transport, operator_token)
    import secrets
    import string

    shares = collect_recovery_shares(prompt) if prepared_shares is None else prepared_shares
    require(
        len(shares) == 3
        and len(set(shares)) == 3
        and all(
            isinstance(share, bytes) and _MIN_RECOVERY_SHARE_BYTES <= len(share) <= _MAX_RECOVERY_SHARE_BYTES
            for share in shares
        )
    )
    otp = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(idle['otp_length']))
    print('Verifying independent recovery with OpenBao...', flush=True)
    if five_key_recovery is not None:
        five_key_recovery.validate()
    started = data(transport, ATTEMPT, token=operator_token, method='POST', payload={'otp': otp})
    nonce = started.get('nonce')
    require(isinstance(nonce, str) and str(UUID(nonce)) == nonce)
    generated = None
    ssh_receipt = None
    try:
        require(
            started.get('started') is True
            and started.get('complete') is False
            and started.get('progress') == 0
            and started.get('required') == 3
            and started.get('otp_length') == len(otp)
        )
        for index, raw in enumerate(shares, start=1):
            _require_current_cluster(transport, cluster_id=cluster_id)
            if five_key_recovery is not None:
                five_key_recovery.validate()
            result = data(
                transport, UPDATE, token=operator_token, method='POST', payload={'key': raw.hex(), 'nonce': nonce}
            )
            del raw
            require(
                result.get('nonce') == nonce
                and result.get('required') == 3
                and result.get('progress') == index
                and result.get('complete') is (index == 3)
            )
            if index < 3:
                require(not result.get('encoded_token'))
            else:
                generated = decode_native_token(result['encoded_token'], otp)
        print('Recovery quorum received. Verifying authority and retiring the temporary credential.', flush=True)
        require(generated is not None)
        root_authority(transport, generated)
        if verify_identity:
            verify_enrolled_identity(transport, cluster_id, generated)
        if startup_references is not None:
            if external_source is None:
                recover_startup_material(transport, cluster_id, generated, startup_references)
            else:
                recover_startup_material(
                    transport, cluster_id, generated, startup_references, external_source=external_source
                )
        if certificate_fingerprints is not None:
            replace_native_certificate_roles(
                transport,
                cluster_id,
                generated,
                certificate_fingerprints,
                **({'negative_proof': True} if negative_proof else {}),
            )
        if inventory_enrollment is not None:
            inventory_enrollment.enroll(transport, generated)
        if ssh_enrollment is not None:
            ssh_receipt = ssh_enrollment.enroll(transport, generated)
        if ssh_metadata is not None:
            ssh_metadata.enroll(transport, generated)
        if issuer_recovery is not None:
            issuer_recovery.enroll(transport, generated)
        if ssh_evidence is not None:
            ssh_evidence.enroll(transport, generated)
        if worker_custody is not None:
            worker_custody.enroll(transport, generated)
        if five_key_recovery is not None:
            five_key_recovery.enroll(transport, generated)
        retiring = generated
        generated = None
        revoke(transport, retiring)
        del retiring
        require_idle(transport, operator_token)
        _require_current_cluster(transport, cluster_id=cluster_id)
    finally:
        del shares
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
    return ssh_receipt


def hidden(prompt: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter('error', GetPassWarning)
        return getpass(prompt)


def confirm_recovery_input(expected: str, message: str) -> None:
    """Retry local confirmation only; never echo or log mistaken secret input."""
    print(message, flush=True)
    while hidden(f'Type {expected} to continue (input hidden): ') != expected:
        print(
            'Confirmation did not match. Enter the exact confirmation text, not a recovery share.',
            file=sys.stderr,
            flush=True,
        )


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
    require(
        valid_token(root)
        and re.fullmatch(r'[!-~]{32,64}', password) is not None
        and password == confirmation
        and root != password
    )
    return root, password


def installer_recovery_handoff(stream: TextIO, target: str, cluster_id: str) -> tuple[tuple[bytes, ...], str]:
    """Exact single-attempt quorum proof; no private terminal or root credential."""
    require(not stream.isatty() and stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode))
    try:
        frame = stream.buffer.read(512)
        require(len(frame) < 512)
        fields = frame.decode('ascii', errors='strict').split('\n')
    except (OSError, UnicodeError, ValueError):
        require(False)
        raise AssertionError from None
    require(len(fields) == 7 and fields[-1] == '' and fields[:2] == [target, cluster_id])
    shares = tuple(_decode_recovery_share(share) for share in fields[2:5])
    password = fields[5]
    require(
        len(set(shares)) == 3
        and all(_MIN_RECOVERY_SHARE_BYTES <= len(share) <= _MAX_RECOVERY_SHARE_BYTES for share in shares)
        and re.fullmatch(r'[!-~]{32,64}', password) is not None
    )
    return shares, password


def _refuse_installer_prompt(_message: str) -> str:
    raise SecretProviderError('Unexpected private input in protected installer proof.')


def _local_ssh_recovery_enabled() -> bool:
    return os.getenv('KAORI_LOCAL_SSH_RECOVERY') == '1' and os.getenv('KAORI_NATIVE_SSH_RECOVERY') == '1'


def recovery_target(server: str, local: str, action: str, *, local_ssh: bool = False) -> str | None:
    """Keep local installer custody separate from server and recovery actions."""
    if action == 'verify-install-recovery-stdin':
        return local if not server and re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', local) else None
    if local:
        if (
            not server
            and re.fullmatch(r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}', local)
            and (
                action in {'enroll-installer-stdin', 'verify-install-recovery', _INVENTORY_RECOVERY_ACTION}
                or (action in (_SSH_RECOVERY_ACTION, _SSH_METADATA_ACTION) and local_ssh)
                or (
                    action == _SSH_EVIDENCE_ACTION
                    and local_ssh
                    and os.getenv('KAORI_LOCAL_SSH_EVIDENCE_RECOVERY') == '1'
                )
                or (
                    action in _ISSUER_ACTIONS
                    and action != _MANAGED_SSH_INSTALL_ACTION
                    and os.getenv('KAORI_LOCAL_ISSUER_RECOVERY') == '1'
                )
                or (
                    action == _MANAGED_SSH_INSTALL_ACTION
                    and os.getenv('KAORI_LOCAL_ISSUER_RECOVERY') == '1'
                    and os.getenv('KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY') == '1'
                    and local_ssh
                )
            )
        ):
            return local
        return None
    if action in (_SSH_METADATA_ACTION, _SSH_EVIDENCE_ACTION) or action in _ISSUER_ACTIONS:
        return None
    if re.fullmatch(r'kaori-app-[a-z0-9]+(?:-[a-z0-9]+)*', server):
        if action in (_INVENTORY_RECOVERY_ACTION, _SSH_RECOVERY_ACTION) and not server.startswith('kaori-app-uat-'):
            return None
        return server
    return None


def main() -> None:
    stage = 'recovery command validation'
    try:
        require(len(sys.argv) in (3, 4, 7, 8, 9))
        action, cluster_id = sys.argv[1:3]
        requested_action = action
        pipe_proof = action == 'verify-install-recovery-stdin'
        install_proof = pipe_proof or action == 'verify-install-recovery'
        if install_proof:
            action = 'verify-recovery'
        require(action in ('enroll', 'enroll-installer-stdin', 'verify', *_QUORUM_ACTIONS))
        require(
            len(sys.argv)
            == (
                9
                if action == 'recover-external-startup'
                else 8
                if action == 'recover-startup'
                else 7
                if action in ('recover-certificates', 'recover-certificates-negative')
                else 4
                if action in (_SSH_METADATA_ACTION, _SSH_EVIDENCE_ACTION)
                else 3
            )
        )
        external_source = sys.argv[3] if action == 'recover-external-startup' else None
        require(
            external_source is None
            or (
                re.fullmatch(r'[0-9a-f]{40}', external_source) is not None
                and os.getenv('APP_BUILD_SHA') == external_source
            )
        )
        references = (
            sys.argv[4:] if external_source is not None else sys.argv[3:] if action == 'recover-startup' else None
        )
        negative_proof = action == 'recover-certificates-negative'
        fingerprints = sys.argv[3:] if action in ('recover-certificates', 'recover-certificates-negative') else None
        require(str(UUID(cluster_id)) == cluster_id)
        installer = action == 'enroll-installer-stdin'
        stage = 'private terminal or installer pipe validation'
        if installer or pipe_proof:
            require(stat.S_ISFIFO(os.fstat(sys.stdin.fileno()).st_mode))
        else:
            require(sys.stdin.isatty() and sys.stdout.isatty())
        stage = 'isolated recovery environment validation'
        local_target = os.getenv('KAORI_LOCAL_RECOVERY_TARGET', '')
        target = recovery_target(
            os.getenv('KAORI_SERVER_NATIVE_TARGET', ''),
            local_target,
            requested_action,
            local_ssh=_local_ssh_recovery_enabled(),
        )
        require(
            os.getenv('APP_ENV') == 'production'
            and target is not None
            and os.getenv(OpenBaoClient.allowed_origins_env) == 'https://secret-store:8200'
            and os.getenv(OpenBaoClient.ca_bundle_env) == '/run/kaori/operator-ca.crt'
            and not any(
                os.getenv(key)
                for key in (
                    'BAO_TOKEN',
                    'VAULT_TOKEN',
                    'DATABASE_URL',
                    'KAORI_DB_MIGRATION_URL',
                    'BAO_PG_CONNECTION_URL',
                    'ADMIN_PASSWORD',
                    'REDIS_PASSWORD',
                )
            )
        )
        assert target is not None
        if install_proof:
            require(bool(local_target) or target.startswith('kaori-app-uat-') or target == 'kaori-app-cloud')
            print(f'Installation recovery verification: {target.removeprefix("kaori-app-uat-")}', flush=True)
        elif not installer:
            confirm_recovery_input(target, 'Confirm the application instance for this recovery operation.')
        stage = 'trusted provider transport setup'
        transport = KV2HTTPTransport(
            endpoint='https://secret-store:8200',
            policy=KV2TransportPolicy(
                provider_label=OpenBaoClient.provider_label,
                allowed_origins_env=OpenBaoClient.allowed_origins_env,
                ca_bundle_env=OpenBaoClient.ca_bundle_env,
            ),
        )
        if installer:
            stage = 'private installer input validation'
            initial_root, password = installer_handoff(sys.stdin, target)
            stage = 'independent operator enrollment'
            try:
                enroll(transport, cluster_id, initial_root, password)
            finally:
                del initial_root, password
            if os.getenv('KAORI_TECHNICAL_OUTPUT') == '0':
                print('Recovery operator configured. Recovery verification required before retiring initial authority.')
            else:
                print('NATIVE_OPERATOR_ENROLLMENT=PASS; root retirement not admitted')
            return
        prepared_shares = None
        pipe_password = None
        if pipe_proof:
            stage = 'private installer quorum input validation'
            prepared_shares, pipe_password = installer_recovery_handoff(sys.stdin, target, cluster_id)
        stage = 'provider identity and recovery input verification'
        _require_current_cluster(transport, cluster_id=cluster_id)
        enrollment = inventory_recovery_admission(target, cluster_id) if action == _INVENTORY_RECOVERY_ACTION else None
        ssh_enrollment = ssh_recovery_admission(target, cluster_id) if action == _SSH_RECOVERY_ACTION else None
        ssh_metadata = None
        if action == _SSH_METADATA_ACTION:
            from scripts.ssh_metadata_delegation import from_verified_receipt

            require(
                bool(local_target) and os.geteuid() == 1000 and os.getenv('KAORI_LOCAL_SSH_METADATA_RECOVERY') == '1'
            )
            ssh_metadata = from_verified_receipt(cluster_id, sys.argv[3])
        ssh_evidence = None
        if action == _SSH_EVIDENCE_ACTION:
            from scripts.ssh_evidence_delegation import read_intake as read_evidence_intake

            require(
                bool(local_target) and os.geteuid() == 1000 and os.getenv('KAORI_LOCAL_SSH_EVIDENCE_RECOVERY') == '1'
            )
            ssh_evidence = read_evidence_intake(cluster_id, sys.argv[3])
        issuer_recovery = None
        if action in _ISSUER_ACTIONS:
            from scripts.issuer_native_recovery import read_intake

            require(bool(local_target) and os.geteuid() == 1000)
            if action == _MANAGED_SSH_INSTALL_ACTION:
                if os.getenv('KAORI_LOCAL_MANAGED_SSH_COMBINED_INSTALL') == '1':
                    from scripts.managed_ssh_combined_install_recovery import read_intake as read_managed_ssh_install
                else:
                    from scripts.managed_ssh_evidence_install_recovery import read_intake as read_managed_ssh_install

                issuer_recovery = read_managed_ssh_install(
                    target,
                    os.getenv('KAORI_MANAGED_ISSUER_SOURCE_SHA', ''),
                    os.getenv('KAORI_NATIVE_RECOVERY_IMAGE', ''),
                    cluster_id,
                )
            elif action == _MANAGED_ISSUER_INSTALL_ACTION:
                issuer_recovery = read_intake(
                    'managed-install',
                    cluster_id,
                    project=target,
                    source=os.getenv('KAORI_MANAGED_ISSUER_SOURCE_SHA', ''),
                )
            else:
                issuer_recovery = read_intake('inspect' if action == _ISSUER_INSPECTION_ACTION else 'sign', cluster_id)
        ssh_receipt = None

        if references is not None:
            if external_source is None:
                startup_recovery_preflight(references)
            else:
                startup_recovery_preflight(references, external_source=external_source, cluster_id=cluster_id)
        if fingerprints is not None:
            certificate_recovery_inputs(fingerprints)
            if negative_proof:
                negative_certificate_inputs(fingerprints)
        # Collect and validate input before scoped login or provider mutation.
        if action in _QUORUM_ACTIONS and not pipe_proof:
            stage = 'independent recovery confirmation'
            confirmation = (
                'REPLACE' if fingerprints is not None else 'RECOVER' if references is not None else 'REHEARSE'
            )
            message = 'Prepare three distinct original recovery shares. Do not enter them until prompted for share 1/3.'
            if enrollment is not None:
                reference, _key = enrollment.validate()
                confirm_recovery_input(
                    'ENROLL-WRITER',
                    f'Enroll only the approved writer for connection {reference.connection_id}, '
                    f'inventory {reference.fingerprint}. Do not publish or run. {message}',
                )
            elif ssh_enrollment is not None:
                preview = ssh_enrollment.validate()
                confirm_recovery_input(
                    'ENROLL-SSH', f'Enroll only SSH record {preview.scope.record_id}; no host access. {message}'
                )
            elif ssh_metadata is not None:
                confirm_recovery_input('READ-SSH-METADATA', 'Delegate metadata only, never key material. ' + message)
            elif ssh_evidence is not None:
                ssh_evidence.validate()
                confirm_recovery_input(
                    'PUBLISH-SSH-EVIDENCE',
                    'Delegate two exact five-minute proof credentials for the verified SSH version. No key change or host access. '
                    + message,
                )
            elif issuer_recovery is not None:
                issuer_recovery.validate()
                if issuer_recovery.mode == 'managed-ssh-metadata-install':
                    confirm_recovery_input(
                        'INSTALL-MANAGED-SSH ' + issuer_recovery.plan_fingerprint(),
                        'Install the isolated metadata collector and two existing-enrollment public evidence identities; refresh metadata automatically. No material read, signing, grant, trust, or execution. '
                        + message,
                    )
                elif issuer_recovery.mode == 'managed-ssh-install':
                    confirm_recovery_input(
                        'INSTALL-MANAGED-SSH ' + issuer_recovery.plan_fingerprint(),
                        'Install only two exact existing-enrollment public evidence roles; no material read, signing, grant, trust, or execution. '
                        + message,
                    )
                elif issuer_recovery.mode == 'managed-install':
                    confirm_recovery_input(
                        'INSTALL-MANAGED-ISSUER ' + issuer_recovery.plan_fingerprint(),
                        'Install only three exact existing-key workload identities; no signing, grant, key rotation or execution. '
                        + message,
                    )
                elif issuer_recovery.mode == 'inspect':
                    confirm_recovery_input(
                        'INSPECT-ISSUER',
                        'Prepare two bounded read-only inspection tokens for the exact current signed issuer. '
                        + message,
                    )
                else:
                    confirm_recovery_input(
                        'SIGN-ISSUER ' + issuer_recovery.bundle['possession']['challenge_sha256'],
                        'Sign only the exact committed possession statement with the existing key. ' + message,
                    )
            elif install_proof:
                print(message, flush=True)
            else:
                confirm_recovery_input(confirmation, message)
            stage = 'private recovery share input'
            prepared_shares = collect_recovery_shares(hidden)
        stage = 'independent operator authentication'
        if action == 'enroll':
            password = hidden('Independent OpenBao operator password: ')
            require(password == hidden('Confirm independent operator password: '))
            enroll(transport, cluster_id, hidden('Transient initial root: '), password)
            print('NATIVE_OPERATOR_ENROLLMENT=PASS; root retirement not admitted')
            return
        if pipe_proof:
            assert pipe_password is not None
            try:
                token = operator_login(transport, pipe_password)
            finally:
                del pipe_password
        elif install_proof and local_target:
            token = install_operator_login(transport)
        else:
            password = hidden('OpenBao recovery operator password (not KAORI login or signer passphrase): ')
            token = operator_login(transport, password)
            del password
        try:
            stage = 'independent recovery access verification'
            verify_operator_boundary(transport, token)
            if action in _QUORUM_ACTIONS:
                stage = 'three-share recovery proof'
                require(prepared_shares is not None)
                ssh_receipt = prove_quorum(
                    transport,
                    cluster_id,
                    token,
                    _refuse_installer_prompt if pipe_proof else hidden,
                    prepared_shares=prepared_shares,
                    verify_identity=action != 'rehearse',
                    startup_references=references,
                    certificate_fingerprints=fingerprints,
                    **({'external_source': external_source} if external_source is not None else {}),
                    **({'negative_proof': True} if negative_proof else {}),
                    **({'inventory_enrollment': enrollment} if enrollment is not None else {}),
                    **({'ssh_enrollment': ssh_enrollment} if ssh_enrollment is not None else {}),
                    **({'ssh_metadata': ssh_metadata} if ssh_metadata is not None else {}),
                    **({'issuer_recovery': issuer_recovery} if issuer_recovery is not None else {}),
                    **({'ssh_evidence': ssh_evidence} if ssh_evidence is not None else {}),
                )
        except BaseException:
            if ssh_evidence is not None:
                ssh_evidence.retire(transport)
            raise
        finally:
            try:
                revoke(transport, token)
            except BaseException:
                if ssh_evidence is not None:
                    ssh_evidence.retire(transport)
                raise
        if ssh_enrollment is not None:
            require(ssh_receipt is not None)
            ssh_enrollment.write_recovery_readback(ssh_receipt)
        if ssh_metadata is not None:
            ssh_metadata.write_handoff()
        if ssh_evidence is not None:
            try:
                ssh_evidence.write_handoff()
            except BaseException:
                ssh_evidence.retire(transport)
                raise
            print('NATIVE_SSH_EVIDENCE_DELEGATION=PASS; temporary recovery authority retired; no publication.')
            return
        if issuer_recovery is not None:
            issuer_recovery.present(transport)
            return
        if install_proof and os.getenv('KAORI_TECHNICAL_OUTPUT') == '0':
            print('Recovery verification completed.')
            return
        print(
            {
                'verify': 'NATIVE_OPERATOR_LOGIN=PASS',
                'rehearse': 'NATIVE_OPERATOR_REHEARSAL=PASS',
                'verify-recovery': 'NATIVE_RECOVERY_IDENTITY=PASS; metadata only',
                _INVENTORY_RECOVERY_ACTION: 'NATIVE_RECOVERY_INVENTORY_ENROLLMENT=PASS; tokens retired; no publish',
                _SSH_RECOVERY_ACTION: 'NATIVE_RECOVERY_SSH_ENROLLMENT=PASS; temporary authority retired; no SSH',
                _SSH_METADATA_ACTION: 'NATIVE_SSH_METADATA_DELEGATION=PASS; no credential data access',
                'recover-startup': 'NATIVE_INDEPENDENT_STARTUP_RECOVERY=PASS; five exact envelopes; tokens retired',
                'recover-external-startup': 'NATIVE_EXTERNAL_STARTUP_RECOVERY=PASS; five exact envelopes; tokens retired',
                'recover-certificates': 'NATIVE_CERTIFICATE_REPLACEMENT=PASS; login qualification pending',
                'recover-certificates-negative': 'NATIVE_RESTORED_CREDENTIAL_NEGATIVE_PROOF=PASS 2/2; proof tokens retired',
            }[action]
        )
    except InvalidOperatorPassword:
        raise SystemExit(
            'ABORT: OpenBao recovery password rejected (no authority issued). '
            'Preserve target and independent custody. No automatic retry.'
        ) from None
    except RecoveryStageError as exc:
        raise SystemExit(
            f'ABORT: native recovery incomplete at {exc}. Preserve target and independent custody. No automatic retry.'
        ) from None
    except (Exception, KeyboardInterrupt):
        raise SystemExit(
            f'ABORT: native recovery incomplete at {stage}. Preserve target and independent custody. No automatic retry.'
        ) from None


if __name__ == '__main__':
    main()
