"""Offline preflight for activating an already enrolled inventory publisher."""

from __future__ import annotations

import argparse
import fcntl
import hmac
import json
import os
import re
import stat
import sys
from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from scripts.inventory_native_enrollment import verify_completed_local_enrollment


def read_protected(root: Path, name: str, mode: int, *, size: int = 32768) -> tuple[bytes, datetime]:
    if not name or '/' in name or name in ('.', '..'):
        raise ValueError('Invalid protected receipt name.')
    fd = os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 1000
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != mode
            or not 0 < info.st_size <= size
            or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
        ):
            raise ValueError('Publisher receipt is not protected.')
        raw = stream.read(size + 1)
        if len(raw) != info.st_size:
            raise ValueError('Publisher receipt changed.')
        return raw, datetime.fromtimestamp(info.st_mtime, UTC)


def activation_inputs(
    state: Path,
    *,
    target: str,
    source: str,
    tooling: str,
    image: str,
    cluster: str,
    public_pem: str,
    now: datetime,
) -> dict:
    """Resolve exact completed enrollment only; do not start or authorize a writer."""
    if os.path.lexists(state / 'local-inventory-enrollment.pending'):
        raise ValueError('Preserve pending publisher enrollment for audit.')
    try:
        raw, _ = read_protected(state, 'local-inventory-enrollment-admission.json', 0o444)
        staged, _ = read_protected(state, 'local-inventory-enrollment-staged', 0o444, size=512)
        digest = sha256(raw).hexdigest()
        # The portable staging writer and recovery reader both use this order.
        expected_stage = f'{source} {tooling} {cluster} {image} {digest}\n'.encode('ascii')
        if not hmac.compare_digest(staged, expected_stage):
            raise ValueError()
        receipt, recorded_at = read_protected(state, f'local-inventory-enrollment-{digest}.verified', 0o600, size=512)
        reference, enrolled_key = verify_completed_local_enrollment(
            raw,
            receipt,
            target=target,
            source=source,
            original_image=image,
            cluster=cluster,
            recorded_at=recorded_at,
            now=now,
            pending=False,
        )
        if not hmac.compare_digest(public_pem.encode('ascii'), enrolled_key.encode('ascii')):
            raise ValueError()
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError('Completed enrollment, exact image and publisher public key are required.') from exc
    return {
        'schema': 'kaori.inventory.publisher.local_activation_inputs.v1',
        'target': target,
        'installed_source': source,
        'enrollment_image': image,
        'enrollment_sha256': digest,
        'scope': {'connection': reference.connection_id, 'provider_id': reference.provider_id, 'cluster': cluster},
        'publisher_public_sha256': sha256(public_pem.encode('ascii')).hexdigest(),
        'publication_authorized': False,
        'execution_authorized': False,
    }


def render_local_activation(
    verified: dict, *, expected_target: str, expected_image: str, db_version: int,
) -> dict:
    """Plan mounts for a completed enrollment, without provisioning or starting anything."""
    from scripts.devcontainer.portable_docker import PROJECT, VOLUME_KEY, private_subpath

    fields = {
        'schema', 'target', 'installed_source', 'enrollment_image', 'enrollment_sha256',
        'scope', 'publisher_public_sha256', 'publication_authorized', 'execution_authorized',
    }
    if (
        type(verified) is not dict or set(verified) != fields
        or verified.get('schema') != 'kaori.inventory.publisher.local_activation_inputs.v1'
        or not isinstance(expected_target, str) or PROJECT.fullmatch(expected_target) is None
        or not isinstance(expected_image, str) or re.fullmatch(r'sha256:[a-f0-9]{64}', expected_image) is None
        or verified['target'] != expected_target or verified['enrollment_image'] != expected_image
        or verified['publication_authorized'] is not False or verified['execution_authorized'] is not False
        or type(db_version) is not int or not 1 <= db_version <= 2_147_483_647
        or any(
            not isinstance(verified[name], str) or re.fullmatch(pattern, verified[name]) is None
            for name, pattern in (
                ('installed_source', r'[a-f0-9]{40}'),
                ('enrollment_sha256', r'[a-f0-9]{64}'),
                ('publisher_public_sha256', r'[a-f0-9]{64}'),
            )
        )
    ):
        raise ValueError('Activation plan requires qualified enrollment and exact local runtime metadata.')
    provider = verified['scope']
    if (
        type(provider) is not dict or set(provider) != {'connection', 'provider_id', 'cluster'}
        or any(type(provider[name]) is not int or not 1 <= provider[name] <= 2**63 - 1
               for name in ('connection', 'provider_id'))
        or not isinstance(provider['cluster'], str) or str(UUID(provider['cluster'])) != provider['cluster']
    ):
        raise ValueError('Activation plan requires an exact enrolled provider scope.')

    material = 'inventory-publisher/' + verified['enrollment_sha256']
    web_uid, writer_uid, socket_gid = 1000, 1201, 1201
    scope = {**provider, 'web_uid': web_uid, 'writer_uid': writer_uid}

    def volume(name: str, target: str, *, read_only: bool = True) -> dict:
        return {
            'type': 'volume', 'source': VOLUME_KEY, 'target': target, 'read_only': read_only,
            'volume': {'nocopy': True, 'subpath': private_subpath(expected_target, f'{material}/{name}')},
        }

    authority = volume('authority', '/run/kaori/inventory-publication-authority')
    socket = volume('socket', '/run/kaori/inventory-publication')
    writer = {
        'image': expected_image, 'pull_policy': 'never', 'profiles': ['local-inventory-publication'],
        'user': f'{writer_uid}:{socket_gid}', 'working_dir': '/workspace/kaori',
        'entrypoint': ['python', '-B', '-m', 'scripts.inventory_native_publish'],
        'environment': {
            'APP_ENV': 'production', 'FLASK_SKIP_DOTENV': '1', 'KAORI_CONFIG_ENV_MODE': 'process',
            'KAORI_LOCAL_INVENTORY_WRITER_TARGET': expected_target, 'DATABASE_URL_SOURCE': 'protected-file',
            'DATABASE_OPENBAO_VERSION': str(db_version),
            'DATABASE_MATERIAL_FILE': '/run/kaori/inventory-database/postgresql-runtime.json',
            'KAORI_INTERNAL_SECRET_STORE_PROVIDER': 'openbao',
            'KAORI_INTERNAL_SECRET_STORE_ENDPOINT': 'https://secret-store:8200',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
            'INTEGRATION_OPENBAO_CA_BUNDLE': '/run/kaori/inventory-provider-ca.crt',
        },
        'volumes': [
            authority, {**socket, 'read_only': False},
            volume('private/publisher.pem', '/run/kaori/inventory-publication-identity/publisher.pem'),
            volume('private/postgresql-runtime.json', '/run/kaori/inventory-database/postgresql-runtime.json'),
            volume('trust/openbao-ca.crt', '/run/kaori/inventory-provider-ca.crt'),
            volume('trust/postgres-ca.crt', '/run/kaori/postgres-ca.crt'),
        ],
        'networks': ['default'], 'read_only': True, 'tmpfs': ['/tmp:rw,noexec,nosuid,nodev,size=32m'],
        'cap_drop': ['ALL'], 'security_opt': ['no-new-privileges:true'], 'restart': 'no',
    }
    return {
        'schema': 'kaori.inventory.publisher.local_activation_plan.v1',
        'enrollment_sha256': verified['enrollment_sha256'], 'scope': scope,
        'compose': {
            'services': {
                'workspace': {'group_add': [str(socket_gid)], 'volumes': [authority, socket]},
                'native-inventory-publisher': writer,
            },
        },
        'publication_authorized': False, 'execution_authorized': False,
    }


def _require_directory(path: Path, uid: int, mode: int, *, gid: int | None = None) -> os.stat_result:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or stat.S_IMODE(info.st_mode) != mode
        or (gid is not None and info.st_gid != gid)
    ):
        raise ValueError('Publisher material directory is not protected.')
    return info


def _read_qualified_writer_sources(state: Path, key_mount: Path, db_version: int, public_sha: str) -> dict:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from sqlalchemy.engine import make_url

    from app.security.protected_startup_material import _unique_object
    from app.security.runtime_connection_contract import qualify_database_payload

    key, _ = read_protected(key_mount.parent, key_mount.name, 0o600, size=8192)
    signer = serialization.load_pem_private_key(key, password=None)
    if not isinstance(signer, rsa.RSAPrivateKey) or signer.key_size != 3072:
        raise ValueError('Publisher identity is not qualified.')
    public = signer.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    if not hmac.compare_digest(sha256(public).hexdigest(), public_sha):
        raise ValueError('Publisher identity does not match completed enrollment.')
    _require_directory(state / 'startup', 1000, 0o700)
    db, _ = read_protected(state / 'startup', 'postgresql-runtime.json', 0o600)
    envelope = json.loads(db, object_pairs_hook=_unique_object)
    if (type(envelope) is not dict or set(envelope) != {'version', 'material'}
            or type(envelope['version']) is not int or envelope['version'] != db_version):
        raise ValueError('Publisher DB envelope version does not match.')
    url = make_url(qualify_database_payload(envelope['material']))
    approved_query = {'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'}
    if (url.username, url.host, url.port or 5432, url.database) != ('kaori_runtime', 'db', 5432, 'kaori') or any(
        approved_query.get(name) != value for name, value in url.query.items()
    ):
        raise ValueError('Publisher DB envelope does not target the scoped runtime identity.')
    _require_directory(state / 'ca', 1000, 0o700)
    openbao_ca, _ = read_protected(state, 'public-ca.crt', 0o644)
    postgres_ca, _ = read_protected(state / 'ca', 'ca.crt', 0o600)
    for pem in (openbao_ca, postgres_ca):
        chain = x509.load_pem_x509_certificates(pem)
        if not chain or not all(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca for cert in chain):
            raise ValueError('Publisher trust anchor is not a CA.')
    return {'publisher.pem': key, 'postgresql-runtime.json': db,
            'openbao-ca.crt': openbao_ca, 'postgres-ca.crt': postgres_ca}


def _material_file(path: Path, payload: bytes, uid: int, gid: int, mode: int, *, verify: bool) -> None:
    flags = os.O_NOFOLLOW | os.O_NONBLOCK
    if verify:
        with os.fdopen(os.open(path, os.O_RDONLY | flags), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != uid or info.st_gid != gid
                    or stat.S_IMODE(info.st_mode) != mode or info.st_size != len(payload)
                    or not hmac.compare_digest(stream.read(len(payload) + 1), payload)):
                raise ValueError('Existing publisher material differs; preserve it for review.')
    else:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | flags, 0o600), 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fchown(stream.fileno(), uid, gid)
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())


def stage_local_material(
    source_state: Path, destination_state: Path, verified: dict, *,
    expected_target: str, expected_image: str, db_version: int, key_mount: Path,
) -> dict:
    """Create a writer-only bundle for one verified enrollment, never launch a service."""
    if os.geteuid() != 0:
        raise ValueError('Publisher bundle preparation requires the isolated installer.')
    a = _require_directory(source_state, 1000, 0o700)
    b = _require_directory(destination_state, 1000, 0o700)
    if (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
        raise ValueError('Publisher bundle must be prepared on the source installation.')
    plan = render_local_activation(verified, expected_target=expected_target, expected_image=expected_image,
                                   db_version=db_version)
    inputs = _read_qualified_writer_sources(source_state, key_mount, db_version, verified['publisher_public_sha256'])
    base = destination_state / 'inventory-publisher'
    base.mkdir(mode=0o700, exist_ok=True)
    _require_directory(base, 0, 0o700, gid=0)
    final = base / plan['enrollment_sha256']
    writer = plan['scope']['writer_uid']
    directories = {'authority': (0, 0, 0o755), 'private': (writer, writer, 0o700),
                   'trust': (0, 0, 0o755), 'socket': (writer, writer, 0o750)}
    files = {
        'authority/publisher-scope.json': (json.dumps(plan['scope'], sort_keys=True).encode('ascii') + b'\n', 0, 0, 0o644),
        **{f'private/{name}': (inputs[name], writer, writer, 0o600)
           for name in ('publisher.pem', 'postgresql-runtime.json')},
        **{f'trust/{name}': (inputs[name], 0, 0, 0o644) for name in ('openbao-ca.crt', 'postgres-ca.crt')},
    }
    lock_fd = os.open(base / '.prepare.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(lock_fd, 'rb') as lock:
        info = os.fstat(lock.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError('Publisher material lock is not protected.')
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(final):
            _require_directory(final, 0, 0o700, gid=0)
            for name, (uid, gid, mode) in directories.items():
                _require_directory(final / name, uid, mode, gid=gid)
            for name, (data, uid, gid, mode) in files.items():
                _material_file(final / name, data, uid, gid, mode, verify=True)
            return plan

        with TemporaryDirectory(prefix='.prepare-', dir=base) as temp:
            draft = Path(temp) / 'bundle'
            draft.mkdir(mode=0o700)
            for name, (uid, gid, mode) in directories.items():
                part = draft / name
                part.mkdir(mode=0o700)
                os.chown(part, uid, gid)
                part.chmod(mode)
            for name, (data, uid, gid, mode) in files.items():
                _material_file(draft / name, data, uid, gid, mode, verify=False)
            if os.path.lexists(final):
                raise ValueError('Publisher material already exists; preserve it.')
            draft.rename(final)
    return plan


def _open_lifecycle_lock(state: Path):
    """Share the installer lock; never create an alternate lock or target."""
    _require_directory(state, 1000, 0o700)
    fd = os.open(state / 'lifecycle.lock', os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, 'r+b')
    try:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 1000 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError('Publisher target lifecycle lock is not protected.')
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return stream
    except BaseException:
        stream.close()
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('target', 'source', 'tooling', 'image', 'cluster'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--plan-db-version', type=int)
    parser.add_argument('--stage-material', action='store_true')
    args = parser.parse_args()
    db_version = vars(args).pop('plan_db_version')
    stage_material = vars(args).pop('stage_material')
    if os.getuid() != (0 if stage_material else 1000) or (stage_material and db_version is None):
        raise SystemExit('Local activation preflight requires the designated private installer identity.')
    state = Path('/kaori-state') / args.target
    try:
        if not state.is_dir() or state.is_symlink() or '/' in args.target or args.target in ('.', '..'):
            raise ValueError('Invalid existing state directory.')
        pem = sys.stdin.buffer.read(1025)
        if not 0 < len(pem) <= 1024 or not pem.startswith(b'-----BEGIN PUBLIC KEY-----\n'):
            raise ValueError('Public key unavailable.')
        destination = Path('/kaori-publisher-target')
        with _open_lifecycle_lock(destination) if stage_material else nullcontext():
            result = activation_inputs(state, **vars(args), public_pem=pem.decode('ascii'), now=datetime.now(UTC))
            if stage_material:
                stage_local_material(
                    state, destination, result, expected_target=args.target,
                    expected_image=args.image, db_version=db_version,
                    key_mount=Path('/run/kaori/publisher-input/publisher.pem'),
                )
                print('PUBLISHER_MATERIAL_STAGED=PASS; no writer started or inventory published')
                return 0
            if db_version is not None:
                result = render_local_activation(
                    result, expected_target=args.target, expected_image=args.image, db_version=db_version,
                )
    except (ValueError, OSError):
        print('PUBLISHER_MATERIAL_NOT_STAGED' if stage_material else
              'PUBLISHER_ACTIVATION_PREFLIGHT=NO_MATCHING_COMPLETED_ENROLLMENT', file=sys.stderr)
        return 42
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
