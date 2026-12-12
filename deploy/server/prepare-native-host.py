"""Fresh-only native qualification host preparation; no service activation."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from urllib.parse import parse_qsl, unquote, urlsplit
from uuid import UUID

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


def require_source(source: str, message: str) -> None:
    if os.path.lexists(ROOT / 'deployment-bundle.json'):
        require(run(sys.executable, '-I', str(ROOT / 'scripts/setup/deployment_bundle.py'),
                    'verify', source) == source, message)
    else:
        require(run('git', '-C', str(ROOT), 'rev-parse', 'HEAD') == source and
                not run('git', '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=no'),
                message)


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


def read_internal_tls(
    tls: Path, external: bool, proxy_root: Path | None = None,
) -> tuple[dict[str, bytes], dict[str, bytes], dict[str, dict[str, bytes]]]:
    pg_tls = {} if external else verify_tls(tls / 'postgres', 'postgres')
    bao_tls = verify_tls(tls / 'openbao', 'secret-store')
    proxy_root = tls if proxy_root is None else proxy_root
    proxy_tls = {scope: verify_client_tls(proxy_root / scope) for scope in ('registration', 'checkpoint')}
    require(proxy_tls['registration']['client.crt'] != proxy_tls['checkpoint']['client.crt']
            and proxy_tls['registration']['client.key'] != proxy_tls['checkpoint']['client.key'],
            'Independent registration and checkpoint identities required')
    return pg_tls, bao_tls, proxy_tls


def generate_internal_tls(
    state: Path, target: str, external: bool,
) -> tuple[dict[str, bytes], dict[str, bytes], dict[str, dict[str, bytes]]]:
    # Root-only CA custody is outside all service mounts. Temporary leaf
    # inputs disappear after the same existing certificate verification.
    with tempfile.TemporaryDirectory(prefix='tls-input-', dir=state) as raw:
        tls = Path(raw)
        run('bash', str(ROOT / 'scripts/setup/internal-pki.sh'), target,
            str(state / 'internal-pki'), '-' if external else str(tls / 'postgres'),
            '-' if external else 'postgres', str(tls / 'openbao'), str(tls / 'proxy-identities'))
        return read_internal_tls(tls, external, tls / 'proxy-identities')


def require_local_port(port: int) -> None:
    require(1024 <= port <= 65535, 'Local HTTPS port must be between 1024 and 65535')
    # Docker Desktop may use a different host network from this shell.
    # Check both the local socket and existing Docker publications; Docker
    # remains the final authority and refuses conflicting binds.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(('127.0.0.1', port))
        except OSError:
            raise RuntimeError('Local HTTPS port already in use; choose another port') from None
    require(not re.search(rf':{port}->', run('docker', 'ps', '--format', '{{.Ports}}')),
            'Local HTTPS port already published; choose another port')


def generate_local_web_tls(state: Path, cfg: Path, release_root: Path, owner: tuple[int, int]) -> None:
    # Separate, short-lived signing custody; never expose a CA private key
    # to the web container or the browser. Only the public CA is exported.
    with tempfile.TemporaryDirectory(prefix='local-web-tls-', dir=state) as raw:
        tmp = Path(raw)
        ca, ca_key = tmp / 'ca.crt', tmp / 'ca.key'
        key, csr, cert = tmp / 'server.key', tmp / 'server.csr', tmp / 'server.crt'
        extensions = tmp / 'leaf.ext'
        extensions.write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n')
        run('openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '365',
            '-subj', '/CN=KAORI Local Application CA', '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0',
            '-addext', 'keyUsage=critical,keyCertSign,cRLSign', '-keyout', str(ca_key), '-out', str(ca))
        run('openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=localhost',
            '-keyout', str(key), '-out', str(csr))
        run('openssl', 'x509', '-req', '-in', str(csr), '-CA', str(ca), '-CAkey', str(ca_key),
            '-CAcreateserial', '-days', '365', '-sha256', '-extfile', str(extensions), '-out', str(cert))
        run('openssl', 'verify', '-purpose', 'sslserver', '-verify_hostname', 'localhost', '-CAfile', str(ca), str(cert))
        directory(cfg / 'local-web-tls', owner=owner)
        for path in (key, cert, ca):
            write(cfg / 'local-web-tls' / path.name, path.read_bytes(), owner)
        write(release_root / 'local-ca.crt', ca.read_bytes(), mode=0o644)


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


def _provider_env(entries: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for entry in entries:
        key, separator, value = entry.partition('=')
        require(bool(separator and key and key not in result), 'Ambiguous provider environment')
        result[key] = value
    return result


def external_provider_configuration_guard(
    container: dict, image: dict, *, target: str, provider_image: str,
    provider_user: str, config_dir: Path, audit_dir: Path, storage_url: str,
) -> dict[str, str]:
    """Inspect immutable Docker configuration without returning credential material.

    This is configuration evidence, not attribution of a live SQL session.
    The storage URL comes from independently admitted protected DBA input.
    """
    try:
        config = container['Config']
        image_config = image['Config']
        labels = config['Labels']
        state = container['State']
        require(PROJECT.fullmatch(target) is not None and len(target) <= 63
                and DIGEST.fullmatch(provider_image) is not None
                and re.fullmatch(r'[1-9][0-9]*:[1-9][0-9]*', provider_user) is not None,
                'Unqualified provider target or image')
        require(re.fullmatch(r'[0-9a-f]{64}', container['Id']) is not None
                and re.fullmatch(r'sha256:[0-9a-f]{64}', image['Id']) is not None
                and container['Image'] == image['Id'] and config['Image'] == provider_image
                and provider_image in image['RepoDigests'],
                'Provider image identity differs')
        require(labels['com.docker.compose.project'] == target
                and labels['com.docker.compose.service'] == 'secret-store'
                and not labels.get('com.docker.compose.oneoff', '').lower() == 'true'
                and state['Running'] is True and state['Restarting'] is False
                and not state.get('Paused', False),
                'Provider target or running state differs')
        require(config['User'] == provider_user and config['Cmd'] == ['server']
                and bool(image_config['Entrypoint']) and config['Entrypoint'] == image_config['Entrypoint'],
                'Provider command or execution identity differs')
        expected = _provider_env(image_config.get('Env') or [])
        require(not any(key.startswith(('BAO_PG_', 'VAULT_PG_', 'PG')) or key in (
            'BAO_LOCAL_CONFIG', 'VAULT_LOCAL_CONFIG', 'BAO_CONFIG', 'VAULT_CONFIG',
        ) for key in expected), 'Provider image has an unadmitted storage override')
        expected.update(SKIP_CHOWN='1', BAO_PG_CONNECTION_URL=storage_url + '&application_name=' + target)
        require(bool(storage_url) and _provider_env(config['Env']) == expected,
                'Provider effective environment differs from approved storage input')
        mounts = container['Mounts']
        selected = [mount for mount in mounts if mount['Destination'] == '/openbao/config'
                    or mount['Destination'].startswith('/openbao/config/')]
        require(len(selected) == 1 and selected[0]['Destination'] == '/openbao/config'
                and selected[0]['Type'] == 'bind' and selected[0]['Source'] == str(config_dir)
                and selected[0]['RW'] is False,
                'Provider configuration mount differs')
        audit = [mount for mount in mounts if mount['Destination'] == '/openbao/audit']
        require(len(audit) == 1 and audit[0]['Type'] == 'bind'
                and audit[0]['Source'] == str(audit_dir) and audit[0]['RW'] is True,
                'Provider audit mount differs')
        allowed = {'/openbao/config', '/openbao/audit', *(image_config.get('Volumes') or {})}
        require(all(mount['Destination'] in allowed and (
            mount['Destination'] in ('/openbao/config', '/openbao/audit')
            or mount['Type'] == 'volume'
        ) for mount in mounts), 'Unexpected provider mount')
        require(not container['HostConfig'].get('Privileged')
                and not container['HostConfig'].get('PortBindings')
                and set(container['NetworkSettings']['Networks']) == {target},
                'Provider network or privilege boundary differs')
        return {'target': target, 'container_id': container['Id'], 'image_id': image['Id'],
                'provider_image': provider_image}
    except (KeyError, TypeError, AttributeError, ValueError):
        raise RuntimeError('Provider effective configuration is unqualified') from None


def _provider_public_file(path: Path, *, owner: int, mode: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == owner and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == mode and 0 < info.st_size <= 1048576,
                'Unqualified provider configuration file')
        data = stream.read(1048577)
    require(0 < len(data) <= 1048576, 'Unqualified provider configuration size')
    return data


def inspect_external_provider_binding(
    *, target: str, source: str, provider_image: str, provider_user: str,
    storage_url: str, approved_ca: bytes,
) -> dict[str, str]:
    """Read-only root-host binding proof, for the future external adapter.

    Never print Docker inspect output or persist the DSN. The caller must
    first qualify the independent DBA input and hold the target lifecycle lock.
    """
    require(PROJECT.fullmatch(target) is not None and len(target) <= 63
            and re.fullmatch(r'[0-9a-f]{40}', source) is not None
            and DIGEST.fullmatch(provider_image) is not None
            and re.fullmatch(r'[1-9][0-9]*:[1-9][0-9]*', provider_user) is not None,
            'External provider authority is unqualified')
    require(storage_url.startswith('postgresql://') and
            storage_url.endswith('sslrootcert=/openbao/config/tls/postgres-ca.pem') and
            bool(approved_ca), 'Approved provider storage input is unqualified')
    require(os.geteuid() == 0 and not any(os.environ.get(key) for key in
            ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY')),
            'Local host administrator required')
    require(run('docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}') ==
            'unix:///var/run/docker.sock', 'Local rootful Docker context required')
    options = run('docker', 'info', '--format', '{{json .SecurityOptions}}')
    require('rootless' not in options and 'userns' not in options, 'Unqualified UID mapping')
    cfg = Path('/etc/kaori/targets') / target
    audit = Path('/var/lib/kaori/targets') / target / 'secret-store-audit'
    canonical(cfg)
    canonical(audit.parent)
    cfg_info = cfg.lstat()
    require(stat.S_ISDIR(cfg_info.st_mode) and cfg_info.st_uid == 0
            and stat.S_IMODE(cfg_info.st_mode) == 0o700, 'Unqualified target configuration root')
    uid = int(provider_user.partition(':')[0])
    provider = cfg / 'secret-store'
    tls = provider / 'tls'
    for path in (provider, tls):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and stat.S_IMODE(info.st_mode) == 0o700,
                'Unqualified provider configuration directory')
    require({path.name for path in provider.iterdir()} == {'openbao.hcl', 'tls'},
            'Unexpected provider configuration source')
    hcl = _provider_public_file(provider / 'openbao.hcl', owner=uid, mode=0o600)
    require(hcl == (ROOT / 'deploy/server/secret-store/openbao.hcl.example').read_bytes(),
            'Provider storage configuration differs from reviewed template')
    require({path.name for path in tls.iterdir()} == {
        'server.crt', 'server.key', 'ca.crt', 'client-ca.crt', 'postgres-ca.pem',
    }, 'Unexpected provider TLS configuration source')
    ca = _provider_public_file(tls / 'postgres-ca.pem', owner=uid, mode=0o644)
    require(ca == approved_ca, 'Provider PostgreSQL CA differs from approved trust')
    # Check exact checkout before using its configuration as authority.
    require_source(source, 'Exact clean source required for provider binding')
    ids = run('docker', 'ps', '-q', '--no-trunc',
              '--filter', f'label=com.docker.compose.project={target}',
              '--filter', 'label=com.docker.compose.service=secret-store').splitlines()
    require(len(ids) == 1 and re.fullmatch(r'[0-9a-f]{64}', ids[0]) is not None,
            'Exactly one running provider container required')
    try:
        containers = json.loads(run('docker', 'inspect', '--type', 'container', ids[0]))
        images = json.loads(run('docker', 'image', 'inspect', provider_image))
        require(len(containers) == 1 and len(images) == 1 and containers[0]['Id'] == ids[0],
                'Provider container inspection differs')
        proof = external_provider_configuration_guard(
            containers[0], images[0], target=target, provider_image=provider_image,
            provider_user=provider_user, config_dir=provider, audit_dir=audit, storage_url=storage_url,
        )
        state = containers[0]['State']
        pid, started = state['Pid'], state['StartedAt']
        require(type(pid) is int and pid > 0 and isinstance(started, str)
                and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z', started) is not None,
                'Unqualified provider process identity')
        # Read the process-visible mount, not merely its current host pathname.
        visible = Path('/proc') / str(pid) / 'root/openbao/config'
        require(_provider_public_file(visible / 'openbao.hcl', owner=uid, mode=0o600) == hcl
                and _provider_public_file(visible / 'tls/postgres-ca.pem', owner=uid, mode=0o644) == ca
                and {path.name for path in visible.iterdir()} == {'openbao.hcl', 'tls'},
                'Provider process-visible configuration differs')
        again = json.loads(run('docker', 'inspect', '--type', 'container', ids[0]))
        require(len(again) == 1 and again[0]['Id'] == ids[0]
                and again[0]['State']['Pid'] == pid and again[0]['State']['StartedAt'] == started
                and again[0]['State']['Running'] is True and not again[0]['State']['Restarting'],
                'Provider restarted during inspection')
        proof['started_at'] = started
    except (KeyError, TypeError, ValueError, OSError):
        raise RuntimeError('Provider inspection evidence is unqualified') from None
    return {**proof, 'source': source, 'config_sha256': hashlib.sha256(hcl).hexdigest(),
            'ca_sha256': hashlib.sha256(ca).hexdigest()}


def record_external_provider_binding(proof: dict[str, str], *, phase: str) -> None:
    """Create-only root-owned configuration evidence; never store secrets.

    The adapter must own the target lock and separately prove actual provider
    health/identity, fresh admission and single-writer DBA routing.
    """
    require(os.geteuid() == 0 and phase in ('pre-init', 'post-init'), 'Unqualified binding phase')
    require(set(proof) == {'target', 'container_id', 'image_id', 'provider_image', 'source',
                           'config_sha256', 'ca_sha256', 'started_at'}
            and PROJECT.fullmatch(proof['target']) is not None and len(proof['target']) <= 63
            and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z', proof['started_at']) is not None
            and DIGEST.fullmatch(proof['provider_image']) is not None
            and re.fullmatch(r'sha256:[0-9a-f]{64}', proof['image_id']) is not None
            and re.fullmatch(r'[0-9a-f]{40}', proof['source']) is not None
            and all(re.fullmatch(r'[0-9a-f]{64}', proof[key]) is not None
                    for key in ('container_id', 'config_sha256', 'ca_sha256')),
            'Unqualified provider binding evidence')
    state = Path('/var/lib/kaori/targets') / proof['target'] / 'deploy-state'
    canonical(state)
    info = state.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700,
            'Unqualified target state directory')
    if phase == 'post-init':
        pre = state / 'external-postgres-provider-pre-init.json'
        previous = json.loads(source_file(pre, private=True))
        require(previous == {'phase': 'pre-init', **proof},
                'Provider configuration or container changed across initialization')
    write(state / f'external-postgres-provider-{phase}.json',
          json.dumps({'phase': phase, **proof}, sort_keys=True) + '\n')


EXTERNAL_AUTHORITY_SCHEMA = 'kaori.postgresql.external-install-authority.v1'
EXTERNAL_RECOVERY_AUTHORITY_SCHEMA = 'kaori.postgresql.external-recovery-authority.v1'


def _unique_json(raw: bytes) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        value: dict[str, object] = {}
        for key, item in pairs:
            require(key not in value, 'Ambiguous external authority')
            value[key] = item
        return value

    require(0 < len(raw) <= 16384, 'Unqualified external authority size')
    try:
        return json.loads(raw, object_pairs_hook=unique)
    except (UnicodeError, ValueError):
        raise RuntimeError('Unqualified external authority JSON') from None


def qualify_external_preinit_authority(value: object, target: str) -> dict:
    """Validate the names-only operator handoff before root-owned persistence."""
    require(PROJECT.fullmatch(target) is not None and len(target) <= 63,
            'Unqualified external target')
    require(type(value) is dict and set(value) == {'target', 'system_identifier', 'identities'},
            'Unqualified external database authority shape')
    system_id = value['system_identifier']
    require(value['target'] == target and isinstance(system_id, str)
            and re.fullmatch(r'[1-9][0-9]{0,19}', system_id) is not None
            and int(system_id) <= 18446744073709551615,
            'External database target or cluster authority differs')
    identities = value['identities']
    require(isinstance(identities, (list, tuple)) and len(identities) == 3,
            'Three independent external identities required')
    normalized = []
    for identity in identities:
        require(isinstance(identity, (list, tuple)) and len(identity) == 5,
                'Unqualified external connection identity')
        host, port, database, user, ca = identity
        require(isinstance(host, str) and bool(re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,252}', host))
                and type(port) is int and 1 <= port <= 65535
                and all(isinstance(item, str) and 0 < len(item.encode()) <= 63
                        and all(char.isprintable() for char in item) for item in (database, user))
                and ca == '/openbao/config/tls/postgres-ca.pem',
                'Unqualified external endpoint, role or trust identity')
        normalized.append([host, port, database, user, ca])
    runtime, migrator, storage = normalized
    require(runtime[:3] == migrator[:3] and runtime[:2] == storage[:2]
            and runtime[2] != storage[2] and len({item[3] for item in normalized}) == 3,
            'External database identities are not isolated')
    return {'target': target, 'system_identifier': system_id, 'identities': normalized}


EXTERNAL_CHECKPOINT_SCHEMA = 'kaori.postgresql.external-paired-checkpoint.v1'
EXTERNAL_RESTORE_SCHEMA = 'kaori.postgresql.external-dba-restore.v1'


def qualify_external_paired_backups(backups: object, database: dict) -> dict:
    """One exact pair contract shared by source publication and restore."""
    require(type(backups) is dict and set(backups) == {'application', 'openbao'},
            'Both DBA backup artifacts required')
    for label, index in (('application', 0), ('openbao', 2)):
        backup = backups[label]
        require(type(backup) is dict and set(backup) == {'database', 'backup_id', 'sha256'}
                and backup['database'] == database['identities'][index][2]
                and isinstance(backup['backup_id'], str)
                and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', backup['backup_id'])
                and isinstance(backup['sha256'], str) and re.fullmatch(r'[0-9a-f]{64}', backup['sha256']),
                'External backup artifact binding differs')
    require(backups['application']['backup_id'] != backups['openbao']['backup_id']
            and backups['application']['sha256'] != backups['openbao']['sha256'],
            'Independent paired backup artifacts required')
    return backups


def qualify_external_recovery_lineage(
    checkpoint_raw: bytes, restore_raw: bytes, source_authority_raw: bytes,
    *, source_project: str, target: str, source: str, application_image: str,
    provider_image: str, redis_image: str, target_database: dict,
    target_ca_sha256: str, checkpoint_sha256: str,
) -> dict:
    """Validate approved, non-secret paired DBA metadata; never infer restore success.

    Only same PostgreSQL connection identities/system/CA across different
    KAORI targets are admitted by this first candidate. No DSN rewrite.
    """
    def sha(value: object) -> bool:
        return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None

    def identifier(value: object) -> bool:
        return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', value) is not None

    require(PROJECT.fullmatch(source_project) is not None and PROJECT.fullmatch(target) is not None
            and source_project != target and max(len(source_project), len(target)) <= 63
            and re.fullmatch(r'[0-9a-f]{40}', source) is not None
            and all(DIGEST.fullmatch(image) is not None for image in (application_image, provider_image, redis_image))
            and sha(checkpoint_sha256) and sha(target_ca_sha256),
            'Unqualified external recovery target or immutable release')
    require(hashlib.sha256(checkpoint_raw).hexdigest() == checkpoint_sha256,
            'External paired checkpoint digest differs')
    checkpoint, restored, original = (
        _unique_json(raw) for raw in (checkpoint_raw, restore_raw, source_authority_raw)
    )
    require(type(checkpoint) is dict and set(checkpoint) == {
        'schema', 'source_project', 'source', 'application_image', 'provider_image', 'redis_image',
        'openbao_cluster_id', 'authority_sha256', 'app_config_sha256', 'instance_sha256',
        'startup_versions', 'certificate_fingerprints', 'pair_id', 'quiescence_id', 'backups',
    }, 'Unqualified external paired checkpoint shape')
    require(checkpoint['schema'] == EXTERNAL_CHECKPOINT_SCHEMA
            and checkpoint['source_project'] == source_project and checkpoint['source'] == source
            and checkpoint['application_image'] == application_image
            and checkpoint['provider_image'] == provider_image and checkpoint['redis_image'] == redis_image
            and checkpoint['authority_sha256'] == hashlib.sha256(source_authority_raw).hexdigest()
            and all(sha(checkpoint[key]) for key in ('app_config_sha256', 'instance_sha256'))
            and identifier(checkpoint['pair_id']) and identifier(checkpoint['quiescence_id']),
            'External checkpoint provenance differs')
    cluster = checkpoint['openbao_cluster_id']
    try:
        require(isinstance(cluster, str) and str(UUID(cluster)) == cluster, 'Unqualified original cluster')
    except (ValueError, TypeError, AttributeError):
        raise RuntimeError('Unqualified original cluster') from None
    versions = checkpoint['startup_versions']
    require(type(versions) is dict and set(versions) == {
        'FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE', 'REDIS',
    } and all(type(version) is int and version == 1 for version in versions.values()),
            'External recovery requires admitted exact version-1 selectors')
    fingerprints = checkpoint['certificate_fingerprints']
    require(type(fingerprints) is list and len(fingerprints) == 2
            and all(sha(value) for value in fingerprints) and fingerprints[0] != fingerprints[1],
            'Unqualified original certificate fingerprint pair')
    require(type(original) is dict and set(original) == {
        'schema', 'target', 'system_identifier', 'identities', 'openbao_cluster_id',
        'provider_binding', 'application_image',
    } and original['schema'] == EXTERNAL_AUTHORITY_SCHEMA
            and original['openbao_cluster_id'] == cluster and original['application_image'] == application_image,
            'Unqualified original committed authority')
    original_db = qualify_external_preinit_authority({
        key: original[key] for key in ('target', 'system_identifier', 'identities')
    }, source_project)
    witness = original['provider_binding']
    require(type(witness) is dict and set(witness) == {
        'target', 'container_id', 'image_id', 'provider_image', 'source',
        'config_sha256', 'ca_sha256', 'started_at',
    } and witness['target'] == source_project and witness['source'] == source
            and witness['provider_image'] == provider_image and witness['ca_sha256'] == target_ca_sha256
            and all(sha(witness[key]) for key in ('container_id', 'config_sha256', 'ca_sha256'))
            and isinstance(witness['image_id'], str) and re.fullmatch(r'sha256:[0-9a-f]{64}', witness['image_id'])
            and isinstance(witness['started_at'], str)
            and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z', witness['started_at']),
            'Original external provider witness differs')
    target_db = qualify_external_preinit_authority(target_database, target)
    require(target_db == {**original_db, 'target': target},
            'External recovery refuses database identity remapping')
    backups = qualify_external_paired_backups(checkpoint['backups'], original_db)
    require(type(restored) is dict and set(restored) == {
        'schema', 'checkpoint_sha256', 'pair_id', 'quiescence_id', 'target_database',
        'openbao_cluster_id', 'dba_change_ref', 'source_write_fence_ref', 'restores',
    } and restored['schema'] == EXTERNAL_RESTORE_SCHEMA
            and restored['checkpoint_sha256'] == checkpoint_sha256
            and restored['pair_id'] == checkpoint['pair_id']
            and restored['quiescence_id'] == checkpoint['quiescence_id']
            and restored['openbao_cluster_id'] == cluster
            and restored['target_database'] == target_db
            and identifier(restored['dba_change_ref']) and identifier(restored['source_write_fence_ref']),
            'Unqualified independent DBA restore evidence')
    restores = restored['restores']
    require(type(restores) is dict and set(restores) == set(backups),
            'Both independent restore operations required')
    for label, backup in backups.items():
        item = restores[label]
        require(type(item) is dict and set(item) == {'backup_id', 'sha256', 'database', 'restore_id'}
                and {key: item[key] for key in backup} == backup and identifier(item['restore_id']),
                'DBA restore does not match paired backup')
    require(restores['application']['restore_id'] != restores['openbao']['restore_id'],
            'Independent DBA restore operation identifiers required')
    return {
        'source_project': source_project, 'target': target, 'openbao_cluster_id': cluster,
        'checkpoint_sha256': checkpoint_sha256,
        'dba_restore_sha256': hashlib.sha256(restore_raw).hexdigest(),
        'app_config_sha256': checkpoint['app_config_sha256'], 'instance_sha256': checkpoint['instance_sha256'],
        'startup_versions': versions, 'certificate_fingerprints': fingerprints,
        'target_database': target_db,
    }


def _storage_input_identity(raw: str) -> list:
    # Host-side comparison only. The full libpq/SQLAlchemy parser and live
    # three-role admission remain authoritative inside the operator image.
    try:
        uri = urlsplit(raw)
        query = parse_qsl(uri.query, strict_parsing=True)
        require(uri.scheme == 'postgresql' and bool(uri.hostname and uri.username and uri.password)
                and not uri.fragment and len(query) == 2
                and dict(query) == {'sslmode': 'verify-full',
                                   'sslrootcert': '/openbao/config/tls/postgres-ca.pem'},
                'Unqualified provider storage URI')
        return [uri.hostname.lower(), uri.port or 5432, unquote(uri.path[1:]),
                unquote(uri.username), dict(query)['sslrootcert']]
    except (TypeError, ValueError, AttributeError):
        raise RuntimeError('Unqualified provider storage input') from None


def _external_provider_status(container_id: str, *, phase: str) -> str | None:
    require(re.fullmatch(r'[0-9a-f]{64}', container_id) is not None,
            'Unqualified provider status identity')
    result = subprocess.run(
        ['docker', 'exec', container_id, 'env', '-u', 'BAO_TOKEN', '-u', 'VAULT_TOKEN',
         'BAO_ADDR=https://secret-store:8200', 'BAO_CACERT=/openbao/config/tls/ca.crt',
         'bao', 'status', '-format=json'],
        capture_output=True, check=False, timeout=15,
    )
    require(result.returncode in (0, 2), 'Provider status unavailable')
    status = _unique_json(result.stdout)
    require(type(status) is dict and type(status.get('initialized')) is bool
            and type(status.get('sealed')) is bool, 'Unqualified provider status')
    if phase == 'pre-init':
        require(status['initialized'] is False and status['sealed'] is True
                and not status.get('cluster_id'), 'Provider is not virgin')
        return None
    require(phase == 'post-init' and result.returncode == 0 and status['initialized'] is True
            and status['sealed'] is False, 'Provider is not initialized and unsealed')
    cluster = status.get('cluster_id')
    try:
        require(isinstance(cluster, str) and str(UUID(cluster)) == cluster,
                'Unqualified provider cluster identity')
    except (ValueError, TypeError, AttributeError):
        raise RuntimeError('Unqualified provider cluster identity') from None
    return cluster


def _external_authority_state(target: str) -> tuple[Path, Path]:
    require(os.geteuid() == 0 and PROJECT.fullmatch(target) is not None and len(target) <= 63,
            'Root-owned external target authority required')
    cfg = Path('/etc/kaori/targets') / target
    state = Path('/var/lib/kaori/targets') / target / 'deploy-state'
    for path in (cfg, state):
        canonical(path)
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700,
                'Unqualified external target authority directory')
    return cfg, state


def _borrow_recovery_lock(stack: ExitStack, state: Path, fd: int) -> None:
    """Borrow the caller's existing lock; never create a lock or state file."""
    path = state / 'native-lifecycle.lock'
    canonical(path)
    handle = stack.enter_context(os.fdopen(os.dup(fd), 'rb+'))
    info, current = os.fstat(handle.fileno()), path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600 and stat.S_ISREG(current.st_mode)
            and (info.st_dev, info.st_ino) == (current.st_dev, current.st_ino),
            'Unqualified inherited recovery lifecycle lock')
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise RuntimeError('Another native recovery lifecycle action is active') from None


def _recovery_host_prepared(cfg: Path, state: Path, target: str, source: str,
                            application_image: str, provider_image: str) -> dict:
    prepared = _unique_json(source_file(state / 'external-postgres-host-prepared.json', private=True))
    require(type(prepared) is dict and set(prepared) == {
        'target', 'source', 'application_image', 'application_uid', 'provider_image', 'provider_user', 'ca_sha256',
    } and prepared['target'] == target and prepared['source'] == source
            and prepared['application_image'] == application_image and prepared['provider_image'] == provider_image
            and type(prepared['application_uid']) is int and prepared['application_uid'] > 0
            and isinstance(prepared['provider_user'], str)
            and re.fullmatch(r'[1-9][0-9]*:[1-9][0-9]*', prepared['provider_user']),
            'External recovery prepared host identity differs')
    require(source_file(state / 'host-prepared', private=True) ==
            f'{target} {source} {application_image}\n'.encode(), 'Recovery host preparation receipt differs')
    release = _provider_env(source_file(state / 'candidate-release.env', private=True).decode().splitlines())
    require(release.get('KAORI_IMAGE') == application_image and release.get('APP_BUILD_SHA') == source,
            'Recovery candidate release differs')
    ca = source_file(cfg / 'trust/postgres-ca.pem')
    require(len(ca) <= 16384 and hashlib.sha256(ca).hexdigest() == prepared['ca_sha256'],
            'Recovery prepared PostgreSQL CA differs')
    require(not any(os.path.lexists(cfg / name) for name in (
        'postgres-admin.env', 'postgres-migrate.env', 'postgres-runtime.input', 'postgres-tls',
    )), 'External recovery refuses bundled host inputs')
    return prepared


def _external_recovery_profile(cfg: Path, state: Path, target: str,
                               provider_image: str, redis_image: str) -> str:
    """Reconstruct the existing lifecycle's exact ordered profile digest."""
    paths = (cfg / 'deploy.env', cfg / 'app.env', cfg / 'native-startup.env',
             state / 'candidate-release.env')
    files = [source_file(path, private=True) for path in paths]
    env = _provider_env(files[0].decode('ascii').splitlines())
    expected = {
        'KAORI_SERVER_SECRET_MODE': 'native-candidate',
        'KAORI_POSTGRES_DEPLOYMENT_PROFILE': 'external',
        'KAORI_COMPOSE_PROJECT': target, 'KAORI_NETWORK_NAME': target,
        'KAORI_STATE_DIR': str(state), 'KAORI_DEPLOY_ENV_FILE': str(paths[0]),
        'KAORI_APP_ENV_FILE': str(paths[1]), 'KAORI_NATIVE_STARTUP_ENV_FILE': str(paths[2]),
        'KAORI_SECRET_STORE_IMAGE': provider_image, 'KAORI_REDIS_IMAGE': redis_image,
        'KAORI_BUNDLED_FRESH_BOOTSTRAP': 'false', 'KAORI_BUNDLED_SCHEMA_CUTOVER': 'false',
    }
    require(all(env.get(key) == value for key, value in expected.items())
            and not any(key in env for key in (
                'KAORI_POSTGRES_IMAGE', 'KAORI_POSTGRES_VOLUME', 'KAORI_POSTGRES_ADMIN_ENV_FILE',
                'KAORI_POSTGRES_MIGRATION_ENV_FILE', 'KAORI_NATIVE_DB_INPUT_FILE',
            )), 'External recovery deployment profile differs')
    manifest = ''.join(f'{hashlib.sha256(raw).hexdigest()}  {path}\n'
                       for path, raw in zip(paths, files, strict=True))
    return hashlib.sha256(manifest.encode('ascii')).hexdigest()


def _external_instance_archive_manifest(
    stream: BinaryIO, *, restored: bool = False, hash_contents: bool = True,
) -> dict[str, tuple[str, int, str]]:
    """Compare payload paths and file bytes, not tar order or header metadata."""
    entries: dict[str, tuple[str, int, str]] = {}
    seen: set[str] = set()
    try:
        with tarfile.open(fileobj=stream, mode='r:') as archive:
            for member in archive:
                name = PurePosixPath(member.name)
                require(not name.is_absolute() and '..' not in name.parts
                        and (member.isfile() or member.isdir()),
                        'Unsupported external instance archive member')
                key = name.as_posix()
                require(key not in seen, 'Duplicate external instance archive path')
                seen.add(key)
                if not name.parts:
                    require(member.isdir(), 'External instance archive root must be a directory')
                    continue
                if name.parts[0] == 'celery-beat':
                    # Native recovery never replays the old scheduler state.
                    require(not restored or (len(name.parts) == 1 and member.isdir()),
                            'Restored instance contains previous scheduler state')
                    continue
                if member.isdir():
                    entries[key] = ('directory', 0, '')
                else:
                    digest = ''
                    if hash_contents:
                        extracted = archive.extractfile(member)
                        require(extracted is not None, 'External instance archive member unreadable')
                        assert extracted is not None
                        with extracted:
                            digest = hashlib.file_digest(extracted, 'sha256').hexdigest()
                    entries[key] = ('file', member.size, digest)
        for key in entries:
            for parent in PurePosixPath(key).parents:
                require(entries.get(parent.as_posix(), ('directory', 0, ''))[0] == 'directory',
                        'External instance archive file conflicts with parent path')
    except (tarfile.TarError, OSError, ValueError):
        raise RuntimeError('External instance archive invalid') from None
    return entries


def _external_instance_archive_snapshot(
    path: Path, *, include_contents: bool,
) -> tuple[str, dict[str, tuple[str, int, str]]]:
    canonical(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size > 0,
                'Unqualified external instance archive')
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        manifest = _external_instance_archive_manifest(stream, hash_contents=include_contents)
        after = os.fstat(stream.fileno())
        require((info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
                'External instance archive changed during verification')
        return digest, manifest


def external_instance_archive_digest(path: Path) -> str:
    """Verify a protected plain tar without extraction or reading secret contents."""
    digest, _ = _external_instance_archive_snapshot(path, include_contents=False)
    return digest


def verify_external_instance_archive_contents(
    source_archive: Path, restored: BinaryIO, expected_sha256: str,
) -> None:
    """Require the original checkpoint and exact restored non-scheduler payload."""
    digest, expected = _external_instance_archive_snapshot(source_archive, include_contents=True)
    require(digest == expected_sha256, 'Original External instance archive differs')
    observed = _external_instance_archive_manifest(restored, restored=True)
    require(observed == expected, 'Restored External instance payload differs')


def verify_external_instance_permissions(volume: str, image: str, uid: int, gid: int) -> None:
    """Inspect effective non-root access without writing a probe or replaying data."""
    probe = """
import os, stat, sys
from pathlib import Path
uid, gid = map(int, sys.argv[1:])
def reject():
    raise SystemExit(1)
def check(path):
    info = path.lstat()
    directory = stat.S_ISDIR(info.st_mode)
    if (info.st_uid != uid or info.st_gid != gid
            or not (directory or stat.S_ISREG(info.st_mode))
            or info.st_mode & (stat.S_IWOTH | stat.S_ISUID | stat.S_ISGID)
            or not os.access(path, os.R_OK | os.W_OK | (os.X_OK if directory else 0))):
        reject()
def walk_error(error):
    reject()
if os.getuid() != uid or os.getgid() != gid or uid <= 0 or gid <= 0:
    reject()
root = Path('/app/instance')
check(root)
for parent, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
    for name in dirs + files:
        check(Path(parent) / name)
"""
    result = subprocess.run(
        ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
         '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
         '--mount', f'type=volume,source={volume},target=/app/instance,volume-nocopy',
         '--entrypoint', 'python', image, '-c', probe, str(uid), str(gid)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
    require(result.returncode == 0, 'External instance ownership or effective access differs')


def verify_external_instance_restore_candidate(
    *, source_project: str, target: str, source: str, application_image: str,
    provider_image: str, redis_image: str, checkpoint_sha256: str,
    lifecycle_lock_fd: int, source_lock_fd: int, committed: bool = False,
) -> dict:
    """Undispatched read-back of an already restored target volume, not a restore writer."""
    require(lifecycle_lock_fd == 8 and source_lock_fd == 9 and source_project != target,
            'Both inherited external recovery locks required')
    local_docker()
    cfg, state = _external_authority_state(target)
    _, original_state = _external_authority_state(source_project)
    def recovery_witness() -> dict:
        return inspect_external_recovery_binding(
            source_project=source_project, target=target, source=source,
            application_image=application_image, provider_image=provider_image,
            redis_image=redis_image, checkpoint_sha256=checkpoint_sha256,
            lifecycle_lock_fd=lifecycle_lock_fd, source_lock_fd=source_lock_fd, committed=committed,
        )

    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        witness = recovery_witness()
        volume = f'{target}-instance'
        env = _provider_env(source_file(cfg / 'deploy.env', private=True).decode('ascii').splitlines())
        require(env.get('KAORI_INSTANCE_VOLUME') == volume, 'External instance volume selector differs')
        prepared = _recovery_host_prepared(cfg, state, target, source, application_image, provider_image)
        uid, gid = image_user(application_image)
        require(run('docker', 'image', 'inspect', '--format',
                    '{{index .Config.Labels "org.opencontainers.image.revision"}}', application_image) == source
                and uid == prepared['application_uid'],
                'External instance reader image identity differs')

        def volume_binding() -> str:
            raw = run('docker', 'volume', 'inspect', '--format', '{{json .}}', volume)
            info = _unique_json(raw.encode())
            require(isinstance(info, dict) and info.get('Name') == volume
                    and info.get('Driver') == 'local' and info.get('Scope') == 'local'
                    and not info.get('Options') and isinstance(info.get('Labels'), dict)
                    and info['Labels'].get('com.docker.compose.project') == target
                    and info['Labels'].get('com.docker.compose.volume') == 'kaori_production_instance'
                    and not run('docker', 'ps', '-aq', '--filter', f'volume={volume}'),
                    'External instance volume identity or attachment differs')
            return raw

        original_volume = volume_binding()
        verify_external_instance_permissions(volume, application_image, uid, gid)
        # Same isolated, pinned, read-only tar reader as native checkpoint capture.
        # Never emit the archive or individual payload hashes to the terminal.
        with tempfile.TemporaryFile(dir=state) as restored:
            result = subprocess.run(
                ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
                 '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
                 '--mount', f'type=volume,source={volume},target=/data,readonly,volume-nocopy',
                 '--entrypoint', 'tar', application_image, '-C', '/data', '-cf', '-', '.'],
                stdout=restored, stderr=subprocess.DEVNULL, check=False,
            )
            require(result.returncode == 0, 'External instance read-back failed')
            restored.seek(0)
            verify_external_instance_archive_contents(
                original_state / 'external-postgres-instance.tar', restored,
                witness['lineage']['instance_sha256'],
            )
        require(volume_binding() == original_volume and recovery_witness() == witness,
                'External recovery witness or instance volume changed during read-back')
        return witness | {'instance_volume_sha256': hashlib.sha256(original_volume.encode()).hexdigest()}


def _external_instance_attempt_bytes(witness: dict) -> bytes:
    return (json.dumps(witness, sort_keys=True) + '\n').encode('ascii')


def external_instance_restore_phase(
    *, phase: str, source_project: str, target: str, source: str,
    application_image: str, provider_image: str, redis_image: str,
    checkpoint_sha256: str, lifecycle_lock_fd: int, source_lock_fd: int,
) -> None:
    """Internal two-phase receipt boundary; never creates or extracts a volume."""
    require(phase in ('attempt', 'complete') and lifecycle_lock_fd == 8 and source_lock_fd == 9
            and source_project != target, 'Unqualified External instance restore phase')
    local_docker()
    cfg, state = _external_authority_state(target)
    _, original_state = _external_authority_state(source_project)
    attempt = state / 'external-postgres-instance-restore-attempted.json'
    completed = state / 'external-postgres-instance-restored.json'

    def witness() -> dict:
        return inspect_external_recovery_binding(
            source_project=source_project, target=target, source=source,
            application_image=application_image, provider_image=provider_image, redis_image=redis_image,
            checkpoint_sha256=checkpoint_sha256, lifecycle_lock_fd=lifecycle_lock_fd,
            source_lock_fd=source_lock_fd,
        )

    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        require(not os.path.lexists(completed), 'External instance restore already committed')
        current = witness()
        expected = _external_instance_attempt_bytes(current)
        volume = f'{target}-instance'
        env = _provider_env(source_file(cfg / 'deploy.env', private=True).decode('ascii').splitlines())
        require(env.get('KAORI_INSTANCE_VOLUME') == volume, 'External instance volume selector differs')
        if phase == 'attempt':
            require(not os.path.lexists(attempt), 'External instance restore already attempted; preserve target')
            require(volume not in run('docker', 'volume', 'ls', '--format', '{{.Name}}').splitlines(),
                    'External restore refuses existing instance volume')
            prepared = _recovery_host_prepared(cfg, state, target, source, application_image, provider_image)
            require(run('docker', 'image', 'inspect', '--format',
                        '{{index .Config.Labels "org.opencontainers.image.revision"}}', application_image) == source
                    and image_user(application_image)[0] == prepared['application_uid'],
                    'External restore image identity differs')
            require(witness() == current, 'External restore witness changed before attempt')
            write(attempt, expected)
        else:
            require(source_file(attempt, private=True) == expected,
                    'External instance restore attempt differs')
            observed = verify_external_instance_restore_candidate(
                source_project=source_project, target=target, source=source,
                application_image=application_image, provider_image=provider_image, redis_image=redis_image,
                checkpoint_sha256=checkpoint_sha256, lifecycle_lock_fd=lifecycle_lock_fd,
                source_lock_fd=source_lock_fd,
            )
            volume_digest = observed.pop('instance_volume_sha256')
            require(observed == current and witness() == current
                    and source_file(attempt, private=True) == expected,
                    'External instance restore evidence changed')
            write(completed, _external_instance_attempt_bytes(
                current | {'instance_volume_sha256': volume_digest},
            ))
        # The exclusive file writer fsyncs file data; persist the directory
        # entry before the caller may mutate the volume or consume the receipt.
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def external_recovery_authority_candidate(witness: dict, attempt: bytes, restored: bytes) -> bytes:
    """Bind exact instance receipts to the live, names-only recovery witness."""
    current = witness.copy()
    volume_digest = current.pop('instance_volume_sha256', None)
    require(isinstance(volume_digest, str) and re.fullmatch(r'[0-9a-f]{64}', volume_digest) is not None,
            'External recovery volume identity missing')
    require(attempt == _external_instance_attempt_bytes(current)
            and restored == _external_instance_attempt_bytes(witness),
            'External recovery instance receipt differs')
    lineage = current['lineage']
    authority = {
        'schema': EXTERNAL_RECOVERY_AUTHORITY_SCHEMA,
        **lineage['target_database'],
        'openbao_cluster_id': lineage['openbao_cluster_id'],
        'provider_binding': current['provider_binding'],
        'application_image': current['application_image'],
        'recovery_binding': {
            'source_project': lineage['source_project'],
            'checkpoint_sha256': lineage['checkpoint_sha256'],
            'dba_restore_sha256': lineage['dba_restore_sha256'],
            'instance_receipt_sha256': hashlib.sha256(restored).hexdigest(),
            'instance_volume_sha256': volume_digest,
            'target_profile_sha256': current['target_profile_sha256'],
        },
    }
    return json.dumps(authority, sort_keys=True).encode('ascii')


def external_recovery_authority_phase(
    *, phase: str, source_project: str, target: str, source: str,
    application_image: str, provider_image: str, redis_image: str,
    checkpoint_sha256: str, lifecycle_lock_fd: int, source_lock_fd: int,
    sql_evidence: bytes = b'',
) -> bytes:
    """Unpublished candidate or exclusive recovery authority; never install authority."""
    require(phase in ('candidate', 'publish') and lifecycle_lock_fd == 8 and source_lock_fd == 9
            and source_project != target, 'Unqualified External recovery authority phase')
    local_docker()
    cfg, state = _external_authority_state(target)
    _, original_state = _external_authority_state(source_project)
    pending = state / 'external-postgres-recovery-authority-pending.json'
    delivery = cfg / 'external-postgres-authority'
    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        require(not os.path.lexists(pending) and not os.path.lexists(delivery),
                'External recovery authority already attempted; preserve target')
        witness = verify_external_instance_restore_candidate(
            source_project=source_project, target=target, source=source,
            application_image=application_image, provider_image=provider_image, redis_image=redis_image,
            checkpoint_sha256=checkpoint_sha256, lifecycle_lock_fd=lifecycle_lock_fd,
            source_lock_fd=source_lock_fd,
        )
        attempt_path = state / 'external-postgres-instance-restore-attempted.json'
        restored_path = state / 'external-postgres-instance-restored.json'
        attempt, restored = source_file(attempt_path, private=True), source_file(restored_path, private=True)
        raw = external_recovery_authority_candidate(witness, attempt, restored)
        require(len(raw) <= 16384, 'External recovery authority exceeds bounded delivery')
        if phase == 'candidate':
            require(not sql_evidence, 'Unexpected External recovery SQL evidence')
            return raw
        digest = hashlib.sha256(raw).hexdigest()
        require(sql_evidence == ('EXTERNAL_POSTGRES_RECOVERY_SQL_SHA256=' + digest).encode('ascii'),
                'External recovery SQL admission does not bind current authority')
        require(source_file(attempt_path, private=True) == attempt
                and source_file(restored_path, private=True) == restored,
                'External recovery instance receipts changed before publication')
        # Record the exact admitted digest before creating the immutable mount.
        write(pending, json.dumps({'authority_sha256': digest}, sort_keys=True) + '\n')
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        directory(delivery, mode=0o755)
        write(delivery / 'postgresql.json', raw, mode=0o444)
        for path in (delivery, cfg):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        # Retain the attempt/digest as protected evidence. No runtime receipt.
        return b''


def verify_committed_external_recovery_authority(cfg: Path, state: Path, expected: bytes) -> str:
    """Require the exact protected publication, not merely a valid authority schema."""
    delivery = cfg / 'external-postgres-authority'
    canonical(delivery)
    info = delivery.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o755,
            'External recovery authority directory differs')
    path = delivery / 'postgresql.json'
    canonical(path)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o444 and source_file(path) == expected,
            'Committed External recovery authority differs')
    digest = hashlib.sha256(expected).hexdigest()
    require(_unique_json(source_file(
        state / 'external-postgres-recovery-authority-pending.json', private=True,
    )) == {'authority_sha256': digest}, 'External recovery publication evidence differs')
    return digest


def qualify_external_restart_binding(before: dict, after: dict) -> None:
    """Only one later process start on the same exact provider is admissible."""
    fields = {'target', 'container_id', 'image_id', 'provider_image', 'source',
              'config_sha256', 'ca_sha256', 'started_at'}
    require(type(before) is dict and type(after) is dict and set(before) == set(after) == fields
            and all(isinstance(value, str) for item in (before, after) for value in item.values())
            and all(before[key] == after[key] for key in fields - {'started_at'}),
            'External restart immutable provider binding differs')
    try:
        starts = [datetime.fromisoformat(item['started_at'].replace('Z', '+00:00')) for item in (before, after)]
        require(all(re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z',
                                 item['started_at']) for item in (before, after))
                and starts[1] > starts[0], 'External restart must have a later start identity')
    except ValueError:
        raise RuntimeError('External restart start identity differs') from None


def external_material_recovery_phase(
    *, phase: str, source_project: str, target: str, source: str,
    application_image: str, provider_image: str, redis_image: str, checkpoint_sha256: str,
    lifecycle_lock_fd: int, source_lock_fd: int, restart_to: dict | None = None,
) -> str:
    """Internal host recheck and create-only material attempt/completion receipts."""
    require(phase in ('recheck', 'attempt', 'complete', 'verify') and lifecycle_lock_fd == 8 and source_lock_fd == 9
            and source_project != target, 'Unqualified External material phase')
    cfg, state = _external_authority_state(target)
    _, original_state = _external_authority_state(source_project)
    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        witness = verify_external_instance_restore_candidate(
            source_project=source_project, target=target, source=source, application_image=application_image,
            provider_image=provider_image, redis_image=redis_image, checkpoint_sha256=checkpoint_sha256,
            lifecycle_lock_fd=lifecycle_lock_fd, source_lock_fd=source_lock_fd, committed=True,
        )
        if restart_to is not None:
            require(phase == 'verify' and witness['provider_binding'] == restart_to,
                    'External restarted provider witness changed')
            published = _unique_json(source_file(cfg / 'external-postgres-authority/postgresql.json'))
            require(isinstance(published, dict), 'External published authority differs')
            before = published.get('provider_binding')
            qualify_external_restart_binding(before, restart_to)
            # Reconstruct the original immutable receipt only after validating the live later process.
            witness = witness | {'provider_binding': before}
        raw = external_recovery_authority_candidate(
            witness, source_file(state / 'external-postgres-instance-restore-attempted.json', private=True),
            source_file(state / 'external-postgres-instance-restored.json', private=True),
        )
        digest = verify_committed_external_recovery_authority(cfg, state, raw)
        if phase == 'recheck':
            return digest
        attempt = state / 'external-postgres-material-recovery-attempted.json'
        completed = state / 'external-postgres-material-recovered.json'
        if phase != 'verify':
            require(not os.path.lexists(completed), 'External material recovery already committed')
        startup = state.parent / 'native-startup'
        canonical(startup)
        info = startup.lstat()
        uid, gid = image_user(application_image)
        require(stat.S_ISDIR(info.st_mode) and (info.st_uid, info.st_gid) == (uid, gid)
                and stat.S_IMODE(info.st_mode) == 0o700, 'External startup directory differs')
        versions = witness['lineage']['startup_versions']
        require(versions == dict.fromkeys(('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE', 'REDIS'), 1),
                'External recovery exact versions differ')
        receipt = (json.dumps({'authority_sha256': digest, 'startup_versions': versions},
                              sort_keys=True) + '\n').encode('ascii')
        if phase == 'attempt':
            require(not os.path.lexists(attempt) and not any(startup.iterdir()),
                    'External material recovery already attempted or output not empty')
            write(attempt, receipt)
        else:
            require(source_file(attempt, private=True) == receipt,
                    'External material recovery attempt differs')
            # Envelope contents were compared by the existing scoped operator.
            # Host checks names, private ownership, type and exact envelope version.
            names = {'flask-signing.json', 'integration-keyring.json', 'resolver-signing.json',
                     'postgresql-runtime.json', 'redis-clients.json'}
            require({path.name for path in startup.iterdir()} == names,
                    'External startup output inventory differs')
            for name in names:
                path = startup / name
                info = path.lstat()
                require(stat.S_ISREG(info.st_mode) and (info.st_uid, info.st_gid) == (uid, gid)
                        and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                        and 0 < info.st_size <= 32768, 'External startup output ownership differs')
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, 'rb') as stream:
                    envelope = _unique_json(stream.read(32769))
                require(type(envelope) is dict and set(envelope) == {'version', 'material'}
                        and type(envelope['version']) is int and envelope['version'] == 1,
                        'External startup envelope differs')
            require(verify_committed_external_recovery_authority(cfg, state, raw) == digest,
                    'External recovery authority changed')
            if phase == 'verify':
                require(source_file(completed, private=True) == receipt, 'External material completion differs')
                return digest
            write(completed, receipt)
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return digest


def external_certificate_recovery_phase(
    *, phase: str, source_project: str, target: str, source: str,
    application_image: str, provider_image: str, redis_image: str, checkpoint_sha256: str,
    lifecycle_lock_fd: int, source_lock_fd: int, replacement: list[str], restart_to: dict | None = None,
) -> str:
    """Bind the original and replacement leaves to completed material recovery."""
    require(phase in ('plan', 'attempt', 'complete', 'proxy-verified', 'verify') and lifecycle_lock_fd == 8
            and source_lock_fd == 9 and source_project != target, 'Unqualified External certificate phase')
    cfg, state = _external_authority_state(target)
    _, original_state = _external_authority_state(source_project)
    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        digest = external_material_recovery_phase(
            phase='verify', source_project=source_project, target=target, source=source,
            application_image=application_image, provider_image=provider_image, redis_image=redis_image,
            checkpoint_sha256=checkpoint_sha256, lifecycle_lock_fd=lifecycle_lock_fd, source_lock_fd=source_lock_fd,
            restart_to=restart_to,
        )
        checkpoint = source_file(original_state / 'external-postgres-paired-checkpoint.json', private=True)
        require(hashlib.sha256(checkpoint).hexdigest() == checkpoint_sha256, 'External checkpoint differs')
        value = _unique_json(checkpoint)
        require(isinstance(value, dict), 'External checkpoint shape differs')
        original = value.get('certificate_fingerprints')
        require(isinstance(original, list) and len(original) == 2 and len(replacement) == 2
                and all(isinstance(item, str) and re.fullmatch(r'[0-9a-f]{64}', item)
                        for item in original + replacement)
                and len(set(original + replacement)) == 4, 'External certificate plan differs')
        prepared = _recovery_host_prepared(cfg, state, target, source, application_image, provider_image)
        for scope, expected in zip(('checkpoint', 'registration'), replacement, strict=True):
            leaf = cfg / 'proxy-identities' / scope / 'client.crt'
            _provider_public_file(leaf, owner=int(prepared['provider_user'].split(':')[0]), mode=0o644)
            observed = run('openssl', 'x509', '-in', str(leaf), '-noout', '-fingerprint', '-sha256')
            require(observed.partition('=')[2].replace(':', '').lower() == expected,
                    'External replacement certificate differs')
        material = source_file(state / 'external-postgres-material-recovered.json', private=True)
        binding = {'authority_sha256': digest, 'material_receipt_sha256': hashlib.sha256(material).hexdigest(),
                   'original_fingerprints': original, 'replacement_fingerprints': replacement}
        receipt = (json.dumps(binding, sort_keys=True) + '\n').encode('ascii')
        attempt = state / 'external-postgres-certificates-attempted.json'
        complete = state / 'external-postgres-certificates-replaced.json'
        proxy = state / 'external-postgres-proxy-verified.json'
        if phase != 'verify':
            require(not os.path.lexists(proxy), 'External Proxy admission already committed')
        if phase in ('plan', 'attempt'):
            require(not os.path.lexists(attempt) and not os.path.lexists(complete),
                    'External certificate recovery already attempted')
            if phase == 'plan':
                return ' '.join(original + replacement)
            write(attempt, receipt)
        else:
            require(source_file(attempt, private=True) == receipt, 'External certificate attempt differs')
            if phase == 'complete':
                write(complete, receipt)
            else:
                require(source_file(complete, private=True) == receipt, 'External certificate completion differs')
                if phase == 'verify':
                    require(source_file(proxy, private=True) == receipt, 'External Proxy completion differs')
                    return ' '.join(original + replacement)
                write(proxy, receipt)
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return ' '.join(original + replacement)


def external_negative_credential_phase(
    *, phase: str, source_project: str, target: str, source: str,
    application_image: str, provider_image: str, redis_image: str, checkpoint_sha256: str,
    lifecycle_lock_fd: int, source_lock_fd: int, replacement: list[str],
) -> str:
    """Record only the locked, trusted operator handoff; no credentials in evidence."""
    require(phase in ('attempt', 'complete') and lifecycle_lock_fd == 8 and source_lock_fd == 9,
            'Unqualified External negative credential phase')
    cfg, state = _external_authority_state(target)
    original_cfg, original_state = _external_authority_state(source_project)
    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        digest = external_material_recovery_phase(
            phase='verify', source_project=source_project, target=target, source=source,
            application_image=application_image, provider_image=provider_image, redis_image=redis_image,
            checkpoint_sha256=checkpoint_sha256, lifecycle_lock_fd=lifecycle_lock_fd, source_lock_fd=source_lock_fd,
        )
        prepared = _recovery_host_prepared(cfg, state, target, source, application_image, provider_image)
        original_prepared = _recovery_host_prepared(
            original_cfg, original_state, source_project, source, application_image, provider_image,
        )
        require(source_project != target and prepared['provider_user'] == original_prepared['provider_user'],
                'External negative credential custody owner differs')
        original = _unique_json(source_file(original_state / 'external-postgres-paired-checkpoint.json', private=True))
        require(isinstance(original, dict), 'External original checkpoint differs')
        previous = original.get('certificate_fingerprints')
        require(isinstance(previous, list) and len(previous) == 2 and len(replacement) == 2
                and all(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value)
                        for value in previous + replacement)
                and len(set(previous + replacement)) == 4, 'External negative credential plan differs')
        certificate_attempt = source_file(state / 'external-postgres-certificates-attempted.json', private=True)
        binding = _unique_json(certificate_attempt)
        material = source_file(state / 'external-postgres-material-recovered.json', private=True)
        require(binding == {'authority_sha256': digest, 'material_receipt_sha256': hashlib.sha256(material).hexdigest(),
                            'original_fingerprints': previous, 'replacement_fingerprints': replacement},
                'External negative credential certificate attempt differs')
        receipt = _external_instance_attempt_bytes({
            'certificate_receipt_sha256': hashlib.sha256(certificate_attempt).hexdigest(),
            'proof': 'original-leaf-valid-before-and-denied-after-v1',
        })
        attempt = state / 'external-postgres-negative-credentials-attempted.json'
        complete = state / 'external-postgres-negative-credentials-verified.json'
        require(not os.path.lexists(complete), 'External negative credential proof already committed')
        if phase == 'attempt':
            require(not os.path.lexists(attempt) and not os.path.lexists(
                state / 'external-postgres-certificates-replaced.json'), 'External negative proof cannot be replayed')
            write(attempt, receipt)
        else:
            require(source_file(attempt, private=True) == receipt
                    and source_file(state / 'external-postgres-certificates-replaced.json', private=True)
                    == certificate_attempt, 'External negative credential attempt or replacement differs')
            write(complete, receipt)
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return hashlib.sha256(receipt).hexdigest()


def verify_external_negative_credential_receipt(state: Path) -> str:
    """No substitution of a disposable fixture or a positive-only certificate receipt."""
    certificate = source_file(state / 'external-postgres-certificates-replaced.json', private=True)
    receipt = _external_instance_attempt_bytes({
        'certificate_receipt_sha256': hashlib.sha256(certificate).hexdigest(),
        'proof': 'original-leaf-valid-before-and-denied-after-v1',
    })
    require(source_file(state / 'external-postgres-negative-credentials-attempted.json', private=True) == receipt
            and source_file(state / 'external-postgres-negative-credentials-verified.json', private=True) == receipt,
            'External restored-target negative credential evidence differs')
    return hashlib.sha256(receipt).hexdigest()


def external_continuity_phase(
    *, phase: str, source_project: str, target: str, source: str,
    application_image: str, provider_image: str, redis_image: str, checkpoint_sha256: str,
    lifecycle_lock_fd: int, source_lock_fd: int, replacement: list[str],
) -> str:
    """Qualify a sealed restart continuation without changing original authority."""
    require(phase in ('attempt', 'restarted', 'complete', 'verify') and lifecycle_lock_fd == 8 and source_lock_fd == 9
            and source_project != target, 'Unqualified External continuity phase')
    cfg, state = _external_authority_state(target)
    _, original_state = _external_authority_state(source_project)
    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        published_raw = source_file(cfg / 'external-postgres-authority/postgresql.json')
        published = _unique_json(published_raw)
        require(isinstance(published, dict), 'External published authority differs')
        before = published.get('provider_binding')
        live = inspect_external_recovery_binding(
            source_project=source_project, target=target, source=source, application_image=application_image,
            provider_image=provider_image, redis_image=redis_image, checkpoint_sha256=checkpoint_sha256,
            lifecycle_lock_fd=lifecycle_lock_fd, source_lock_fd=source_lock_fd, committed=True,
        )['provider_binding']
        if phase == 'attempt':
            require(live == before, 'External provider changed before restart attempt')
        else:
            qualify_external_restart_binding(before, live)
        plan = external_certificate_recovery_phase(
            phase='verify', source_project=source_project, target=target, source=source,
            application_image=application_image, provider_image=provider_image, redis_image=redis_image,
            checkpoint_sha256=checkpoint_sha256, lifecycle_lock_fd=lifecycle_lock_fd, source_lock_fd=source_lock_fd,
            replacement=replacement, restart_to=None if phase == 'attempt' else live,
        )
        proxy = source_file(state / 'external-postgres-proxy-verified.json', private=True)
        binding = {'authority_sha256': hashlib.sha256(published_raw).hexdigest(),
                   'negative_receipt_sha256': verify_external_negative_credential_receipt(state),
                   'proxy_receipt_sha256': hashlib.sha256(proxy).hexdigest(),
                   'certificate_plan': plan.split(), 'before': before}
        receipt = _external_instance_attempt_bytes(binding)
        attempt = state / 'external-postgres-continuity-attempted.json'
        restarted = state / 'external-postgres-continuity-restarted.json'
        complete = state / 'external-postgres-continuity-verified.json'
        if phase != 'verify':
            require(not os.path.lexists(complete), 'External continuity already committed')
        require(source_file(cfg / 'external-postgres-authority/postgresql.json') == published_raw,
                'External authority changed during continuity')
        if phase == 'attempt':
            require(not os.path.lexists(attempt) and not os.path.lexists(restarted),
                    'External continuity already attempted; preserve target')
            write(attempt, receipt)
        else:
            require(source_file(attempt, private=True) == receipt, 'External continuity attempt differs')
            resumed = _external_instance_attempt_bytes(binding | {'after': live})
            if phase == 'restarted':
                write(restarted, resumed)
            else:
                require(source_file(restarted, private=True) == resumed, 'External restart witness differs')
                if phase == 'verify':
                    require(source_file(complete, private=True) == resumed, 'External continuity completion differs')
                    return live['container_id']
                write(complete, resumed)
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return live['container_id']


def external_runtime_candidate_digest(authority: bytes, continuity: bytes, restarted: bytes,
                                      negative_digest: str, cid: str) -> str:
    """Bind exact completed evidence, not a general runtime qualification."""
    observed = _unique_json(continuity)
    require(restarted == continuity and isinstance(observed, dict)
            and observed.get('authority_sha256') == hashlib.sha256(authority).hexdigest()
            and re.fullmatch(r'[0-9a-f]{64}', negative_digest) is not None
            and observed.get('negative_receipt_sha256') == negative_digest
            and isinstance(observed.get('after'), dict)
            and re.fullmatch(r'[0-9a-f]{64}', cid) is not None
            and observed['after'].get('container_id') == cid,
            'External runtime candidate continuity differs')
    return hashlib.sha256(_external_instance_attempt_bytes({
        'authority_sha256': hashlib.sha256(authority).hexdigest(),
        'continuity_sha256': hashlib.sha256(continuity).hexdigest(),
        'negative_receipt_sha256': negative_digest, 'container_id': cid,
    })).hexdigest()


def external_runtime_candidate_binding(
    *, source_project: str, target: str, source: str, application_image: str,
    provider_image: str, redis_image: str, checkpoint_sha256: str,
    lifecycle_lock_fd: int, source_lock_fd: int, replacement: list[str],
) -> str:
    """Read-only pre-writer gate; never authorizes application startup."""
    require(lifecycle_lock_fd == 8 and source_lock_fd == 9 and source_project != target,
            'Both External runtime recovery locks required')
    cfg, state = _external_authority_state(target)
    _, original_state = _external_authority_state(source_project)
    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        def snapshot() -> tuple[bytes, bytes, bytes, str]:
            return (source_file(cfg / 'external-postgres-authority/postgresql.json'),
                    source_file(state / 'external-postgres-continuity-verified.json', private=True),
                    source_file(state / 'external-postgres-continuity-restarted.json', private=True),
                    verify_external_negative_credential_receipt(state))
        evidence = snapshot()
        cid = external_continuity_phase(
            phase='verify', source_project=source_project, target=target, source=source,
            application_image=application_image, provider_image=provider_image, redis_image=redis_image,
            checkpoint_sha256=checkpoint_sha256, lifecycle_lock_fd=lifecycle_lock_fd, source_lock_fd=source_lock_fd,
            replacement=replacement,
        )
        require(snapshot() == evidence, 'External runtime candidate evidence changed')
        return external_runtime_candidate_digest(*evidence, cid)


def commit_external_paired_checkpoint(
    *, project: str, target: str, source: str, application_image: str,
    provider_image: str, redis_image: str, certificate_fingerprints: list[str],
    lifecycle_lock_fd: int,
) -> str:
    """Publish only an eligible stopped-source checkpoint; DBA owns backup bytes.

    This internal continuation requires the caller's pre-stop verification and
    capture attempt. It never starts/stops a service or performs DBA backup.
    """
    require(PROJECT.fullmatch(project) is not None and PROJECT.fullmatch(target) is not None
            and project != target and max(len(project), len(target)) <= 63
            and re.fullmatch(r'[0-9a-f]{40}', source) is not None
            and all(DIGEST.fullmatch(image) is not None for image in (application_image, provider_image, redis_image))
            and lifecycle_lock_fd == 8
            and len(certificate_fingerprints) == 2 and len(set(certificate_fingerprints)) == 2
            and all(re.fullmatch(r'[0-9a-f]{64}', value) for value in certificate_fingerprints),
            'Unqualified external checkpoint identity')
    local_docker()
    cfg, state = _external_authority_state(project)
    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        prepared = _recovery_host_prepared(cfg, state, project, source, application_image, provider_image)
        profile = _external_recovery_profile(cfg, state, project, provider_image, redis_image)
        authority_file = cfg / 'external-postgres-authority/postgresql.json'
        authority_raw = source_file(authority_file)
        authority = _unique_json(authority_raw)
        require(type(authority) is dict and set(authority) == {
            'schema', 'target', 'system_identifier', 'identities', 'openbao_cluster_id',
            'provider_binding', 'application_image',
        } and authority['schema'] == EXTERNAL_AUTHORITY_SCHEMA and authority['application_image'] == application_image,
                'Unqualified source authority')
        database = qualify_external_preinit_authority({
            key: authority[key] for key in ('target', 'system_identifier', 'identities')
        }, project)
        cluster = authority['openbao_cluster_id']
        require(isinstance(cluster, str) and re.fullmatch(
            r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', cluster,
        ) is not None, 'Unqualified checkpoint cluster')
        witness = authority['provider_binding']
        require(type(witness) is dict and witness.get('target') == project and witness.get('source') == source
                and witness.get('provider_image') == provider_image
                and witness.get('ca_sha256') == prepared['ca_sha256']
                and isinstance(witness.get('container_id'), str)
                and re.fullmatch(r'[0-9a-f]{64}', witness['container_id']) is not None,
                'Original provider witness differs')
        for phase in ('pre-init', 'post-init'):
            require(_unique_json(source_file(
                state / f'external-postgres-provider-{phase}.json', private=True,
            )) == {'phase': phase, **witness}, 'Original provider witness differs')
        binding = f'{project} {source} {application_image} {profile} {cluster}'
        require(source_file(state / 'external-postgres-bootstrap-qualified', private=True) ==
                (binding + '\n').encode(), 'Original External bootstrap evidence differs')
        pending = state / 'external-postgres-checkpoint-pending'
        attempt = f'{binding} {target} {" ".join(certificate_fingerprints)}\n'.encode()
        require(source_file(pending, private=True) == attempt, 'External checkpoint attempt differs')
        for name in ('native-install-pending', 'native-qualified', 'native-upgrade-pending',
                     'native-recovery-fence', 'external-postgres-paired-checkpoint.json',
                     'report-activation-pending', 'archive-activation-pending'):
            require(not os.path.lexists(state / name), 'Existing or incomplete source transition')
        def stopped() -> bool:
            return not run('docker', 'ps', '-q', '--filter', f'label=com.docker.compose.project={project}') and (
                witness['container_id'] in run('docker', 'ps', '-aq', '--no-trunc', '--filter',
                                              f'label=com.docker.compose.project={project}').splitlines()
            ) and run('docker', 'inspect', '--format', '{{.State.Running}}', witness['container_id']) == 'false' and (
                run('docker', 'inspect', '--format',
                    '{{index .Config.Labels "com.docker.compose.project"}}', witness['container_id']) == project
                and run('docker', 'inspect', '--format',
                        '{{index .Config.Labels "com.docker.compose.service"}}', witness['container_id']) == 'secret-store'
            )
        require(stopped(), 'External checkpoint source not stopped')
        app = source_file(cfg / 'app.env', private=True)
        require(source_file(cfg / 'native-startup.env', private=True) == selectors().encode()
                and not any(line in app.splitlines() for line in (
                    b'KAORI_REPORT_NATIVE_ACTIVE=true', b'KAORI_ARCHIVE_NATIVE_ACTIVE=true',
                    b'REPORT_STORAGE_BACKEND=s3', b'ARCHIVE_STORAGE_BACKEND=s3',
                )), 'External checkpoint requires original selectors and Local storage')
        pair_raw = source_file(state / 'external-postgres-dba-backup.json', private=True)
        pair = _unique_json(pair_raw)
        require(type(pair) is dict and set(pair) == {
            'source_project', 'target', 'pair_id', 'quiescence_id', 'backups',
        } and pair['source_project'] == project and pair['target'] == target,
                'Independent DBA backup evidence differs')
        checkpoint = {
            'schema': EXTERNAL_CHECKPOINT_SCHEMA, 'source_project': project, 'source': source,
            'application_image': application_image, 'provider_image': provider_image, 'redis_image': redis_image,
            'openbao_cluster_id': cluster, 'authority_sha256': hashlib.sha256(authority_raw).hexdigest(),
            'app_config_sha256': hashlib.sha256(app).hexdigest(),
            'instance_sha256': external_instance_archive_digest(state / 'external-postgres-instance.tar'),
            'startup_versions': dict.fromkeys(('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE', 'REDIS'), 1),
            'certificate_fingerprints': certificate_fingerprints,
            'pair_id': pair['pair_id'], 'quiescence_id': pair['quiescence_id'], 'backups': pair['backups'],
        }
        # Validate checkpoint fields directly. Do not fabricate restore
        # evidence to call the full lineage consumer.
        for key in ('pair_id', 'quiescence_id'):
            require(isinstance(pair[key], str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', pair[key]),
                    'Unqualified DBA pair identifier')
        qualify_external_paired_backups(pair['backups'], database)
        raw = (json.dumps(checkpoint, sort_keys=True) + '\n').encode()
        digest = hashlib.sha256(raw).hexdigest()
        require(stopped() and source_file(authority_file) == authority_raw
                and source_file(state / 'external-postgres-dba-backup.json', private=True) == pair_raw
                and source_file(pending, private=True) == attempt
                and external_instance_archive_digest(state / 'external-postgres-instance.tar') ==
                checkpoint['instance_sha256']
                and _external_recovery_profile(cfg, state, project, provider_image, redis_image) == profile,
                'External checkpoint evidence changed during capture')
        # Existing lifecycle fence is the eligibility boundary. If either
        # exclusive write fails, the pending receipt remains and blocks replay.
        write(state / 'external-postgres-paired-checkpoint.json', raw)
        write(state / 'native-recovery-fence', f'{target} {cluster} {digest}\n')
        return digest


def inspect_external_recovery_binding(
    *, source_project: str, target: str, source: str, application_image: str,
    provider_image: str, redis_image: str, checkpoint_sha256: str,
    lifecycle_lock_fd: int, source_lock_fd: int, committed: bool = False,
) -> dict:
    """Read-only cross-target witness. Not a dispatch or authority publisher.

    Both locks belong to the same-host lifecycle caller. The approved
    checkpoint producer, source fencing and target preparation are separate
    prerequisites; this function never synthesizes missing evidence.
    """
    require(source_project != target and lifecycle_lock_fd == 8 and source_lock_fd == 9,
            'Both inherited external recovery locks required')
    local_docker()
    cfg, state = _external_authority_state(target)
    original_cfg, original_state = _external_authority_state(source_project)
    with ExitStack() as stack:
        _borrow_recovery_lock(stack, state, lifecycle_lock_fd)
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        for name in ('native-install-pending', 'native-qualified', 'native-upgrade-pending',
                     'native-recovery-fence', 'host-prepare-pending', 'external-postgres-bootstrap-qualified'):
            require(not os.path.lexists(state / name), 'External recovery target lifecycle already used')
        for name in ('native-install-pending', 'native-upgrade-pending', 'host-prepare-pending',
                     'report-activation-pending', 'archive-activation-pending'):
            require(not os.path.lexists(original_state / name), 'Source lifecycle transition incomplete')
        if not committed:
            require(not os.path.lexists(cfg / 'external-postgres-authority'),
                    'Target authority must not already exist')
        prepared = _recovery_host_prepared(cfg, state, target, source, application_image, provider_image)
        original_prepared = _recovery_host_prepared(
            original_cfg, original_state, source_project, source, application_image, provider_image,
        )
        require(prepared['ca_sha256'] == original_prepared['ca_sha256'],
                'External recovery trust remapping refused')
        original_file = original_cfg / 'external-postgres-authority/postgresql.json'
        canonical(original_file)
        info = original_file.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o444, 'Unqualified original authority file')
        original_raw = source_file(original_file)
        original = _unique_json(original_raw)
        require(type(original) is dict and isinstance(original.get('provider_binding'), dict),
                'Original provider authority missing')
        witness = original['provider_binding']
        for phase in ('pre-init', 'post-init'):
            require(_unique_json(source_file(
                original_state / f'external-postgres-provider-{phase}.json', private=True,
            )) == {'phase': phase, **witness}, 'Original provider witness differs')
        inputs = []
        for name in (*EXTERNAL_DB_FILES, EXTERNAL_SYSTEM_FILE, 'redis.env'):
            value = _provider_public_file(cfg / name, owner=prepared['application_uid'], mode=0o600)
            require(value == _provider_public_file(
                original_cfg / name, owner=original_prepared['application_uid'], mode=0o600,
            ), 'External recovery independent input differs; rotation not admitted')
            inputs.append(value.decode('ascii').removesuffix('\n'))
        target_db = {
            'target': target, 'system_identifier': inputs[3],
            'identities': [_storage_input_identity(value) for value in inputs[:3]],
        }
        checkpoint_raw = source_file(original_state / 'external-postgres-paired-checkpoint.json', private=True)
        restore_raw = source_file(state / 'external-postgres-dba-restore.json', private=True)
        lineage = qualify_external_recovery_lineage(
            checkpoint_raw, restore_raw, original_raw, source_project=source_project, target=target,
            source=source, application_image=application_image, provider_image=provider_image,
            redis_image=redis_image, target_database=target_db,
            target_ca_sha256=prepared['ca_sha256'], checkpoint_sha256=checkpoint_sha256,
        )
        cluster = lineage['openbao_cluster_id']
        require(source_file(state / 'host-recovery-intent', private=True) == f'{checkpoint_sha256}\n'.encode()
                and source_file(original_state / 'native-recovery-fence', private=True) ==
                f'{target} {cluster} {checkpoint_sha256}\n'.encode(),
                'External recovery intent or source fence differs')
        source_receipt = source_file(
            original_state / 'external-postgres-bootstrap-qualified', private=True,
        ).decode('ascii')
        original_profile = _external_recovery_profile(
            original_cfg, original_state, source_project, provider_image, redis_image,
        )
        target_profile = _external_recovery_profile(cfg, state, target, provider_image, redis_image)
        require(source_receipt == f'{source_project} {source} {application_image} {original_profile} {cluster}\n',
                'Original External bootstrap evidence differs')
        capture_attempt = (
            f'{source_project} {source} {application_image} {original_profile} {cluster} {target} '
            + ' '.join(lineage['certificate_fingerprints']) + '\n'
        ).encode()
        require(source_file(original_state / 'external-postgres-checkpoint-pending', private=True) ==
                capture_attempt and external_instance_archive_digest(
                    original_state / 'external-postgres-instance.tar',
                ) == lineage['instance_sha256'], 'Original External checkpoint capture evidence differs')
        for host_cfg in (cfg, original_cfg):
            require(hashlib.sha256(source_file(host_cfg / 'app.env', private=True)).hexdigest() ==
                    lineage['app_config_sha256'], 'Recovery application configuration differs')
            require(source_file(host_cfg / 'native-startup.env', private=True) == selectors().encode(),
                    'Recovery startup selectors differ')
        # Inspect the original stopped provider, not an absent source.
        source_ids = run('docker', 'ps', '-aq', '--no-trunc', '--filter',
                         f'label=com.docker.compose.project={source_project}').splitlines()
        require(witness['container_id'] in source_ids and not run(
            'docker', 'ps', '-q', '--filter', f'label=com.docker.compose.project={source_project}',
        ), 'Original source is not fully stopped or provider missing')
        require(run('docker', 'inspect', '--format', '{{.State.Running}}', witness['container_id']) == 'false'
                and run('docker', 'inspect', '--format',
                        '{{index .Config.Labels "com.docker.compose.project"}}', witness['container_id']) ==
                source_project
                and run('docker', 'inspect', '--format',
                        '{{index .Config.Labels "com.docker.compose.service"}}', witness['container_id']) ==
                'secret-store', 'Original stopped provider identity differs')
        services = run('docker', 'ps', '--filter', f'label=com.docker.compose.project={target}',
                       '--format', '{{.Label "com.docker.compose.service"}}').splitlines()
        require(sorted(services) == ['redis', 'secret-store'],
                'Recovery target infrastructure inventory differs')
        ca = source_file(cfg / 'trust/postgres-ca.pem')
        proof = inspect_external_provider_binding(
            target=target, source=source, provider_image=provider_image,
            provider_user=prepared['provider_user'], storage_url=inputs[2], approved_ca=ca,
        )
        require(proof['container_id'] != witness['container_id']
                and proof['image_id'] == witness['image_id']
                and proof['config_sha256'] == witness['config_sha256']
                and proof['ca_sha256'] == witness['ca_sha256']
                and _external_provider_status(proof['container_id'], phase='post-init') == cluster,
                'Restored provider identity or immutable binding differs')
        require(inspect_external_provider_binding(
            target=target, source=source, provider_image=provider_image,
            provider_user=prepared['provider_user'], storage_url=inputs[2], approved_ca=ca,
        ) == proof and not run(
            'docker', 'ps', '-q', '--filter', f'label=com.docker.compose.project={source_project}',
        ) and sorted(run('docker', 'ps', '--filter', f'label=com.docker.compose.project={target}',
                         '--format', '{{.Label "com.docker.compose.service"}}').splitlines()) == ['redis', 'secret-store'],
                'Recovery provider or writer inventory changed')
        require(source_file(original_state / 'external-postgres-paired-checkpoint.json', private=True) == checkpoint_raw
                and source_file(state / 'external-postgres-dba-restore.json', private=True) == restore_raw
                and source_file(original_file) == original_raw
                and source_file(original_state / 'external-postgres-checkpoint-pending', private=True) == capture_attempt
                and external_instance_archive_digest(original_state / 'external-postgres-instance.tar') ==
                lineage['instance_sha256']
                and source_file(original_state / 'native-recovery-fence', private=True) ==
                f'{target} {cluster} {checkpoint_sha256}\n'.encode()
                and source_file(state / 'host-recovery-intent', private=True) == f'{checkpoint_sha256}\n'.encode()
                and _external_recovery_profile(
                    original_cfg, original_state, source_project, provider_image, redis_image,
                ) == original_profile
                and _external_recovery_profile(cfg, state, target, provider_image, redis_image) == target_profile,
                'External recovery evidence changed during inspection')
        # No durable publication here: SQL admission, instance archive
        # verification and approved DBA fencing are not replaced by this proof.
        return {'lineage': lineage, 'provider_binding': proof, 'application_image': application_image,
                'target_profile_sha256': target_profile}


def bind_external_deployment_authority(
    *, target: str, source: str, provider_image: str, provider_user: str,
    application_uid: int, phase: str, preinit: object = None, lifecycle_lock_fd: int | None = None,
) -> None:
    """Join admitted database identities with actual provider evidence.

    Internal host adapter phase only. No provider initialization, service start,
    migration or normal runtime activation. The same lifecycle lock fences
    these create-only writes against competing host lifecycle actions.
    """
    require(phase in ('pre-init', 'recheck-pre-init', 'post-init', 'recheck-recovery')
            and type(application_uid) is int and application_uid > 0,
            'Unqualified external authority phase')
    cfg, state = _external_authority_state(target)
    require(not any(os.path.lexists(cfg / name) for name in (
        'postgres-admin.env', 'postgres-migrate.env', 'postgres-runtime.input', 'postgres-tls',
    )), 'External PostgreSQL refuses bundled host inputs')
    lock = state / 'native-lifecycle.lock'
    require(lifecycle_lock_fd is None or lifecycle_lock_fd == 8, 'Unqualified inherited lifecycle lock')
    require(phase != 'recheck-recovery' or (lifecycle_lock_fd == 8 and preinit is None),
            'Recovery witness requires inherited lifecycle lock and committed authority')
    fd = (os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
          if lifecycle_lock_fd is None else os.dup(lifecycle_lock_fd))
    with os.fdopen(fd, 'rb+') as handle:
        info = os.fstat(handle.fileno())
        current = lock.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and stat.S_ISREG(current.st_mode)
                and (info.st_dev, info.st_ino) == (current.st_dev, current.st_ino),
                'Unqualified native lifecycle lock')
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another native lifecycle action is active') from None
        # Pending/qualified state must never be silently overwritten.
        require(not any(os.path.lexists(state / name) for name in (
            'native-qualified', 'native-recovery-fence', 'native-upgrade-pending',
            'host-prepare-pending', 'current-image', 'previous-image',
        )), 'Existing or unqualified lifecycle state')
        prepared = _unique_json(source_file(state / 'external-postgres-host-prepared.json', private=True))
        require(type(prepared) is dict and set(prepared) == {
            'target', 'source', 'application_image', 'application_uid', 'provider_image', 'provider_user', 'ca_sha256',
        }, 'Unqualified external host preparation receipt')
        app_image = prepared['application_image']
        require(prepared['target'] == target and prepared['source'] == source
                and type(prepared['application_uid']) is int and prepared['application_uid'] == application_uid
                and prepared['provider_image'] == provider_image and prepared['provider_user'] == provider_user
                and isinstance(app_image, str) and DIGEST.fullmatch(app_image) is not None,
                'External host preparation identity differs')
        require(source_file(state / 'host-prepared', private=True) == f'{target} {source} {app_image}\n'.encode(),
                'Host preparation receipt differs')
        release = _provider_env(source_file(state / 'candidate-release.env', private=True).decode().splitlines())
        require(release.get('KAORI_IMAGE') == app_image and release.get('APP_BUILD_SHA') == source,
                'Candidate application image or source differs')
        require(run('docker', 'image', 'inspect', '--format',
                    '{{index .Config.Labels "org.opencontainers.image.revision"}}', app_image) == source,
                'Local candidate application image revision differs')
        receipt = state / 'external-postgres-preinit.json'
        delivery = cfg / 'external-postgres-authority'
        if phase == 'recheck-recovery':
            canonical(delivery)
            info = delivery.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o755
                    and {path.name for path in delivery.iterdir()} == {'postgresql.json'},
                    'Unqualified committed recovery authority directory')
            info = (delivery / 'postgresql.json').lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) == 0o444, 'Unqualified committed recovery authority file')
        else:
            require(not os.path.lexists(delivery), 'External authority already delivered')
        if phase == 'pre-init':
            require(type(preinit) is dict and set(preinit) == {'database', 'source', 'application_image'}
                    and preinit['source'] == source and preinit['application_image'] == app_image,
                    'External operator pre-init provenance differs')
            database = qualify_external_preinit_authority(preinit['database'], target)
            require(not os.path.lexists(receipt), 'External pre-init authority already exists')
        else:
            saved = _unique_json(source_file(receipt, private=True))
            require(type(saved) is dict and set(saved) == {'database', 'provider', 'host'}
                    and saved['host'] == prepared, 'Unqualified committed pre-init authority')
            database = qualify_external_preinit_authority(saved['database'], target)
            if phase == 'recheck-pre-init':
                require(type(preinit) is dict and set(preinit) == {'database', 'source', 'application_image'}
                        and preinit['source'] == source and preinit['application_image'] == app_image
                        and qualify_external_preinit_authority(preinit['database'], target) == database,
                        'External operator re-admission differs from committed authority')
            else:
                require(preinit is None, 'Post-init must reuse committed pre-init authority')
        # The operator input is app-owned 0600; root observes the same bytes
        # without exposing the URI to argv/stdout. DBA CA is independent.
        storage_url = _provider_public_file(
            cfg / 'external-postgres-storage.input', owner=application_uid, mode=0o600,
        ).decode('utf-8').removesuffix('\n')
        require(_storage_input_identity(storage_url) == database['identities'][2],
                'Provider storage identity differs from pre-init database authority')
        approved_ca = source_file(cfg / 'trust/postgres-ca.pem')
        require(len(approved_ca) <= 16384 and hashlib.sha256(approved_ca).hexdigest() == prepared['ca_sha256'],
                'External PostgreSQL CA differs from prepared authority')
        proof = inspect_external_provider_binding(
            target=target, source=source, provider_image=provider_image,
            provider_user=provider_user, storage_url=storage_url, approved_ca=approved_ca,
        )
        status_phase = ('pre-init' if phase == 'recheck-pre-init'
                        else 'post-init' if phase == 'recheck-recovery' else phase)
        cluster = _external_provider_status(proof['container_id'], phase=status_phase)
        require(inspect_external_provider_binding(
            target=target, source=source, provider_image=provider_image,
            provider_user=provider_user, storage_url=storage_url, approved_ca=approved_ca,
        ) == proof, 'Provider changed while observing status')
        if phase == 'pre-init':
            record_external_provider_binding(proof, phase='pre-init')
            write(receipt, json.dumps({'database': database, 'provider': proof, 'host': prepared}, sort_keys=True) + '\n')
            return
        if phase == 'recheck-recovery':
            # Re-observe the same immutable provider binding. A restart may
            # change StartedAt only; no cross-target or new container rebinding.
            original_proof = saved['provider']
            require(type(original_proof) is dict and set(original_proof) == set(proof)
                    and all(proof[key] == value for key, value in original_proof.items() if key != 'started_at'),
                    'Recovery provider immutable witness differs')
            for name in ('pre-init', 'post-init'):
                previous = _unique_json(source_file(
                    state / f'external-postgres-provider-{name}.json', private=True,
                ))
                require(previous == {'phase': name, **original_proof}, 'Committed recovery provider witness differs')
            original_authority = _unique_json(source_file(delivery / 'postgresql.json'))
            require(cluster is not None and original_authority == {
                'schema': EXTERNAL_AUTHORITY_SCHEMA, **database, 'openbao_cluster_id': cluster,
                'provider_binding': original_proof, 'application_image': app_image,
            }, 'Committed recovery deployment authority differs')
            print('EXTERNAL_POSTGRES_RECOVERY_HOST=PASS; same provider binding; no receipt changed')
            return
        require(saved['provider'] == proof, 'Provider changed after pre-init database admission')
        original = _unique_json(source_file(state / 'external-postgres-provider-pre-init.json', private=True))
        require(original == {'phase': 'pre-init', **proof}, 'Committed provider witness differs')
        if phase == 'recheck-pre-init':
            require(cluster is None and not os.path.lexists(state / 'external-postgres-provider-post-init.json'),
                    'External provider no longer virgin')
            print('EXTERNAL_POSTGRES_PREINIT_RECHECK=PASS; no receipt changed')
            return
        require(cluster is not None, 'Missing post-init provider identity')
        record_external_provider_binding(proof, phase='post-init')
        # Root-owned read-only directory is the existing authority_files
        # delivery pattern. Only public identity evidence enters this mount.
        authority = {'schema': EXTERNAL_AUTHORITY_SCHEMA, **database,
                     'openbao_cluster_id': cluster, 'provider_binding': proof, 'application_image': app_image}
        directory(delivery, mode=0o755)
        write(delivery / 'postgresql.json', json.dumps(authority, sort_keys=True) + '\n', mode=0o444)
        print('EXTERNAL_POSTGRES_AUTHORITY=PASS; configuration and identity only')


def env_text(values: dict[str, str]) -> str:
    require(all(re.fullmatch(r'[A-Z][A-Z0-9_]*', key) and
                not re.search(r'[\r\n\x00\x27\x22\x60\x24\\]', value)
                for key, value in values.items()), 'Unsafe generated configuration value')
    return ''.join(f'{key}={value}\n' for key, value in values.items())


def app_config(hostname: str, admin_email: str) -> str:
    replacements = {
        'KAORI_PUBLIC_BASE_URL': f'https://{hostname}',
        'TRUSTED_HOSTS': f'{hostname},localhost',
        'ADMIN_EMAIL': admin_email,
    }
    source = (ROOT / 'deploy/env/app.env.example').read_text()
    for key, value in replacements.items():
        source, count = re.subn(rf'^{key}=.*$', lambda _: f'{key}={value}', source, flags=re.M)
        require(count == 1, 'Existing app template changed; review before preparation')
    # Fresh Report and Archive configuration is owned by persisted UI defaults.
    return source


def parse_customer_env(source: str) -> dict[str, str]:
    """Read the documented literal ENV grammar, never evaluate it as shell."""
    result: dict[str, str] = {}
    for line in source.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, separator, value = line.partition('=')
        require(separator == '=' and re.fullmatch(r'[A-Z][A-Z0-9_]*', key) is not None
                and key not in result and value == value.strip()
                and not re.search(r'[\x00-\x1f\x7f\x27\x22\x60\x24\\#]', value),
                'Invalid or duplicate literal customer ENV assignment')
        result[key] = value
    return result


def customer_config(hostname: str, admin_email: str, supplied: str | None = None, *,
                    local_port: int | None = None) -> tuple[str, str]:
    """Project one customer ENV to the existing server adapter for a fresh target.

    Capacity and application settings use the approved product defaults.
    Internal connection, storage and proxy topology stay adapter-owned.
    """
    product = parse_customer_env((ROOT / '.env.production.example').read_text(encoding='utf-8'))
    server = parse_customer_env(app_config(hostname, admin_email))
    fixed = {
        'POSTGRES_DB': 'kaori', 'POSTGRES_USER': 'postgres', 'POSTGRES_PORT': '5432',
        'REDIS_PORT': '6379', 'WAIT_FOR_SCHEMA': 'false', 'WAIT_FOR_DB': 'true',
        'REPORT_RENDER_STAGING_DIR': 'instance/report-render-staging',
        'REPORT_DOWNLOAD_CACHE_DIR': 'instance/report-download-cache',
        'ARCHIVE_DOWNLOAD_CACHE_DIR': 'instance/archive-download-cache',
        'ARCHIVE_STAGING_DIR': 'instance/archive-staging',
        'NOTIFICATION_NTFY_CA_BUNDLE': '', 'NOTIFICATION_NTFY_ALLOWED_ORIGINS': '',
        'AUTOMATION_EXECUTION_ENABLED': 'false', 'CUSTOM_RUNBOOK_AUTHORING_ENABLED': 'false',
        'RESOLVER_ENABLED_ACTIONS': '', 'RESOLVER_KUBERNETES_ALLOWED_NAMESPACES': '',
        'SOURCE_CONTROL_WEBHOOK_INGRESS_ENABLED': 'false', 'SOURCE_CONTROL_WEBHOOK_CONSUMER_ENABLED': 'false',
        'AUTH_LDAP_ALLOW_PLAINTEXT': 'false',
    }
    identity = {
        'KAORI_PUBLIC_BASE_URL': f'https://{hostname}', 'TRUSTED_HOSTS': f'{hostname},localhost',
        'ADMIN_EMAIL': admin_email, 'PROXY_FIX_ENABLED': 'true',
        **{key: server[key] for key in server if key.startswith('PROXY_FIX_X_')},
    }
    if local_port is not None:
        identity.update(KAORI_PUBLIC_BASE_URL=f'https://localhost:{local_port}',
                        TRUSTED_HOSTS='localhost,127.0.0.1', PROXY_FIX_ENABLED='false')
    product_only = {'POSTGRES_DB', 'POSTGRES_USER', 'POSTGRES_PORT', 'REDIS_PORT', 'WAIT_FOR_SCHEMA'}
    adapter_only = {'APP_ENV'} | {
        f'{prefix}_WORKER_{suffix}_LIMIT'
        for prefix in ('INTEGRATION_VALIDATION', 'INTEGRATION_RUNTIME', 'JOB_MAINTENANCE',
                       'RESOLVER_EXECUTION', 'RESOLVER_MAINTENANCE')
        for suffix in ('CPU', 'MEMORY')
    }
    require(set(product) - set(server) == product_only and set(server) - set(product) == adapter_only,
            'Product and adapter ENV schema changed; review projection')
    require(all(product.get(key) == value for key, value in fixed.items()),
            'Product ENV fixed defaults changed; review projection')
    product.update(identity)
    if supplied is not None:
        selected = parse_customer_env(supplied)
        require(set(selected) == set(product), 'Customer ENV must match the exact release product schema')
        require(all(selected[key] == value for key, value in (fixed | identity).items()),
                'Customer ENV conflicts with installer-owned topology, identity or fresh capability policy')
        product = selected
    # Path adaptation and service-scoped controls are not customer overrides.
    path_keys = {'REPORT_RENDER_STAGING_DIR', 'REPORT_DOWNLOAD_CACHE_DIR',
                 'ARCHIVE_DOWNLOAD_CACHE_DIR', 'ARCHIVE_STAGING_DIR'}
    for key in set(product) & set(server) - path_keys:
        server[key] = product[key]
    return env_text(product), env_text(server)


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
    # Match the existing native-recovery.sh producer's ordered manifest.
    # v2 adds the archive catalog; no format guessing or legacy fallback.
    checkpoint_format = source_file(checkpoint / 'checkpoint-format', private=True)
    require(checkpoint_format in (b'native-server-v1\n', b'native-server-v2\n', b'native-server-physical-derived-v1\n'),
            'Unsupported checkpoint format')
    checkpoint_files = CHECKPOINT_FILES
    if checkpoint_format != b'native-server-v1\n':
        checkpoint_files += ('archive-recovery-catalog.json',)
    if checkpoint_format == b'native-server-physical-derived-v1\n':
        checkpoint_files += ('physical-parent.sha256',)
    require(set(p.name for p in checkpoint.iterdir()) == set(checkpoint_files) | {'SHA256SUMS'},
            'Unexpected checkpoint file set')
    hashes = []
    for name in checkpoint_files:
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
        'source-sha': args.source,
        'app-image': args.image, 'provider-image': args.provider_image,
        'postgres-image': args.postgres_image, 'redis-image': args.redis_image,
    }
    for name, value in expected.items():
        require(source_file(checkpoint / name, private=True).decode() == value + '\n',
                'Exact recovery image/source contract required')
    source_project = source_file(checkpoint / 'source-project', private=True).decode().strip()
    require(PROJECT.fullmatch(source_project) is not None and source_project != args.target,
            'Independent target required')
    if checkpoint_format == b'native-server-physical-derived-v1\n':
        match = re.fullmatch(r'kaori-app-uat-recovery-source-([a-z0-9]{1,16})', source_project)
        require(match is not None and args.target == f'kaori-app-uat-recovery-target-{match.group(1)}'
                and args.hostname == f'{source_project}.invalid', 'Physical-derived recovery requires exact disposable pair')
        require(re.fullmatch(rb'[0-9a-f]{64}\n', source_file(checkpoint / 'physical-parent.sha256', private=True)) is not None,
                'Invalid physical parent manifest digest')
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


EXTERNAL_DB_FILES = (
    'external-postgres-runtime.input', 'external-postgres-migrate.input', 'external-postgres-storage.input',
)
EXTERNAL_SYSTEM_FILE = 'external-postgres-system-id.input'
EXTERNAL_CA_FILE = 'postgres-ca.pem'


def external_preparation_inputs(custody: Path, target: str) -> tuple[dict[str, str], bytes]:
    """Import DBA custody before any target writes; live admission is operator-owned."""
    canonical(custody)
    info = custody.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700,
            'Independent root-owned external PostgreSQL custody required')
    require({path.name for path in custody.iterdir()} == {*EXTERNAL_DB_FILES, EXTERNAL_SYSTEM_FILE, EXTERNAL_CA_FILE},
            'Unexpected external PostgreSQL custody file set')
    values: dict[str, str] = {}
    for name in (*EXTERNAL_DB_FILES, EXTERNAL_SYSTEM_FILE):
        raw = source_file(custody / name, private=True).decode('ascii').removesuffix('\n')
        require(0 < len(raw) <= 4096 and all(33 <= ord(char) <= 126 for char in raw),
                'Unqualified external PostgreSQL protected input')
        values[name] = raw
    urls = [values[name] for name in EXTERNAL_DB_FILES]
    # env_text rejects shell/interpolation-sensitive characters in the provider
    # URI; use percent encoding for authentication components.
    env_text({'BAO_PG_CONNECTION_URL': urls[2] + '&application_name=' + target})
    identities = [_storage_input_identity(url) for url in urls]
    qualify_external_preinit_authority({
        'target': target, 'system_identifier': values[EXTERNAL_SYSTEM_FILE], 'identities': identities,
    }, target)
    require(len({unquote(urlsplit(url).password or '') for url in urls}) == 3,
            'Independent external PostgreSQL credentials required')
    ca = source_file(custody / EXTERNAL_CA_FILE)
    require(0 < len(ca) <= 16384 and b'-----BEGIN CERTIFICATE-----' in ca
            and b'PRIVATE KEY-----' not in ca, 'Unqualified external PostgreSQL CA bundle')
    run('openssl', 'crl2pkcs7', '-nocrl', '-certfile', str(custody / EXTERNAL_CA_FILE))
    return values, ca


def write_external_postgres_inputs(
    cfg: Path, target: str, values: dict[str, str], ca: bytes, *,
    app_owner: tuple[int, int], bao_owner: tuple[int, int], redis_password: str,
) -> None:
    """Protected, create-only delivery; no local database provisioning."""
    require(set(values) == {*EXTERNAL_DB_FILES, EXTERNAL_SYSTEM_FILE},
            'Incomplete external PostgreSQL custody')
    require(all(unquote(urlsplit(values[name]).password or '') != redis_password
                for name in EXTERNAL_DB_FILES), 'PostgreSQL and Redis credentials must be independent')
    for name, value in values.items():
        write(cfg / name, value + '\n', app_owner)
    write(cfg / 'trust' / EXTERNAL_CA_FILE, ca, mode=0o644)
    write(cfg / 'secret-store/tls/postgres-ca.pem', ca, bao_owner, 0o644)
    write(cfg / 'secret-store.env', env_text({
        'BAO_PG_CONNECTION_URL': values[EXTERNAL_DB_FILES[2]] + '&application_name=' + target,
    }))


def external_recovery_preparation_inputs(
    args: argparse.Namespace, source_project: str, checkpoint_sha256: str,
    external_materials: tuple[dict[str, str], bytes],
) -> tuple[str, str, dict, bytes]:
    """Consume exact independently supplied custody under the source lock."""
    values, ca = external_materials
    original_cfg, original_state = _external_authority_state(source_project)
    original_prepared = _recovery_host_prepared(
        original_cfg, original_state, source_project, args.source, args.image, args.provider_image,
    )
    profile = _external_recovery_profile(original_cfg, original_state, source_project,
                                         args.provider_image, args.redis_image)
    original_path = original_cfg / 'external-postgres-authority/postgresql.json'
    original_raw = _provider_public_file(original_path, owner=0, mode=0o444)
    checkpoint_raw = source_file(original_state / 'external-postgres-paired-checkpoint.json', private=True)
    custody = Path(args.custody_dir)
    canonical(custody)
    info = custody.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700
            and {path.name for path in custody.iterdir()} == {
                'app.env', 'redis.env', 'external-postgres-dba-restore.json',
            }, 'Unqualified independent External recovery custody')
    restore_raw = source_file(custody / 'external-postgres-dba-restore.json', private=True)
    database = {
        'target': args.target, 'system_identifier': values[EXTERNAL_SYSTEM_FILE],
        'identities': [_storage_input_identity(values[name]) for name in EXTERNAL_DB_FILES],
    }
    lineage = qualify_external_recovery_lineage(
        checkpoint_raw, restore_raw, original_raw, source_project=source_project, target=args.target,
        source=args.source, application_image=args.image, provider_image=args.provider_image,
        redis_image=args.redis_image, target_database=database,
        target_ca_sha256=hashlib.sha256(ca).hexdigest(), checkpoint_sha256=checkpoint_sha256,
    )
    cluster = lineage['openbao_cluster_id']
    binding = f'{source_project} {args.source} {args.image} {profile} {cluster}'
    attempt = f'{binding} {args.target} {" ".join(lineage["certificate_fingerprints"])}\n'.encode()
    require(source_file(original_state / 'external-postgres-bootstrap-qualified', private=True) ==
            (binding + '\n').encode()
            and source_file(original_state / 'external-postgres-checkpoint-pending', private=True) == attempt
            and source_file(original_state / 'native-recovery-fence', private=True) ==
            f'{args.target} {cluster} {checkpoint_sha256}\n'.encode(),
            'Original External recovery fence or capture evidence differs')
    require(external_instance_archive_digest(original_state / 'external-postgres-instance.tar') ==
            lineage['instance_sha256'], 'Original External instance archive differs')
    original = _unique_json(original_raw)
    witness = original['provider_binding']
    for phase in ('pre-init', 'post-init'):
        require(_unique_json(source_file(
            original_state / f'external-postgres-provider-{phase}.json', private=True,
        )) == {'phase': phase, **witness}, 'Original provider witness differs')
    for name in ('native-install-pending', 'native-upgrade-pending', 'host-prepare-pending',
                 'report-activation-pending', 'archive-activation-pending'):
        require(not os.path.lexists(original_state / name), 'Source lifecycle transition incomplete')
    require(not run('docker', 'ps', '-q', '--filter', f'label=com.docker.compose.project={source_project}')
            and witness['container_id'] in run(
                'docker', 'ps', '-aq', '--no-trunc', '--filter', f'label=com.docker.compose.project={source_project}',
            ).splitlines()
            and run('docker', 'inspect', '--format', '{{.State.Running}}', witness['container_id']) == 'false',
            'Original External source is not stopped')
    for name in (*EXTERNAL_DB_FILES, EXTERNAL_SYSTEM_FILE):
        require(_provider_public_file(original_cfg / name, owner=original_prepared['application_uid'], mode=0o600)
                == (values[name] + '\n').encode(), 'Original External independent input differs')
    app = source_file(custody / 'app.env', private=True)
    require(app == source_file(original_cfg / 'app.env', private=True)
            and hashlib.sha256(app).hexdigest() == lineage['app_config_sha256']
            and source_file(original_cfg / 'native-startup.env', private=True) == selectors().encode(),
            'Original External application configuration differs')
    application = app.decode('utf-8')
    require(application.splitlines().count(f'KAORI_PUBLIC_BASE_URL=https://{args.hostname}') == 1
            and application.splitlines().count(f'ADMIN_EMAIL={args.admin_email}') == 1
            and not any(line in application.splitlines() for line in (
                'KAORI_REPORT_NATIVE_ACTIVE=true', 'KAORI_ARCHIVE_NATIVE_ACTIVE=true',
                'REPORT_STORAGE_BACKEND=s3', 'ARCHIVE_STORAGE_BACKEND=s3',
            )), 'Recovery requires original hostname/admin and Local storage')
    redis_raw = source_file(custody / 'redis.env', private=True)
    match = re.fullmatch(rb'REDIS_PASSWORD=([A-Za-z0-9_-]{32,256})\n', redis_raw)
    require(match is not None and redis_raw == _provider_public_file(
        original_cfg / 'redis.env', owner=original_prepared['application_uid'], mode=0o600,
    ), 'Original independent Redis custody differs')
    assert match is not None
    return application, match.group(1).decode('ascii'), lineage, restore_raw


def prepare_external_recovery_candidate(
    args: argparse.Namespace, *, source_project: str, checkpoint_sha256: str, source_lock_fd: int,
) -> None:
    """Internal continuation; no CLI dispatch or authority publication."""
    require(source_lock_fd == 9 and PROJECT.fullmatch(source_project) is not None
            and source_project != args.target and re.fullmatch(r'[0-9a-f]{64}', checkpoint_sha256)
            and bool(args.external_postgres_input_dir and args.custody_dir)
            and not args.checkpoint and not args.postgres_image, 'Explicit External recovery custody required')
    local_docker()
    _, original_state = _external_authority_state(source_project)
    with ExitStack() as stack:
        _borrow_recovery_lock(stack, original_state, source_lock_fd)
        prepare(args, external_recovery=(source_project, checkpoint_sha256))


def prepare(args: argparse.Namespace, *, external_recovery: tuple[str, str] | None = None) -> None:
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
    authorized_target = getattr(args, 'authorized_install_target', None)
    cloud_install = getattr(args, 'cloud_install', False)
    if cloud_install or args.target == 'kaori-app-cloud':
        require(cloud_install and args.target == 'kaori-app-cloud'
                and authorized_target == args.target and os.geteuid() == 0
                and args.hostname == 'app.kaori.cloud' and args.image.startswith('ghcr.io/oxy7o/kaori@sha256:')
                and not (args.checkpoint or args.custody_dir or external_recovery)
                and not getattr(args, 'external_postgres_input_dir', None)
                and not getattr(args, 'local_port', None) and not getattr(args, 'customer_env', None)
                and not os.path.lexists(ROOT / 'deployment-bundle.json'),
                'Cloud installation requires the private bundled first-party checkout and exact target')
    if authorized_target is not None:
        require(os.geteuid() == 0 and authorized_target == args.target
                and (cloud_install or args.target.startswith('kaori-app-uat-')) and not args.checkpoint
                and not args.custody_dir and external_recovery is None,
                'Installation authorization is not valid for this target or action')
    instance = args.target.removeprefix('kaori-app-uat-')
    fresh_instance = (cloud_install or args.target.startswith('kaori-app-uat-')) and not (
        args.checkpoint or args.custody_dir or external_recovery
    )
    local_docker()
    local_port = getattr(args, 'local_port', None)
    if local_port is not None:
        require(fresh_instance and authorized_target == args.target and args.hostname == args.target + '.invalid',
                'Local HTTPS is restricted to a new guided application instance')
        engine = re.match(r'^([0-9]+)\.', run('docker', 'version', '--format', '{{.Server.Version}}'))
        require(engine is not None and int(engine.group(1)) >= 28,
                'Local HTTPS requires Docker Engine 28 or newer for loopback isolation')
        require_local_port(local_port)
    require_source(args.source, 'Exact clean checkout or verified deployment bundle required')
    if cloud_install:
        canonical(ROOT)
        require(ROOT.stat().st_uid == 0 and not (ROOT.stat().st_mode & 0o022)
                and not run('git', '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=all'),
                'Cloud installation requires a root-owned clean checkout')
    if os.path.lexists(ROOT / 'deployment-bundle.json'):
        require(args.target.startswith('kaori-app-uat-') and not args.checkpoint
                and not args.custody_dir and external_recovery is None,
                'Deployment bundle permits fresh isolated qualification only')
    customer_path = getattr(args, 'customer_env', None)
    customer = None
    projected_application = None
    if fresh_instance:
        raw = source_file(Path(customer_path), private=True).decode('utf-8') if customer_path else None
        customer, projected_application = customer_config(args.hostname, args.admin_email, raw, local_port=local_port)
    else:
        require(not customer_path, 'Customer ENV is admitted only for fresh isolated qualification')
    external_dir = getattr(args, 'external_postgres_input_dir', None)
    external = external_dir is not None
    require(not external or not (args.checkpoint or args.postgres_image)
            and bool(args.custody_dir) == (external_recovery is not None),
            'External fresh preparation refuses bundled image and recovery inputs')
    require(external_recovery is None or external, 'External recovery requires External profile')
    require(external or bool(args.postgres_image), 'Bundled PostgreSQL image required')
    images = (args.image, args.redis_image, args.provider_image)
    if not external:
        images = (*images, args.postgres_image)
    for image in images:
        require(DIGEST.fullmatch(image) is not None, 'Immutable local digest required')
    # Only a verified maintainer-pinned bundle can acquire missing images.
    # Checkout and unbound engineering paths retain the local-image boundary.
    if os.path.lexists(ROOT / 'deployment-bundle.json'):
        pinned = run(sys.executable, '-I', str(ROOT / 'scripts/setup/deployment_bundle.py'), 'plan').splitlines()
        if pinned != ['unbound']:
            require(len(pinned) == 6 and pinned[:3] == [args.source, args.release, args.image]
                    and pinned[4:] == [args.redis_image, args.provider_image]
                    and (external or pinned[3] == args.postgres_image), 'Installer release plan mismatch')
            missing = []
            for image in images:
                try:
                    run('docker', 'image', 'inspect', '--format', '{{.Id}}', image)
                except RuntimeError:
                    missing.append(image)
            if missing:
                print('Acquiring required installation images.')
                if os.getenv('KAORI_TECHNICAL_OUTPUT') == '1':
                    for image in missing:
                        print(image)
                if authorized_target is None:
                    expected = f'ACQUIRE {instance}' if fresh_instance else args.target
                    print(f'Type exactly: {expected}')
                    require(input('Confirmation: ') == expected, 'Image acquisition not confirmed')
                for image in missing:
                    run('docker', 'pull', image)
    for image in images:
        run('docker', 'image', 'inspect', '--format', '{{.Id}}', image)
    require(run('docker', 'image', 'inspect', '--format',
                '{{index .Config.Labels "org.opencontainers.image.revision"}}', args.image)
            == args.source, 'Application image revision mismatch')
    created = run('docker', 'image', 'inspect', '--format', '{{.Created}}', args.image)
    app_owner = image_user(args.image)
    postgres_owner = None if external else image_user(args.postgres_image, 'postgres')
    redis_owner = image_user(args.redis_image, 'redis')
    # Explicit named provider identity must exist in the reviewed image.
    bao_owner = image_user(args.provider_image, 'openbao')
    tls = Path(args.tls_dir)
    automatic_tls = args.tls_dir == 'auto'
    require(not automatic_tls or (
        fresh_instance
    ), 'Automatic PKI is limited to virgin native installation targets')
    pg_tls: dict[str, bytes] = {}
    bao_tls: dict[str, bytes] = {}
    proxy_tls: dict[str, dict[str, bytes]] = {}
    if automatic_tls:
        run('openssl', 'version')
    else:
        pg_tls, bao_tls, proxy_tls = read_internal_tls(tls, external)
    external_materials = external_preparation_inputs(Path(external_dir), args.target) if external else None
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
    require(not recovering or bool(args.custody_dir and (args.checkpoint or external_recovery)),
            'Recovery requires both checkpoint and independent custody')
    recovery_hash = ''
    restore_raw: bytes | None = None
    storage_materials: dict[str, dict[str, bytes]] = {}
    if external_recovery is not None:
        assert external_materials is not None
        source_project, recovery_hash = external_recovery
        application, redis, lineage, restore_raw = external_recovery_preparation_inputs(
            args, source_project, recovery_hash, external_materials,
        )
        runtime = ''
        replacement_fingerprints = []
        for scope in ('checkpoint', 'registration'):
            fingerprint = run('openssl', 'x509', '-in', str(tls / scope / 'client.crt'),
                              '-noout', '-fingerprint', '-sha256').partition('=')[2].replace(':', '').lower()
            require(re.fullmatch(r'[0-9a-f]{64}', fingerprint) is not None,
                    'Unqualified replacement certificate fingerprint')
            replacement_fingerprints.append(fingerprint)
        require(len(set(replacement_fingerprints + lineage['certificate_fingerprints'])) == 4,
                'External recovery requires distinct replacement leaves')
    elif recovering:
        application, runtime, redis, recovery_hash = recovery_inputs(args)
        storage_materials = storage_recovery_custody(Path(args.custody_dir), Path(args.checkpoint), application)
    else:
        application = projected_application if projected_application is not None else app_config(args.hostname, args.admin_email)
        runtime = '' if external else secrets.token_hex(32)
        redis = secrets.token_hex(32)
    if external_materials is not None:
        require(all(unquote(urlsplit(external_materials[0][name]).password or '') != redis
                    for name in EXTERNAL_DB_FILES), 'PostgreSQL and Redis credentials must be independent')
    native = selectors()
    if authorized_target is None:
        expected = f'CONFIRM {instance}' if fresh_instance else args.target
        print(f'Prepare application instance: {instance if fresh_instance else args.target}\nType exactly: {expected}')
        require(input('Confirmation: ') == expected, 'Target not confirmed')
    if external_recovery is not None:
        require(external_preparation_inputs(Path(external_dir), args.target) == external_materials
                and external_recovery_preparation_inputs(
                    args, source_project, recovery_hash, external_materials,
                ) == (application, redis, lineage, restore_raw)
                and all(verify_client_tls(tls / scope) == material for scope, material in proxy_tls.items())
                and verify_tls(tls / 'openbao', 'secret-store') == bao_tls,
                'External recovery custody changed before preparation')
    # Exclusive roots reserve the target. Any failure leaves partial state for
    # review, never automatic deletion, regeneration or overwrite.
    directory(cfg)
    directory(state)
    directory(release_root, 0o755)
    directory(state / 'deploy-state')
    write(state / 'deploy-state/host-prepare-pending', args.source + '\n')
    if automatic_tls:
        pg_tls, bao_tls, proxy_tls = generate_internal_tls(state, args.target, external)
    if local_port is not None:
        generate_local_web_tls(state, cfg, release_root, app_owner)
    directory(state / 'backups')
    directory(state / 'native-startup', owner=app_owner)
    directory(state / 'secret-store-audit', owner=bao_owner)
    directory(cfg / 'redis')
    directory(cfg / 'trust', 0o755)
    if not external:
        directory(cfg / 'postgres-tls')
    directory(cfg / 'secret-store', owner=bao_owner)
    directory(cfg / 'secret-store/tls', owner=bao_owner)
    if external_materials is not None:
        values, ca = external_materials
        write_external_postgres_inputs(cfg, args.target, values, ca, app_owner=app_owner,
                                       bao_owner=bao_owner, redis_password=redis)
    else:
        admin, migration, storage = (secrets.token_hex(32) for _ in range(3))
        require(len({admin, migration, runtime, redis, storage}) == 5, 'Independent root generation failed')
        write(cfg / 'postgres-admin.env', env_text({'POSTGRES_PASSWORD': admin}))
        write(cfg / 'postgres-migrate.env', env_text({
            'KAORI_DB_MIGRATION_URL': f'postgresql://kaori_migrator:{migration}@postgres:5432/kaori'}))
        write(cfg / 'postgres-runtime.input', env_text({'KAORI_RUNTIME_PASSWORD': runtime}), app_owner)
        write(cfg / 'secret-store.env', env_text({'BAO_PG_CONNECTION_URL':
              f'postgresql://kaori_secret_store:{storage}@postgres:5432/kaori_secret_store'
              '?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem'}))
        assert postgres_owner is not None
        for name, content in pg_tls.items():
            write(cfg / 'postgres-tls' / name, content, postgres_owner, 0o600 if name == 'server.key' else 0o644)
        # Initdb runs as postgres; bind source parent must be traversable by its UID.
        os.chown(cfg / 'postgres-tls', *postgres_owner)
    write(cfg / 'redis.env', env_text({'REDIS_PASSWORD': redis}), app_owner)
    write(cfg / 'redis/users.acl', 'user default on #' + hashlib.sha256(redis.encode()).hexdigest() +
          ' ~* &* +@all\n', redis_owner)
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
    if not external:
        write(cfg / 'secret-store/tls/postgres-ca.pem', pg_tls['ca.crt'], bao_owner, 0o644)
    write(cfg / 'trust/openbao-ca.crt', bao_tls['ca.crt'], mode=0o644)
    write(cfg / 'secret-store/openbao.hcl',
          (ROOT / 'deploy/server/secret-store/openbao.hcl.example').read_bytes(), bao_owner)
    if customer is not None:
        write(cfg / '.env', customer)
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
        'KAORI_POSTGRES_IMAGE': args.postgres_image or '',
        'KAORI_REDIS_IMAGE': args.redis_image,
        'KAORI_SECRET_STORE_IMAGE': args.provider_image,
    }
    if external:
        # Do not invent a bundled image, admin path, role or data volume to
        # satisfy the existing bundled Compose interpolation contract.
        for key in ('KAORI_POSTGRES_VOLUME', 'KAORI_POSTGRES_ADMIN_ENV_FILE',
                    'KAORI_POSTGRES_MIGRATION_ENV_FILE', 'KAORI_NATIVE_DB_INPUT_FILE',
                    'KAORI_NATIVE_POSTGRES_TLS_DIR', 'POSTGRES_USER', 'POSTGRES_DB', 'KAORI_POSTGRES_IMAGE'):
            values.pop(key)
        values['KAORI_POSTGRES_DEPLOYMENT_PROFILE'] = 'external'
        values['KAORI_BUNDLED_FRESH_BOOTSTRAP'] = 'false'
    if local_port is not None:
        values['KAORI_LOCAL_WEB_PORT'] = str(local_port)
    write(cfg / 'deploy.env', env_text(values))
    write(state / 'deploy-state/candidate-release.env', env_text({
        'KAORI_IMAGE': args.image, 'APP_VERSION': args.release[1:],
        'APP_BUILD_SHA': args.source, 'APP_BUILD_DATE': created}))
    # No activation, no active release receipt. The canonical preflight will
    # independently check the generated paths and Compose model.
    if external_materials is not None:
        write(state / 'deploy-state/external-postgres-host-prepared.json', json.dumps({
            'target': args.target, 'source': args.source, 'application_image': args.image,
            'application_uid': app_owner[0], 'provider_image': args.provider_image,
            'provider_user': f'{bao_owner[0]}:{bao_owner[1]}',
            'ca_sha256': hashlib.sha256(external_materials[1]).hexdigest(),
        }, sort_keys=True) + '\n')
    write(state / 'deploy-state/host-prepared', f'{args.target} {args.source} {args.image}\n')
    if recovering:
        write(state / 'deploy-state/host-recovery-intent', recovery_hash + '\n')
    if restore_raw is not None:
        # Preserve the independent DBA bytes exactly. The consumer verifies
        # their digest and the still-fenced source before any authority bind.
        write(state / 'deploy-state/external-postgres-dba-restore.json', restore_raw)
    (state / 'deploy-state/host-prepare-pending').unlink()
    if sys.stdout.isatty() and os.getenv('KAORI_TECHNICAL_OUTPUT') != '1':
        print('Host preparation completed. Private configuration is ready; services have not started.')
    else:
        print('NATIVE_HOST_PREPARED=PASS; private material created; no services started')
    if sys.stdout.isatty() and os.getenv('KAORI_TECHNICAL_OUTPUT') != '1':
        if external:
            print('External database configuration prepared.')
        print(f'Instance: {instance}; prepare independent recovery custody.')
    else:
        if external:
            print('EXTERNAL_POSTGRES=PREPARED_ONLY; normal lifecycle remains fenced pending integrated qualification')
        print(f'Target: {args.target}; retain independent recovery custody before install')


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == '--external-runtime-candidate-binding':
        try:
            parser = argparse.ArgumentParser(description='Read-only External pre-writer binding')
            parser.add_argument('--external-runtime-candidate-binding', action='store_true', required=True)
            for name in ('source-project', 'target', 'source', 'application-image', 'provider-image',
                         'redis-image', 'checkpoint-sha256'):
                parser.add_argument('--' + name, required=True)
            parser.add_argument('--replacement', nargs=2, required=True)
            parser.add_argument('--lifecycle-lock-fd', type=int, choices=(8,), required=True)
            parser.add_argument('--source-lock-fd', type=int, choices=(9,), required=True)
            args = vars(parser.parse_args())
            args.pop('external_runtime_candidate_binding')
            print(external_runtime_candidate_binding(**args))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('ABORT: External runtime candidate binding incomplete; preserve target.') from None
        return
    if len(sys.argv) > 1 and sys.argv[1] == '--external-negative-credential-phase':
        try:
            parser = argparse.ArgumentParser(description='External negative credential evidence')
            parser.add_argument('--external-negative-credential-phase', choices=('attempt', 'complete'), required=True)
            for name in ('source-project', 'target', 'source', 'application-image', 'provider-image',
                         'redis-image', 'checkpoint-sha256'):
                parser.add_argument('--' + name, required=True)
            parser.add_argument('--replacement', nargs=2, required=True)
            parser.add_argument('--lifecycle-lock-fd', type=int, choices=(8,), required=True)
            parser.add_argument('--source-lock-fd', type=int, choices=(9,), required=True)
            args = vars(parser.parse_args())
            args['phase'] = args.pop('external_negative_credential_phase')
            print(external_negative_credential_phase(**args))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('ABORT: External negative credential proof incomplete; preserve target.') from None
        return
    if len(sys.argv) > 1 and sys.argv[1] == '--external-continuity-phase':
        try:
            parser = argparse.ArgumentParser(description='External continuity evidence')
            parser.add_argument('--external-continuity-phase', choices=('attempt', 'restarted', 'complete'),
                                required=True)
            for name in ('source-project', 'target', 'source', 'application-image', 'provider-image',
                         'redis-image', 'checkpoint-sha256'):
                parser.add_argument('--' + name, required=True)
            parser.add_argument('--replacement', nargs=2, required=True)
            parser.add_argument('--lifecycle-lock-fd', type=int, choices=(8,), required=True)
            parser.add_argument('--source-lock-fd', type=int, choices=(9,), required=True)
            args = vars(parser.parse_args())
            args['phase'] = args.pop('external_continuity_phase')
            print(external_continuity_phase(**args))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('ABORT: External continuity incomplete; preserve target.') from None
        return
    if len(sys.argv) > 1 and sys.argv[1] == '--external-certificate-phase':
        try:
            parser = argparse.ArgumentParser(description='External certificate recovery evidence')
            parser.add_argument('--external-certificate-phase', choices=('plan', 'attempt', 'complete', 'proxy-verified'),
                                required=True)
            for name in ('source-project', 'target', 'source', 'application-image', 'provider-image',
                         'redis-image', 'checkpoint-sha256'):
                parser.add_argument('--' + name, required=True)
            parser.add_argument('--replacement', nargs=2, required=True)
            parser.add_argument('--lifecycle-lock-fd', type=int, choices=(8,), required=True)
            parser.add_argument('--source-lock-fd', type=int, choices=(9,), required=True)
            args = vars(parser.parse_args())
            args['phase'] = args.pop('external_certificate_phase')
            print(external_certificate_recovery_phase(**args))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('ABORT: External certificate recovery incomplete; preserve target.') from None
        return
    if len(sys.argv) > 1 and sys.argv[1] == '--external-material-phase':
        try:
            parser = argparse.ArgumentParser(description='Verify External recovery and material receipts')
            parser.add_argument('--external-material-phase', choices=('recheck', 'attempt', 'complete', 'verify'), required=True)
            for name in ('source-project', 'target', 'source', 'application-image', 'provider-image',
                         'redis-image', 'checkpoint-sha256'):
                parser.add_argument('--' + name, required=True)
            parser.add_argument('--lifecycle-lock-fd', type=int, choices=(8,), required=True)
            parser.add_argument('--source-lock-fd', type=int, choices=(9,), required=True)
            args = vars(parser.parse_args())
            args['phase'] = args.pop('external_material_phase')
            print(external_material_recovery_phase(**args))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('ABORT: External material recovery incomplete; preserve target.') from None
        return
    if len(sys.argv) > 1 and sys.argv[1] == '--external-recovery-authority-phase':
        try:
            parser = argparse.ArgumentParser(description='Admit External recovery authority')
            parser.add_argument('--external-recovery-authority-phase', choices=('candidate', 'publish'), required=True)
            for name in ('source-project', 'target', 'source', 'application-image', 'provider-image',
                         'redis-image', 'checkpoint-sha256'):
                parser.add_argument('--' + name, required=True)
            parser.add_argument('--lifecycle-lock-fd', type=int, choices=(8,), required=True)
            parser.add_argument('--source-lock-fd', type=int, choices=(9,), required=True)
            args = vars(parser.parse_args())
            args['phase'] = args.pop('external_recovery_authority_phase')
            evidence = sys.stdin.buffer.read(16385) if args['phase'] == 'publish' else b''
            result = external_recovery_authority_phase(**args, sql_evidence=evidence)
            if result:
                sys.stdout.buffer.write(result)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('ABORT: External recovery authority incomplete; preserve target.') from None
        return
    if len(sys.argv) > 1 and sys.argv[1] == '--external-instance-restore-phase':
        # Internal phase of the fenced recovery continuation, never public deploy dispatch.
        try:
            parser = argparse.ArgumentParser(description='Record External instance restore evidence')
            parser.add_argument('--external-instance-restore-phase', choices=('attempt', 'complete'), required=True)
            for name in ('source-project', 'target', 'source', 'application-image', 'provider-image',
                         'redis-image', 'checkpoint-sha256'):
                parser.add_argument('--' + name, required=True)
            parser.add_argument('--lifecycle-lock-fd', type=int, choices=(8,), required=True)
            parser.add_argument('--source-lock-fd', type=int, choices=(9,), required=True)
            args = vars(parser.parse_args())
            args['phase'] = args.pop('external_instance_restore_phase')
            external_instance_restore_phase(**args)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('ABORT: External instance restore incomplete; preserve target.') from None
        return
    if len(sys.argv) > 1 and sys.argv[1] == '--external-checkpoint-commit':
        # Internal handoff from the fenced source-only capture continuation.
        try:
            parser = argparse.ArgumentParser(description='Commit stopped external paired checkpoint evidence')
            parser.add_argument('--external-checkpoint-commit', action='store_true')
            for name in ('project', 'target', 'source', 'application-image', 'provider-image', 'redis-image'):
                parser.add_argument('--' + name, required=True)
            parser.add_argument('--certificate-fingerprints', nargs=2, required=True)
            parser.add_argument('--lifecycle-lock-fd', type=int, choices=(8,), required=True)
            args = vars(parser.parse_args())
            del args['external_checkpoint_commit']
            print('EXTERNAL_PAIRED_CHECKPOINT_SHA256=' + commit_external_paired_checkpoint(**args))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('ABORT: external checkpoint incomplete; preserve source custody.') from None
        return
    if len(sys.argv) > 1 and sys.argv[1] == '--external-authority-phase':
        # Internal host phase, not an installation or profile selector.
        try:
            parser = argparse.ArgumentParser(description='Bind admitted external PostgreSQL authority')
            parser.add_argument('--external-authority-phase', choices=('pre-init', 'recheck-pre-init', 'post-init', 'recheck-recovery'),
                                required=True)
            for name in ('target', 'source', 'provider-image', 'provider-user'):
                parser.add_argument('--' + name, required=True)
            parser.add_argument('--application-uid', type=int, required=True)
            parser.add_argument('--lifecycle-lock-fd', type=int, choices=(8,))
            args = parser.parse_args()
            preinit = _unique_json(sys.stdin.buffer.read(16385)) if args.external_authority_phase in ('pre-init', 'recheck-pre-init') else None
            bind_external_deployment_authority(
                target=args.target, source=args.source, provider_image=args.provider_image,
                provider_user=args.provider_user, application_uid=args.application_uid,
                phase=args.external_authority_phase, preinit=preinit, lifecycle_lock_fd=args.lifecycle_lock_fd,
            )
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit('ABORT: external PostgreSQL authority incomplete; preserve target.') from None
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('target', 'image', 'source', 'release', 'redis-image',
                 'provider-image', 'tls-dir', 'hostname', 'admin-email'):
        parser.add_argument('--' + name, required=True)
    database = parser.add_mutually_exclusive_group(required=True)
    database.add_argument('--postgres-image')
    database.add_argument('--external-postgres-input-dir')
    parser.add_argument('--checkpoint')
    parser.add_argument('--custody-dir')
    parser.add_argument('--customer-env')
    parser.add_argument('--authorized-install-target', help=argparse.SUPPRESS)
    parser.add_argument('--cloud-install', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--local-port', type=int)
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
