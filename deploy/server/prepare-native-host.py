"""Fresh-only native qualification host preparation; no service activation."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIGEST = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}')
PROJECT = re.compile(r'kaori-app-[a-z0-9]+(?:-[a-z0-9]+)*')
HOSTNAME = re.compile(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?')


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def run(*args: str) -> str:
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    require(result.returncode == 0, f'Failed protected preflight: {args[0]} {args[1]}')
    return result.stdout.strip()


def local_docker() -> None:
    require(os.geteuid() == 0, 'Dedicated qualification host administrator required')
    require(not any(os.environ.get(k) for k in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY')),
            'Ambient Docker endpoint override is not admitted')
    require(run('docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}') ==
            'unix:///var/run/docker.sock', 'Local rootful Docker context required')
    options = run('docker', 'info', '--format', '{{json .SecurityOptions}}')
    require('rootless' not in options and 'userns' not in options, 'Unqualified UID mapping')
    run('docker', 'compose', 'version')


def canonical(path: Path) -> None:
    require(path.is_absolute() and path.resolve() == path, 'Noncanonical or symlink path')
    for parent in path.parents:
        if parent.exists():
            info = parent.stat()
            require(info.st_uid == 0 and not (info.st_mode & 0o022),
                    'Unsafe host parent ownership or permissions')


def source_file(path: Path, private: bool = False) -> bytes:
    canonical(path)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1 and
            not (info.st_mode & (0o077 if private else 0o022)) and 0 < info.st_size <= 1048576,
            'Unqualified approved TLS input')
    return path.read_bytes()


def verify_tls(directory: Path, hostname: str) -> dict[str, bytes]:
    files = {name: source_file(directory / name, private=name == 'server.key')
             for name in ('server.crt', 'server.key', 'ca.crt')}
    cert, key, ca = (str(directory / n) for n in ('server.crt', 'server.key', 'ca.crt'))
    san = run('openssl', 'x509', '-in', cert, '-noout', '-ext', 'subjectAltName')
    require(f'DNS:{hostname}' in [item.strip() for item in san.splitlines()[-1].split(',')],
            'Required exact TLS DNS SAN absent')
    run('openssl', 'verify', '-purpose', 'sslserver', '-verify_hostname', hostname, '-CAfile', ca, cert)
    run('openssl', 'x509', '-in', cert, '-noout', '-checkend', '86400')
    require(run('openssl', 'x509', '-in', cert, '-pubkey', '-noout') ==
            run('openssl', 'pkey', '-in', key, '-passin', 'pass:', '-pubout'), 'TLS key mismatch')
    return files


def verify_client_tls(directory: Path) -> dict[str, bytes]:
    files = {name: source_file(directory / name, private=name == 'client.key')
             for name in ('client.crt', 'client.key', 'ca.crt')}
    cert, key, ca = (str(directory / n) for n in ('client.crt', 'client.key', 'ca.crt'))
    run('openssl', 'verify', '-purpose', 'sslclient', '-CAfile', ca, cert)
    run('openssl', 'x509', '-in', cert, '-noout', '-checkend', '86400')
    require(run('openssl', 'x509', '-in', cert, '-pubkey', '-noout') ==
            run('openssl', 'pkey', '-in', key, '-passin', 'pass:', '-pubout'), 'Client TLS key mismatch')
    return files


def image_user(image: str, user: str | None = None) -> tuple[int, int]:
    # Inspect the actual pinned local image. No pulls, network or mounted data.
    prefix = ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none',
              '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true']
    if user is not None:
        prefix += ['--user', user]
    uid = int(run(*prefix, '--entrypoint', 'id', image, '-u'))
    gid = int(run(*prefix, '--entrypoint', 'id', image, '-g'))
    require(uid > 0 and gid > 0, 'Runtime image must use a non-root service identity')
    return uid, gid


def directory(path: Path, mode: int = 0o700, owner: tuple[int, int] = (0, 0)) -> None:
    path.mkdir(mode=mode, exist_ok=False)
    os.chown(path, *owner)
    path.chmod(mode)


def write(path: Path, content: str | bytes, owner: tuple[int, int] = (0, 0),
          mode: int = 0o600) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as handle:
        os.fchown(handle.fileno(), *owner)
        os.fchmod(handle.fileno(), mode)
        handle.write(content.encode() if isinstance(content, str) else content)
        handle.flush()
        os.fsync(handle.fileno())


def env_text(values: dict[str, str]) -> str:
    require(all(re.fullmatch(r'[A-Z][A-Z0-9_]*', key) and
                not re.search(r'[\r\n\x00\x27\x22\x60\x24\\]', value)
                for key, value in values.items()), 'Unsafe generated configuration value')
    return ''.join(f'{key}={value}\n' for key, value in values.items())


def app_config(hostname: str, admin_email: str) -> str:
    replacements = {
        'KAORI_PUBLIC_BASE_URL': f'https://{hostname}',
        'TRUSTED_HOSTS': f'{hostname},localhost',
        'REPORT_STORAGE_BACKEND': 'local',
        'REPORT_S3_BUCKET': '',
        'ADMIN_EMAIL': admin_email,
    }
    source = (ROOT / 'deploy/env/app.env.example').read_text()
    for key, value in replacements.items():
        source, count = re.subn(rf'^{key}=.*$', lambda _: f'{key}={value}', source, flags=re.M)
        require(count == 1, 'Existing app template changed; review before preparation')
    # Pin Archive independently instead of relying on legacy Report fallback.
    source += '\nARCHIVE_STORAGE_BACKEND=local\nARCHIVE_S3_BUCKET=\n'
    return source


def selectors() -> str:
    source = (ROOT / 'deploy/env/native-startup.env.example').read_text()
    for prefix in ('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE', 'REDIS'):
        source, count = re.subn(rf'^{prefix}_OPENBAO_VERSION=$', f'{prefix}_OPENBAO_VERSION=1',
                                source, flags=re.M)
        require(count == 1, 'Native selector template changed')
    return source


CHECKPOINT_FILES = (
    'kaori.dump', 'openbao.dump', 'instance.tar', 'source-project', 'source-sha', 'app-image',
    'provider-image', 'postgres-image', 'redis-image', 'cluster-id', 'startup-versions',
    'app-config.sha256', 'checkpoint-format',
)


STORAGE_READERS = {
    'report': ('web.secret-id', 'maintenance-worker.secret-id', 'reports-worker.secret-id'),
    'archive': ('web.secret-id', 'maintenance-worker.secret-id'),
}


def storage_recovery_custody(custody: Path, checkpoint: Path, application: str) -> dict[str, dict[str, bytes]]:
    """Validate original independent reader identity custody before any target write."""
    lines = application.splitlines()
    expected = {'app.env', 'postgres-runtime.input', 'redis.env'}
    active = []
    for domain in STORAGE_READERS:
        prefix = domain.upper()
        enabled = lines.count(f'KAORI_{prefix}_NATIVE_ACTIVE=true') == 1
        require(enabled == (lines.count(f'{prefix}_STORAGE_BACKEND=s3') == 1),
                'Unadmitted storage profile in recovery')
        if enabled:
            active.append(domain)
            expected.add(domain + '-active')
    require(set(p.name for p in custody.iterdir()) == expected, 'Unexpected independent custody file set')
    result: dict[str, dict[str, bytes]] = {}
    public_identities: set[str] = set()
    for domain in active:
        readers = custody / (domain + '-active')
        canonical(readers)
        info = readers.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700,
                'Private independent storage reader custody required')
        names = set(p.name for p in readers.iterdir())
        required = set(STORAGE_READERS[domain])
        require(names in (required, required | {'s3-ca.crt'}), 'Unexpected storage custody file set')
        action = 'active-authority' if domain == 'report' else 'archive-active-authority'
        raw = run(sys.executable, str(ROOT / 'deploy/server/report-candidate-settings.py'),
                  action, str(custody / 'app.env'), str(readers), str(readers / 's3-ca.crt'), '0')
        authority = json.loads(raw)
        require(authority.get('cluster_id') == source_file(checkpoint / 'cluster-id', private=True).decode().strip(),
                'Storage reader custody cluster differs from checkpoint')
        digests = set(authority['readers'].values())
        require(not public_identities.intersection(digests), 'Cross-domain storage signing identity reuse')
        public_identities.update(digests)
        materials = {name: source_file(readers / name, private=name != 's3-ca.crt') for name in names}
        materials['intent.json'] = (raw + '\n').encode()
        result[domain] = materials
    return result


def recovery_inputs(args: argparse.Namespace) -> tuple[str, str, str, str]:
    """Read independent custody before creating target roots. No provider writes."""
    checkpoint = Path(args.checkpoint)
    custody = Path(args.custody_dir)
    for directory_path in (checkpoint, custody):
        canonical(directory_path)
        info = directory_path.stat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and
                stat.S_IMODE(info.st_mode) == 0o700, 'Private checkpoint/custody directory required')
    require(set(p.name for p in checkpoint.iterdir()) == set(CHECKPOINT_FILES) | {'SHA256SUMS'},
            'Unexpected checkpoint file set')
    hashes = []
    for name in CHECKPOINT_FILES:
        path = checkpoint / name
        canonical(path)
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1 and
                stat.S_IMODE(info.st_mode) == 0o600 and info.st_size > 0, 'Unqualified checkpoint file')
        with path.open('rb') as handle:
            digest = hashlib.file_digest(handle, 'sha256').hexdigest()
        hashes.append(f'{digest}  {name}\n')
    manifest = ''.join(hashes).encode()
    require(source_file(checkpoint / 'SHA256SUMS', private=True) == manifest, 'Checkpoint checksum mismatch')
    expected = {
        'checkpoint-format': 'native-server-v1', 'source-sha': args.source,
        'app-image': args.image, 'provider-image': args.provider_image,
        'postgres-image': args.postgres_image, 'redis-image': args.redis_image,
    }
    for name, value in expected.items():
        require(source_file(checkpoint / name, private=True).decode() == value + '\n',
                'Exact recovery image/source contract required')
    source_project = source_file(checkpoint / 'source-project', private=True).decode().strip()
    require(PROJECT.fullmatch(source_project) is not None and source_project != args.target,
            'Independent target required')
    # Existing recovery adapter admits only the five virgin version-1 selectors.
    references = ''.join(f'{scope}_OPENBAO_VERSION=1\n' for scope in
                         ('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE', 'REDIS'))
    require(source_file(checkpoint / 'startup-versions', private=True).decode() == references,
            'Recovery selector profile is not admitted')
    application = source_file(custody / 'app.env', private=True)
    require(hashlib.sha256(application).hexdigest() + '\n' ==
            source_file(checkpoint / 'app-config.sha256', private=True).decode(),
            'Original application configuration fingerprint differs')
    require(application.decode().splitlines().count(f'KAORI_PUBLIC_BASE_URL=https://{args.hostname}') == 1
            and application.decode().splitlines().count(f'ADMIN_EMAIL={args.admin_email}') == 1,
            'Recovery hostname/admin metadata must match original configuration')
    def root(name: str, key: str) -> str:
        value = source_file(custody / name, private=True).decode()
        match = re.fullmatch(rf'{key}=([A-Za-z0-9_-]{{32,256}})\n', value)
        require(match is not None, 'Independent root format is unqualified')
        assert match is not None
        return match.group(1)
    runtime = root('postgres-runtime.input', 'KAORI_RUNTIME_PASSWORD')
    redis = root('redis.env', 'REDIS_PASSWORD')
    require(runtime != redis, 'Independent roots must differ')
    return application.decode(), runtime, redis, hashlib.sha256(manifest).hexdigest()


def prepare(args: argparse.Namespace) -> None:
    require(PROJECT.fullmatch(args.target) is not None and len(args.target) <= 48,
            'Distinct target namespace required')
    require(HOSTNAME.fullmatch(args.hostname) is not None and '.' in args.hostname and
            '..' not in args.hostname and not any(x in args.hostname for x in ('example.com', 'change-me')),
            'Approved non-placeholder HTTPS hostname required')
    require(re.fullmatch(r'[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', args.admin_email)
            is not None and not args.admin_email.endswith('@example.com'), 'Approved administrator email required')
    require(re.fullmatch(r'[0-9a-f]{40}', args.source) is not None and
            re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?', args.release) is not None,
            'Exact source and release required')
    require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(), 'Private terminal required')
    local_docker()
    require(run('git', '-C', str(ROOT), 'rev-parse', 'HEAD') == args.source and
            not run('git', '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=no'),
            'Exact clean checkout required')
    for image in (args.image, args.postgres_image, args.redis_image, args.provider_image):
        require(DIGEST.fullmatch(image) is not None, 'Immutable local digest required')
        run('docker', 'image', 'inspect', '--format', '{{.Id}}', image)
    require(run('docker', 'image', 'inspect', '--format',
                '{{index .Config.Labels "org.opencontainers.image.revision"}}', args.image)
            == args.source, 'Application image revision mismatch')
    created = run('docker', 'image', 'inspect', '--format', '{{.Created}}', args.image)
    app_owner = image_user(args.image)
    postgres_owner = image_user(args.postgres_image, 'postgres')
    redis_owner = image_user(args.redis_image, 'redis')
    # Explicit named provider identity must exist in the reviewed image.
    bao_owner = image_user(args.provider_image, 'openbao')
    tls = Path(args.tls_dir)
    pg_tls = verify_tls(tls / 'postgres', 'postgres')
    bao_tls = verify_tls(tls / 'openbao', 'secret-store')
    proxy_tls = {scope: verify_client_tls(tls / scope) for scope in ('registration', 'checkpoint')}
    require(proxy_tls['registration']['client.crt'] != proxy_tls['checkpoint']['client.crt']
            and proxy_tls['registration']['client.key'] != proxy_tls['checkpoint']['client.key'],
            'Independent registration and checkpoint identities required')
    cfg = Path('/etc/kaori/targets') / args.target
    state = Path('/var/lib/kaori/targets') / args.target
    release_root = Path('/opt/kaori/targets') / args.target
    for root in (cfg, state, release_root):
        canonical(root)
        require(root.parent.is_dir(), 'Approved host target parent directory must already exist')
        require(not os.path.lexists(root), 'Existing or partially prepared target; never overwrite')
    require(not run('docker', 'ps', '-aq', '--filter', f'label=com.docker.compose.project={args.target}'),
            'Target containers already exist')
    volumes = set(run('docker', 'volume', 'ls', '--format', '{{.Name}}').splitlines())
    networks = set(run('docker', 'network', 'ls', '--format', '{{.Name}}').splitlines())
    require(not volumes.intersection({args.target + suffix for suffix in
            ('-instance', '-postgres-data', '-redis-data')}) and args.target not in networks,
            'Target volume or network already exists')
    recovering = bool(args.checkpoint or args.custody_dir)
    require(not recovering or bool(args.checkpoint and args.custody_dir),
            'Recovery requires both checkpoint and independent custody')
    recovery_hash = ''
    storage_materials: dict[str, dict[str, bytes]] = {}
    if recovering:
        application, runtime, redis, recovery_hash = recovery_inputs(args)
        storage_materials = storage_recovery_custody(Path(args.custody_dir), Path(args.checkpoint), application)
    else:
        application = app_config(args.hostname, args.admin_email)
        runtime, redis = (secrets.token_hex(32) for _ in range(2))
    native = selectors()
    require(input(f'Confirm virgin isolated target {args.target}: ') == args.target, 'Target not confirmed')
    # Exclusive roots reserve the target. Any failure leaves partial state for
    # review, never automatic deletion, regeneration or overwrite.
    directory(cfg)
    directory(state)
    directory(release_root, 0o755)
    directory(state / 'deploy-state')
    write(state / 'deploy-state/host-prepare-pending', args.source + '\n')
    directory(state / 'backups')
    directory(state / 'native-startup', owner=app_owner)
    directory(state / 'secret-store-audit', owner=bao_owner)
    directory(cfg / 'redis')
    directory(cfg / 'trust', 0o755)
    directory(cfg / 'postgres-tls')
    directory(cfg / 'secret-store', owner=bao_owner)
    directory(cfg / 'secret-store/tls', owner=bao_owner)
    admin, migration, storage = (secrets.token_hex(32) for _ in range(3))
    require(len({admin, migration, runtime, redis, storage}) == 5, 'Independent root generation failed')
    write(cfg / 'postgres-admin.env', env_text({'POSTGRES_PASSWORD': admin}))
    write(cfg / 'postgres-migrate.env', env_text({
        'KAORI_DB_MIGRATION_URL': f'postgresql://kaori_migrator:{migration}@postgres:5432/kaori'}))
    write(cfg / 'postgres-runtime.input', env_text({'KAORI_RUNTIME_PASSWORD': runtime}), app_owner)
    write(cfg / 'redis.env', env_text({'REDIS_PASSWORD': redis}), app_owner)
    write(cfg / 'redis/users.acl', 'user default on #' + hashlib.sha256(redis.encode()).hexdigest() +
          ' ~* &* +@all\n', redis_owner)
    write(cfg / 'secret-store.env', env_text({'BAO_PG_CONNECTION_URL':
          f'postgresql://kaori_secret_store:{storage}@postgres:5432/kaori_secret_store'
          '?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem'}))
    for name, content in pg_tls.items():
        write(cfg / 'postgres-tls' / name, content, postgres_owner, 0o600 if name == 'server.key' else 0o644)
    # Initdb runs as postgres; bind source parent must be traversable by its UID.
    os.chown(cfg / 'postgres-tls', *postgres_owner)
    for name, content in bao_tls.items():
        write(cfg / 'secret-store/tls' / name, content, bao_owner, 0o600 if name == 'server.key' else 0o644)
    directory(cfg / 'proxy-identities')
    for scope, material in proxy_tls.items():
        directory(cfg / 'proxy-identities' / scope, owner=bao_owner)
        for name in ('client.crt', 'client.key'):
            write(cfg / 'proxy-identities' / scope / name, material[name], bao_owner,
                  0o600 if name == 'client.key' else 0o644)
        write(cfg / 'proxy-identities' / scope / 'ca.crt', bao_tls['ca.crt'], bao_owner, 0o644)
    write(cfg / 'secret-store/tls/client-ca.crt',
          b'\n'.join(material['ca.crt'] for material in proxy_tls.values()), bao_owner, 0o644)
    write(cfg / 'secret-store/tls/postgres-ca.pem', pg_tls['ca.crt'], bao_owner, 0o644)
    write(cfg / 'trust/openbao-ca.crt', bao_tls['ca.crt'], mode=0o644)
    write(cfg / 'secret-store/openbao.hcl',
          (ROOT / 'deploy/server/secret-store/openbao.hcl.example').read_bytes(), bao_owner)
    write(cfg / 'app.env', application)
    for domain, materials in storage_materials.items():
        reader_dir = cfg / (domain + '-candidate')
        authority_dir = cfg / (domain + '-active')
        directory(reader_dir)
        directory(authority_dir, 0o755)
        for name in STORAGE_READERS[domain]:
            write(reader_dir / name, materials[name], app_owner)
        for name in ('intent.json', 's3-ca.crt'):
            if name in materials:
                write(authority_dir / name, materials[name], mode=0o644)
        # Re-prove original delivery, before starting a recovered container.
        action = 'active-verify' if domain == 'report' else 'archive-active-verify'
        run(sys.executable, str(ROOT / 'deploy/server/report-candidate-settings.py'),
            action, str(cfg / 'app.env'), str(reader_dir), str(authority_dir / 's3-ca.crt'),
            str(app_owner[0]), str(authority_dir / 'intent.json'))
    write(cfg / 'native-startup.env', native)
    values = {
        'KAORI_SERVER_SECRET_MODE': 'native-candidate',
        'KAORI_COMPOSE_PROJECT': args.target,
        'KAORI_NETWORK_NAME': args.target,
        'KAORI_INSTANCE_VOLUME': args.target + '-instance',
        'KAORI_POSTGRES_VOLUME': args.target + '-postgres-data',
        'KAORI_REDIS_VOLUME': args.target + '-redis-data',
        'KAORI_STATE_DIR': str(state / 'deploy-state'),
        'KAORI_BACKUP_DIR': str(state / 'backups'),
        'KAORI_DEPLOY_ROOT': str(release_root),
        'KAORI_TRUST_DIR': str(cfg / 'trust'),
        'KAORI_DEPLOY_ENV_FILE': str(cfg / 'deploy.env'),
        'KAORI_ACTIVE_RELEASE_ENV_FILE': str(state / 'deploy-state/release.env'),
        'KAORI_APP_ENV_FILE': str(cfg / 'app.env'),
        'KAORI_SECRETS_ENV_FILE': str(cfg / 'secrets.env'),
        'KAORI_POSTGRES_ADMIN_ENV_FILE': str(cfg / 'postgres-admin.env'),
        'KAORI_POSTGRES_MIGRATION_ENV_FILE': str(cfg / 'postgres-migrate.env'),
        'KAORI_NATIVE_DB_INPUT_FILE': str(cfg / 'postgres-runtime.input'),
        'KAORI_NATIVE_STARTUP_ENV_FILE': str(cfg / 'native-startup.env'),
        'KAORI_NATIVE_STARTUP_DIR': str(state / 'native-startup'),
        'KAORI_REDIS_ENV_FILE': str(cfg / 'redis.env'),
        'KAORI_REDIS_ACL_FILE': str(cfg / 'redis/users.acl'),
        'KAORI_SECRET_STORE_ENV_FILE': str(cfg / 'secret-store.env'),
        'KAORI_SECRET_STORE_CONFIG_DIR': str(cfg / 'secret-store'),
        'KAORI_SECRET_STORE_AUDIT_DIR': str(state / 'secret-store-audit'),
        'KAORI_NATIVE_OPERATOR_CA_FILE': str(cfg / 'trust/openbao-ca.crt'),
        'KAORI_NATIVE_POSTGRES_TLS_DIR': str(cfg / 'postgres-tls'),
        'KAORI_NATIVE_PROVIDER_USER': f'{bao_owner[0]}:{bao_owner[1]}',
        'POSTGRES_USER': 'kaori',
        'POSTGRES_DB': 'kaori',
        'KAORI_BUNDLED_FRESH_BOOTSTRAP': 'true',
        'KAORI_BUNDLED_SCHEMA_CUTOVER': 'false',
        'KAORI_POSTGRES_IMAGE': args.postgres_image,
        'KAORI_REDIS_IMAGE': args.redis_image,
        'KAORI_SECRET_STORE_IMAGE': args.provider_image,
    }
    write(cfg / 'deploy.env', env_text(values))
    write(state / 'deploy-state/candidate-release.env', env_text({
        'KAORI_IMAGE': args.image, 'APP_VERSION': args.release[1:],
        'APP_BUILD_SHA': args.source, 'APP_BUILD_DATE': created}))
    # No activation, no active release receipt. The canonical preflight will
    # independently check the generated paths and Compose model.
    write(state / 'deploy-state/host-prepared', f'{args.target} {args.source} {args.image}\n')
    if recovering:
        write(state / 'deploy-state/host-recovery-intent', recovery_hash + '\n')
    (state / 'deploy-state/host-prepare-pending').unlink()
    print('NATIVE_HOST_PREPARED=PASS; private material created; no services started')
    print(f'Target: {args.target}; retain independent recovery custody before install')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('target', 'image', 'source', 'release', 'postgres-image', 'redis-image',
                 'provider-image', 'tls-dir', 'hostname', 'admin-email'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--checkpoint')
    parser.add_argument('--custody-dir')
    try:
        prepare(parser.parse_args())
    except RuntimeError as error:
        # Only fixed require() messages and command names are emitted.
        print(f'ABORT: {error}; preserve target and inspect prerequisites.', file=sys.stderr)
        raise SystemExit(1) from None
    except (OSError, ValueError, subprocess.SubprocessError):
        # Never emit protected input or exception details.
        print('ABORT: native host preparation incomplete or unqualified; preserve target and inspect prerequisites.',
              file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
