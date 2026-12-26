"""Prepare deployment receipt bytes for an independent OpenBao operator.

Default mode holds no signing key. Only the offline deployment-admin mode
reads protected host custody. Isolated installer publication consumes public
bytes only, using the existing deployment pin and exact readback.
"""

from __future__ import annotations

import argparse
import fcntl
import hmac
import json
import os
import re
import secrets
import stat
import sys
from collections.abc import Callable
from contextlib import redirect_stdout
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import (
    ProviderCredentialVersionSelector,
    canonical_statement,
    verify_statement,
)
from app.secrets_pki import issuer_authority
from app.secrets_pki.issuer_authority import _DEPLOYMENT_SCHEMA, _deployment_fields, _utc_time, inspect_signed_authority

_LIMIT = 16384


def _bounded(path: Path, size: int) -> bytes:
    if not path.is_file():
        raise ValueError('Not a regular input.')
    with path.open('rb') as src:
        data = src.read(size + 1)
    if not 0 < len(data) <= size:
        raise ValueError('Input size is not qualified.')
    return data


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError('Duplicate JSON field.')
        result[name] = value
    return result


def _prepare(data: bytes, now: datetime) -> tuple[dict[str, object], datetime, datetime]:
    payload = json.loads(data, object_pairs_hook=_unique_object)
    if type(payload) is not dict or payload.get('schema') != _DEPLOYMENT_SCHEMA or payload.get('state') != 'active':
        raise ValueError('Not a deployment payload.')
    scope = payload.get('scope')
    if type(scope) is not dict:
        raise ValueError('Missing scope.')
    selector = CredentialIssuerScope(**scope)
    if selector.provider_key != 'openbao' or _deployment_fields(payload, selector) is None:
        raise ValueError('Invalid exact scope.')
    owner, checker = payload.get('source_owner_id'), payload.get('checker_id')
    if type(owner) is not int or type(checker) is not int or min(owner, checker) <= 0 or owner == checker:
        raise ValueError('Owner and checker must be distinct.')
    issued = _utc_time(payload.get('issued_at'))
    expires = _utc_time(payload.get('expires_at'))
    if issued is None or expires is None or not issued <= now < expires or expires - issued > timedelta(hours=24):
        raise ValueError('Receipt is not current or exceeds 24 hours.')
    return payload, issued, expires


def prepare_approved_deployment_evidence(connection_id: int) -> bytes:
    """Canonical public signing input from a current approved review and verified installer proxy."""
    from app.extensions.db import db
    from app.infrastructure_automation import issuer_setup_review as review
    from app.integrations.secrets_management.secrets_pki.providers.openbao.native_checkpoint import (
        read_local_deployment_issuer,
    )
    from app.models.integration import IntegrationInstance
    from app.secrets_pki.issuer_web import _native_setup_deployment

    def approved(scope, *, now):
        connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True)
        if not review.local_connection(connection):
            raise ValueError('Not the qualified local automation connection.')
        event = review._latest(connection_id, scope)
        record = (event.metadata_json or {}) if event is not None else {}
        if (
            event is None
            or event.action != review._ACTIONS['approved']
            or event.actor_user_id != record.get('reviewer_id')
            or review.next_review_status(record, now=now, actors_eligible=review._participants_current(record))
            != 'approved'
        ):
            raise ValueError('Current independent issuer approval required.')
        return event.id, record

    selected = _native_setup_deployment()
    if selected is None:
        raise ValueError('Installed native issuer scope required.')
    scope, endpoint, cluster_id = selected
    event_id, _ = approved(scope, now=datetime.now(UTC))
    observed = read_local_deployment_issuer(cluster_id)
    now = datetime.now(UTC)
    if (
        observed.binding.endpoint != endpoint
        or observed.binding.cluster_id != cluster_id
        or not timedelta(0) <= now - observed.observed_at <= timedelta(seconds=30)
    ):
        raise ValueError('Issuer observation differs from the approved target.')
    # Re-read current scope and review after provider I/O. Runtime independently
    # verifies the signed scope, participants and receipt before any use.
    if _native_setup_deployment() != selected:
        raise ValueError('Installed native issuer scope changed.')
    latest_id, current = approved(scope, now=now)
    if latest_id != event_id:
        raise ValueError('Issuer approval changed.')
    expires = min(datetime.fromisoformat(current['expires_at']), now + timedelta(hours=24))
    raw = canonical_statement(
        {
            'schema': _DEPLOYMENT_SCHEMA,
            'state': 'active',
            'scope': asdict(scope),
            'transit': asdict(observed.binding),
            'key_sha256': observed.binding.key_sha256,
            'source_owner_id': current['requester_id'],
            'checker_id': current['reviewer_id'],
            'issued_at': now.isoformat(),
            'expires_at': expires.isoformat(),
        }
    )
    _prepare(raw, now)
    return raw


def sign_deployment_evidence(data: bytes, signing_key: Path, expected_pin: str, *, now: datetime) -> bytes:
    """Deployment-admin publisher only. Refuse a key that differs from already staged trust."""
    if not 0 < len(data) <= _LIMIT or re.fullmatch(r'[a-f0-9]{64}', expected_pin) is None:
        raise ValueError('Invalid publisher input.')
    payload, issued, expires = _prepare(data, now)
    statement = canonical_statement(payload)
    if statement != data:
        raise ValueError('Publisher requires canonical approved bytes.')
    fd = os.open(signing_key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or not 0 < info.st_size <= 4096
        ):
            raise ValueError('Signing custody is not protected.')
        raw = source.read(4097)
        if len(raw) != info.st_size:
            raise ValueError('Signing custody changed.')
    key = load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError('Deployment signing key is not Ed25519.')
    public_key = key.public_key()
    public_bytes = public_key.public_bytes_raw()
    if (
        not hmac.compare_digest(public_bytes.hex(), expected_pin)
        or sha256(public_bytes).hexdigest() == payload['key_sha256']
    ):
        raise ValueError('Deployment signer does not match independent trust.')
    signature = key.sign(statement)
    if not verify_statement(
        statement,
        issued_at=issued,
        expires_at=expires,
        signature=signature,
        verification_key=public_key,
        now=now,
    ):
        raise ValueError('Signed deployment evidence could not be verified.')
    return canonical_statement({'payload': payload, 'signature': signature.hex()})


def _read_public_install_file(directory_fd: int, name: str, limit: int) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o022
            or not 0 < info.st_size <= limit
        ):
            raise ValueError('Deployment authority file is not qualified.')
        data = source.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError('Deployment authority file changed.')
    return data


def _write_once_public_receipt(
    directory_fd: int, name: str, signed: bytes, verify_context: Callable[[], None]
) -> bytes:
    try:
        previous = _read_public_install_file(directory_fd, name, _LIMIT)
    except FileNotFoundError:
        previous = None
    if previous is None:
        staging = '.issuer-receipt-' + secrets.token_hex(16)
        fd = os.open(
            staging,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o400,
            dir_fd=directory_fd,
        )
        try:
            with os.fdopen(fd, 'wb') as dest:
                dest.write(signed)
                dest.flush()
                os.fchmod(dest.fileno(), 0o444)
                os.fsync(dest.fileno())
            verify_context()
            try:
                os.link(staging, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
                os.fsync(directory_fd)
            except FileExistsError:
                pass  # Re-read below; never replace a concurrent publication.
        finally:
            os.unlink(staging, dir_fd=directory_fd)
    return _read_public_install_file(directory_fd, name, _LIMIT)


def _renew_expired_deployment_receipt(
    directory_fd: int,
    name: str,
    previous: bytes,
    signed: bytes,
    payload: dict[str, object],
    pin: bytes,
    now: datetime,
    verify_context: Callable[[], None],
) -> bytes:
    """Replace only authentic, expired evidence for the same unchanged authority.

    The caller holds the installer directory lock. The historical receipt is
    durable before the atomic current-file replacement; the runtime still
    reads only the existing exact deployment filename.
    """
    try:
        historical = json.loads(previous)
        old_issued = _utc_time(historical['payload']['issued_at'])
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ValueError('Existing issuer receipt is not qualified.') from exc
    if old_issued is None or old_issued > now:
        raise ValueError('Existing issuer receipt is not qualified.')
    old = inspect_signed_authority(previous, pin, schema=_DEPLOYMENT_SCHEMA, now=old_issued)
    new_issued = _utc_time(payload.get('issued_at'))
    if old is None or new_issued is None or old[2] > now or new_issued < old[2]:
        raise ValueError('Only an authentic expired issuer receipt may be renewed.')
    # This is renewal, not rotation: exactly the same deployment, Transit key,
    # owner and independent checker. The existing producer requires a new
    # current independent approval before it generates the signed statement.
    old_identity = {key: value for key, value in old[0].items() if key not in ('issued_at', 'expires_at')}
    new_identity = {key: value for key, value in payload.items() if key not in ('issued_at', 'expires_at')}
    if canonical_statement(old_identity) != canonical_statement(new_identity):
        raise ValueError('Issuer authority changed; preserve existing evidence.')

    def verify_previous() -> None:
        verify_context()
        if _read_public_install_file(directory_fd, name, _LIMIT) != previous:
            raise ValueError('Existing issuer receipt changed during renewal.')

    archive = f'.expired-{name}-{sha256(previous).hexdigest()}'
    if _write_once_public_receipt(directory_fd, archive, previous, verify_previous) != previous:
        raise ValueError('Historical issuer receipt differs; preserve existing evidence.')
    os.fsync(directory_fd)
    staging = '.issuer-receipt-' + secrets.token_hex(16)
    fd = os.open(
        staging,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o400,
        dir_fd=directory_fd,
    )
    try:
        with os.fdopen(fd, 'wb') as dest:
            dest.write(signed)
            dest.flush()
            os.fchmod(dest.fileno(), 0o444)
            os.fsync(dest.fileno())
        verify_previous()
        if _read_public_install_file(directory_fd, archive, _LIMIT) != previous:
            raise ValueError('Historical issuer receipt changed during renewal.')
        os.replace(staging, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    finally:
        try:
            os.unlink(staging, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
    return _read_public_install_file(directory_fd, name, _LIMIT)


def install_signed_deployment_evidence(signed: bytes, approved: bytes, directory: Path, *, now: datetime) -> str:
    """Installer-only first publication or exact expired-receipt renewal."""
    import fcntl

    payload, _, _ = _prepare(approved, now)
    if canonical_statement(payload) != approved:
        raise ValueError('Installation requires the exact approved statement.')
    ref = payload['scope']['deployment_ref']
    if re.fullmatch(r'[a-f0-9]{64}', ref) is None:
        raise ValueError('Invalid deployment reference.')
    name = f'deployment-{ref}.json'
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError('Deployment authority directory is not qualified.')
        fcntl.flock(directory_fd, fcntl.LOCK_EX)
        pin = _read_public_install_file(directory_fd, 'root.pub', 66)
        verified = inspect_signed_authority(signed, pin, schema=_DEPLOYMENT_SCHEMA, now=now)
        if verified is None or signed.strip() != signed or canonical_statement(verified[0]) != approved:
            raise ValueError('Signed deployment evidence does not match current approved bytes.')

        def verify_context() -> None:
            if _read_public_install_file(directory_fd, 'root.pub', 66) != pin:
                raise ValueError('Issuer pin changed before receipt installation.')

        try:
            previous = _read_public_install_file(directory_fd, name, _LIMIT)
        except FileNotFoundError:
            previous = None
        if previous is None or previous == signed:
            actual = _write_once_public_receipt(directory_fd, name, signed, verify_context)
        else:
            actual = _renew_expired_deployment_receipt(
                directory_fd,
                name,
                previous,
                signed,
                payload,
                pin,
                now,
                verify_context,
            )
        if (
            actual != signed
            or _read_public_install_file(directory_fd, 'root.pub', 66) != pin
            or inspect_signed_authority(actual, pin, schema=_DEPLOYMENT_SCHEMA, now=now) != verified
        ):
            raise ValueError('Installed issuer receipt differs; preserve existing evidence.')
        return verified[3]
    finally:
        os.close(directory_fd)


def install_openbao_credential_evidence(
    directory: Path,
    *,
    selector: ProviderCredentialVersionSelector,
    deployment: issuer_authority.DeploymentAuthority,
    verification_key: Ed25519PublicKey,
    payload: bytes,
    independent_signature: bytes,
    issued_at: datetime,
    expires_at: datetime,
    now: datetime,
) -> str:
    """Installer-only first publication or qualified append; old files are never replaced."""
    from app.secrets_pki.credential_evidence_publication import finalize_openbao_credential_evidence

    if os.geteuid() != 0:
        raise ValueError('The isolated installer must own authority files.')

    def finalize() -> tuple[str, bytes] | None:
        return finalize_openbao_credential_evidence(
            selector,
            deployment=deployment,
            verification_key=verification_key,
            payload=payload,
            independent_signature=independent_signature,
            issued_at=issued_at,
            expires_at=expires_at,
            now=now,
        )

    return _install_current_credential_artifact(
        directory,
        selector=selector,
        deployment=deployment,
        verification_key=verification_key,
        finalize=finalize,
        clock=lambda: now,
    )


def install_credential_evidence_with_validator(
    directory: Path,
    *,
    selector: ProviderCredentialVersionSelector,
    deployment: issuer_authority.DeploymentAuthority,
    verification_key: Ed25519PublicKey,
    issuer_evidence_ref: str,
    payload: bytes,
    independent_signature: bytes,
    issued_at: datetime,
    expires_at: datetime,
    clock: Callable[[], datetime],
    live_validator: Callable[[], tuple[str, bytes] | None],
) -> str:
    """Isolated installer: verify independently signed bytes and require live exact DB validation.

    The trusted operator bridges the current canonical workspace validator to
    the network-disconnected root installer. The application never gains a
    writable authority mount; the installer never receives database credentials.
    """
    from app.secrets_pki.credential_evidence_publication import assemble_credential_evidence

    def finalize() -> tuple[str, bytes] | None:
        try:
            value = json.loads(payload)
            if canonical_statement(value) != payload or value.get('issuer_evidence_ref') != issuer_evidence_ref:
                return None
            signature = bytes.fromhex(value['issuer_signature'])
            expected = assemble_credential_evidence(
                selector,
                deployment=deployment,
                issuer_evidence_ref=issuer_evidence_ref,
                verification_key=verification_key,
                issuer_signature=signature,
                independent_signature=independent_signature,
                issued_at=issued_at,
                expires_at=expires_at,
                now=clock(),
            )
            if expected is None or canonical_statement(json.loads(expected[1])['payload']) != payload:
                return None
            return expected if live_validator() == expected else None
        except (ValueError, KeyError, TypeError, RecursionError):
            return None

    return _install_current_credential_artifact(
        directory,
        selector=selector,
        deployment=deployment,
        verification_key=verification_key,
        finalize=finalize,
        clock=clock,
    )


def _install_current_credential_artifact(
    directory: Path,
    *,
    selector: ProviderCredentialVersionSelector,
    deployment: issuer_authority.DeploymentAuthority,
    verification_key: Ed25519PublicKey,
    finalize: Callable[[], tuple[str, bytes] | None],
    clock: Callable[[], datetime],
) -> str:
    if os.geteuid() != 0:
        raise ValueError('The isolated installer must own authority files.')
    artifact = finalize()
    if artifact is None:
        raise ValueError('Signed credential evidence is unavailable or unqualified.')
    name, signed = artifact
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError('Issuer authority directory is not qualified.')
        # Serialize the entire append/retry transaction across independent installer
        # processes. The application continues to see only its read-only mount.
        fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pin = _read_public_install_file(directory_fd, 'root.pub', 66)
        prefix = issuer_authority.credential_evidence_name(selector).removesuffix('.json')

        def verify_context() -> None:
            deployment_name = f'deployment-{deployment.scope.deployment_ref}.json'
            current_pin = _read_public_install_file(directory_fd, 'root.pub', 66)
            deployed = _read_public_install_file(directory_fd, deployment_name, _LIMIT)
            if (
                current_pin != pin
                or not hmac.compare_digest(sha256(deployed.strip()).hexdigest(), deployment.evidence_ref)
                or inspect_signed_authority(
                    signed,
                    pin,
                    schema='kaori.secrets.typed_credential_evidence.v1',
                    now=clock(),
                )
                is None
                or finalize() != artifact
            ):
                raise ValueError('Issuer authority changed during credential evidence installation.')
            receipt = inspect_signed_authority(signed, pin, schema=issuer_authority._CREDENTIAL_SCHEMA, now=clock())
            if receipt is None:
                raise ValueError('Credential evidence expired during installation.')
            payload, issued, _, ref = receipt
            names = []
            with os.scandir(directory_fd) as entries:
                for index, entry in enumerate(entries):
                    if index >= 8192:
                        raise ValueError('Credential history exceeds the qualified directory bound.')
                    if entry.name.startswith(prefix):
                        names.append(entry.name)
                        if len(names) > issuer_authority._MAX_CREDENTIAL_GENERATIONS:
                            raise ValueError('Credential history exceeds the qualified generation bound.')
            history = issuer_authority.inspect_credential_evidence_history(
                selector,
                deployment=deployment,
                issuer_evidence_ref=payload['issuer_evidence_ref'],
                verification_key=verification_key,
                now=clock(),
                names=tuple(names),
                read=lambda path: _read_public_install_file(directory_fd, path, _LIMIT),
                pin=pin,
            )
            if (
                history is None
                or issuer_authority.credential_publication_name(selector, history, issued_at=issued, evidence_ref=ref)
                != name
            ):
                raise ValueError('Credential evidence append history differs; preserve existing evidence.')

        verify_context()
        actual = _write_once_public_receipt(directory_fd, name, signed, verify_context)
        verify_context()
        if actual != signed:
            raise ValueError('Existing credential evidence differs; preserve existing evidence.')
        return sha256(actual).hexdigest()
    finally:
        os.close(directory_fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('payload', type=Path, nargs='?', help='Completed unsigned deployment payload JSON')
    parser.add_argument(
        '--prepare-approved',
        type=int,
        metavar='CONNECTION',
        help='Read a current approval and verified metadata inside the installer checkpoint job',
    )
    parser.add_argument('--root-pin', type=Path, help='Independently approved root.pub (public hex only)')
    parser.add_argument('--signing-key', type=Path, help='Protected host-side deployment custody; never an app mount')
    parser.add_argument('--install-signed', type=Path, help='Signed envelope to stage on the installer authority mount')
    parser.add_argument('--signature', type=Path, help='Independent Ed25519 signature (hex only)')
    options = parser.parse_args()
    if options.prepare_approved is not None:
        if not 0 < options.prepare_approved < 10**9 or any(
            getattr(options, name) is not None
            for name in ('payload', 'root_pin', 'signing_key', 'install_signed', 'signature')
        ):
            parser.error('--prepare-approved requires only a qualified connection ID')
        if os.getenv('KAORI_ISSUER_RECEIPT_PREPARATION') != '1' or os.getenv('APP_ENV') != 'development':
            parser.error('--prepare-approved requires the isolated native issuer installer job')
        try:
            with redirect_stdout(sys.stderr):
                from run import app

                with app.app_context():
                    result = prepare_approved_deployment_evidence(options.prepare_approved)
        except Exception:
            print('Current issuer approval or verified provider metadata unavailable.', file=sys.stderr)
            return 1
        sys.stdout.buffer.write(result)
        return 0
    if options.payload is None:
        parser.error('supply a deployment payload')
    if options.install_signed is not None:
        if any(value is not None for value in (options.signing_key, options.root_pin, options.signature)):
            parser.error('--install-signed uses only the existing pin on the deployment authority mount')
    elif options.signing_key is not None:
        if options.root_pin is None or options.signature is not None:
            parser.error('--signing-key requires --root-pin and cannot be combined with --signature')
    elif (options.root_pin is None) != (options.signature is None):
        parser.error('--root-pin and --signature must be supplied together')
    try:
        now = datetime.now(UTC)
        data = _bounded(options.payload, _LIMIT)
        payload, issued, expires = _prepare(data, now)
        statement = canonical_statement(payload)
        if options.install_signed is not None:
            if os.geteuid() != 0:
                raise ValueError('The isolated deployment installer must own the authority files.')
            evidence_id = install_signed_deployment_evidence(
                _bounded(options.install_signed, _LIMIT),
                data,
                Path('/run/kaori/issuer-authority'),
                now=now,
            )
            result = f'ISSUER_RECEIPT_INSTALLED={evidence_id}'.encode('ascii')
        elif options.signing_key is not None and options.root_pin is not None:
            pin = _bounded(options.root_pin, 66).decode('ascii').strip()
            result = sign_deployment_evidence(data, options.signing_key, pin, now=now)
        elif options.root_pin is None or options.signature is None:
            result = statement
        else:
            pin = _bounded(options.root_pin, 66).decode('ascii').strip()
            signature = _bounded(options.signature, 130).decode('ascii').strip()
            if re.fullmatch(r'[a-f0-9]{64}', pin) is None or re.fullmatch(r'[a-f0-9]{128}', signature) is None:
                raise ValueError('Pin or signature encoding is invalid.')
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin))
            if sha256(key.public_bytes_raw()).hexdigest() == payload.get('key_sha256') or not verify_statement(
                statement,
                issued_at=issued,
                expires_at=expires,
                signature=bytes.fromhex(signature),
                verification_key=key,
                now=now,
            ):
                raise ValueError('Independent signature is invalid.')
            result = canonical_statement({'payload': payload, 'signature': signature})
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        print('Issuer receipt preparation denied; no output was written.', file=sys.stderr)
        return 1
    sys.stdout.buffer.write(result)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
