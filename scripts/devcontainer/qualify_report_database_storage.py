"""Disposable real PostgreSQL/MinIO Report adapter qualification (#5788).

Trusted local Docker host only. Explicit locally available trusted images;
no pulls, existing mounts, ports, deployment credentials or profile changes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = '/tmp/kaori-report-fixture'
MARKERS = (
    'ENCRYPTED_POSTGRESQL', 'LOCAL_ARTIFACT', 'CANONICAL_CANDIDATE_TASK',
    'ACTUAL_BROKER_DISPATCH', 'CANONICAL_COMMITTED_PROOF', 'REAL_S3_CANDIDATE_READBACK',
    'INITIAL_ACTIVATION_PREFLIGHT', 'ACTIVE_JOB_PREFLIGHT_DENIED',
    'HISTORICAL_S3_PREFLIGHT_DENIED',
    'S3_WRITE_AND_LOCAL_READ', 'S3_CONSUMER_CONVERGENCE', 'LOCAL_WRITE_RETAINED_S3_READ',
    'RETAINED_READER_CONSUMER_CONVERGENCE', 'S3_STRICT_READINESS',
    'RETAINED_READER_STRICT_READINESS', 'S3_RECURRENT_PROFILE_READINESS', 'WRONG_REVISION_DENIED',
    'WRONG_KEYRING_DENIED', 'RECOVERY_LOCAL_CHECKPOINT', 'RECOVERY_POSTGRES_RESTORE',
    'RECOVERY_RETAINED_READER', 'RECOVERY_WRONG_KEYRING_DENIED',
    'ARTIFACT_CLEANUP', 'REPORT_DATABASE_ADAPTER_QUALIFICATION',
)


COMMITTED_MARKERS = (
    'INDEPENDENT_CANDIDATE_PROOF', 'PAIRED_LOCAL_AUTHORITY', 'LOCAL_REPORT_ARCHIVE_READBACK',
    'ENV_FREE_LOCAL_WORKER_CONVERGENCE', 'COMMITTED_S3_REPORT_ARCHIVE_READBACK',
    'RETAINED_LOCAL_READBACK', 'ENV_FREE_S3_WORKER_CONVERGENCE', 'COMMITTED_ROLLBACK',
    'ENV_FREE_WORKER_CONVERGENCE', 'COMMITTED_DOMAIN_POLICY',
    'COMMITTED_STORAGE_FIXTURE',
)


def run(args, *, data=b'', env=None, timeout=60):
    return subprocess.run(args, input=data, env=env, capture_output=True, check=False, timeout=timeout)


def checked(args, *, data=b'', env=None, timeout=60):
    result = run(args, data=data, env=env, timeout=timeout)
    if result.returncode != 0:
        raise ValueError('Fixture operation failed')
    return result.stdout


def require(condition):
    if not condition:
        raise ValueError('Fixture isolation or evidence failed')


def image_id(ref):
    # Resolve an explicit trusted local reference once; execute by immutable
    # image ID, not a mutable tag. Never invoke docker pull.
    value = checked(['docker', 'image', 'inspect', '--format', '{{.Id}}', ref]).decode().strip()
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', value) is not None)
    return value


def certificates(directory):
    ca = directory / 'ca.crt'
    ca_key = directory / 'ca.key'
    certs = directory / 'certs'
    certs.mkdir()
    key = certs / 'private.key'
    csr = directory / 'server.csr'
    cert = certs / 'public.crt'
    ext = directory / 'server.ext'
    ext.write_text('basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n'
                   'subjectAltName=DNS:fixture-s3,DNS:fixture-archive-s3\n', encoding='ascii')
    checked(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
             '-keyout', str(ca_key), '-out', str(ca), '-days', '1',
             '-subj', '/CN=KAORI disposable Report CA',
             '-addext', 'basicConstraints=critical,CA:TRUE',
             '-addext', 'keyUsage=critical,keyCertSign,cRLSign'])
    checked(['openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes',
             '-keyout', str(key), '-out', str(csr), '-subj', '/CN=fixture-s3'])
    checked(['openssl', 'x509', '-req', '-in', str(csr), '-CA', str(ca),
             '-CAkey', str(ca_key), '-CAcreateserial', '-out', str(cert),
             '-days', '1', '-extfile', str(ext)])
    checked(['openssl', 'verify', '-purpose', 'sslserver', '-verify_hostname', 'fixture-s3',
             '-CAfile', str(ca), str(cert)])
    return ca, certs


def await_ready(args):
    deadline = time.monotonic() + 90
    while True:
        if run(args, timeout=10).returncode == 0:
            return
        require(time.monotonic() < deadline)
        time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-image', required=True, help='Trusted local KAORI development image reference/ID')
    parser.add_argument('--postgres-image', required=True, help='Trusted local PostgreSQL 16 image reference/ID')
    parser.add_argument('--s3-image', required=True, help='Trusted local MinIO server image reference/ID')
    parser.add_argument('--redis-image', required=True, help='Trusted local Redis 7 server image reference/ID')
    parser.add_argument('--committed', action='store_true', help='Qualify durable Report/Archive selectors with separate providers')
    args = parser.parse_args()
    markers = COMMITTED_MARKERS if args.committed else MARKERS
    stage = 'LOCAL_IMAGES'
    network = None
    containers = []
    passed = False
    cleanup_ok = True
    suffix = uuid4().hex
    name = 'kaori-report-fixture-' + suffix
    try:
        app_image, postgres_image, s3_image, redis_image = map(
            image_id, (args.app_image, args.postgres_image, args.s3_image, args.redis_image),
        )
        stage = 'TRACKED_SOURCE'
        revision = checked(['git', '-C', str(ROOT), 'rev-parse', 'HEAD']).decode().strip()
        require(re.fullmatch(r'[a-f0-9]{40}', revision) is not None)
        checked(['git', '-C', str(ROOT), 'diff', '--quiet', 'HEAD', '--',
                 'scripts/devcontainer/qualify_report_database_storage.py',
                 'scripts/devcontainer/report_database_fixture.py',
                 'scripts/devcontainer/report_database_fixture_worker.py',
                 'scripts/devcontainer/committed_storage_fixture.py'])
        print('FIXTURE_RUN_ID=' + suffix, flush=True)
        print('FIXTURE_SOURCE_SHA=' + revision, flush=True)
        print('FIXTURE_APP_IMAGE_ID=' + app_image, flush=True)
        print('FIXTURE_POSTGRES_IMAGE_ID=' + postgres_image, flush=True)
        print('FIXTURE_S3_IMAGE_ID=' + s3_image, flush=True)
        print('FIXTURE_REDIS_IMAGE_ID=' + redis_image, flush=True)
        inputs = {'db_password': secrets.token_hex(24), 'recovery_password': secrets.token_hex(24),
                  'access_key': secrets.token_hex(16), 'secret_key': secrets.token_hex(24)}
        if args.committed:
            inputs.update(archive_access_key=secrets.token_hex(16), archive_secret_key=secrets.token_hex(24))
        stage = 'INTERNAL_NETWORK'
        network_id = checked(['docker', 'network', 'create', '--internal', '--driver', 'bridge',
                              '--label', 'kaori.disposable=' + suffix, name]).decode().strip()
        require(re.fullmatch(r'[a-f0-9]{64}', network_id) is not None)
        network = network_id
        row = json.loads(checked(['docker', 'network', 'inspect', network]))[0]
        require(row['Internal'] is True and row['Driver'] == 'bridge' and not row['Containers'])

        def create(alias, options, image, command, env=None):
            cid = checked(['docker', 'create', '--pull', 'never', '--name', name + '-' + alias,
                           '--network', name, '--network-alias', alias,
                           '--label', 'kaori.disposable=' + suffix,
                           '--security-opt', 'no-new-privileges:true', *options,
                           image, *command], env=env).decode().strip()
            require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None)
            containers.append(cid)
            row = json.loads(checked(['docker', 'inspect', '--type', 'container', cid]))[0]
            host = row['HostConfig']
            require(not host['Privileged'] and not host.get('PortBindings')
                    and not host.get('PublishAllPorts')
                    and host['NetworkMode'] in {name, network}
                    and all(m['Type'] == 'tmpfs' for m in row['Mounts']))
            return cid

        with tempfile.TemporaryDirectory(prefix='kaori-report-fixture-') as tmp:
            directory = Path(tmp)
            stage = 'SYNTHETIC_TLS'
            ca, certs = certificates(directory)
            stage = 'DISPOSABLE_PROVIDERS'
            pg_env = {**os.environ, 'POSTGRES_USER': 'fixture', 'POSTGRES_DB': 'fixture',
                      'POSTGRES_PASSWORD': inputs['db_password']}
            pg = create('fixture-db', [
                '--tmpfs', '/var/lib/postgresql/data:rw,nosuid,size=256m',
                '-e', 'POSTGRES_USER', '-e', 'POSTGRES_DB', '-e', 'POSTGRES_PASSWORD',
            ], postgres_image, [], env=pg_env)
            recovery_env = {**pg_env, 'POSTGRES_PASSWORD': inputs['recovery_password']}
            recovery_pg = create('fixture-recovery-db', [
                '--tmpfs', '/var/lib/postgresql/data:rw,nosuid,size=256m',
                '-e', 'POSTGRES_USER', '-e', 'POSTGRES_DB', '-e', 'POSTGRES_PASSWORD',
            ], postgres_image, [], env=recovery_env)
            require(recovery_pg != pg)
            s3_env = {**os.environ, 'MINIO_ROOT_USER': inputs['access_key'],
                      'MINIO_ROOT_PASSWORD': inputs['secret_key']}
            s3 = create('fixture-s3', [
                '--user', '0:0', '--tmpfs', '/data:rw,nosuid,size=2g',
                '-e', 'MINIO_ROOT_USER', '-e', 'MINIO_ROOT_PASSWORD',
                '--entrypoint', 'minio',
            ], s3_image, ['server', '/data', '--certs-dir', '/certs',
                          '--address', ':9000', '--console-address', ':9001'], env=s3_env)
            checked(['docker', 'cp', str(certs), s3 + ':/certs'])
            archive_s3 = None
            if args.committed:
                archive_env = {**os.environ, 'MINIO_ROOT_USER': inputs['archive_access_key'],
                               'MINIO_ROOT_PASSWORD': inputs['archive_secret_key']}
                archive_s3 = create('fixture-archive-s3', [
                    '--user', '0:0', '--tmpfs', '/data:rw,nosuid,size=2g',
                    '-e', 'MINIO_ROOT_USER', '-e', 'MINIO_ROOT_PASSWORD',
                    '--entrypoint', 'minio',
                ], s3_image, ['server', '/data', '--certs-dir', '/certs',
                              '--address', ':9000', '--console-address', ':9001'], env=archive_env)
                checked(['docker', 'cp', str(certs), archive_s3 + ':/certs'])
            redis = create('fixture-redis', [
                '--tmpfs', '/data:rw,nosuid,size=128m',
            ], redis_image, ['redis-server', '--save', '', '--appendonly', 'no'])
            checked(['docker', 'start', pg, recovery_pg, s3, redis, *([archive_s3] if archive_s3 else [])])
            stage = 'ISOLATED_APPLICATION'
            app = create('fixture-app', [
                '--user', '1000:1000', '--read-only', '--cap-drop', 'ALL',
                '--tmpfs', '/tmp:rw,exec,nosuid,size=768m,mode=1777',
                '--entrypoint', '/bin/sh', '--workdir', '/tmp',
                '-e', 'KAORI_CONFIG_ENV_MODE=process', '-e', 'APP_ENV=testing',
                '-e', 'PYTHONDONTWRITEBYTECODE=1',
            ], app_image, ['-c', 'exec sleep infinity'])
            checked(['docker', 'start', app])
            checked(['docker', 'exec', app, 'mkdir', '-p', PRIVATE + '/source'])
            checked(['docker', 'exec', '-i', app, '/bin/sh', '-ec', 'cat > "$1"', 'fixture',
                     PRIVATE + '/ca.crt'], data=ca.read_bytes())
            archive = directory / 'source.tar'
            with archive.open('wb') as output:
                result = subprocess.run(['git', '-C', str(ROOT), 'archive', revision, 'app', 'scripts'],
                                        stdout=output, stderr=subprocess.PIPE, check=False, timeout=120)
                require(result.returncode == 0)
            with archive.open('rb') as source:
                result = subprocess.run(['docker', 'exec', '-i', app, 'tar', '-xf', '-',
                                         '-C', PRIVATE + '/source'], stdin=source,
                                        capture_output=True, check=False, timeout=120)
                require(result.returncode == 0)
            stage = 'PROVIDER_READINESS'
            await_ready(['docker', 'exec', redis, 'redis-cli', 'ping'])
            require(checked(['docker', 'exec', redis, 'redis-cli', 'ping']).strip() == b'PONG')
            require(re.search(rb'v=7\.', checked(['docker', 'exec', redis, 'redis-server', '--version'])) is not None)
            await_ready(['docker', 'exec', pg, 'pg_isready', '-h', '127.0.0.1', '-U', 'fixture', '-d', 'fixture'])
            await_ready(['docker', 'exec', recovery_pg, 'pg_isready', '-h', '127.0.0.1', '-U', 'fixture', '-d', 'fixture'])
            version = checked(['docker', 'exec', pg, 'postgres', '--version']).decode().strip()
            require(re.search(r'PostgreSQL\) 16\.', version) is not None)
            await_ready(['docker', 'exec', app, 'curl', '--noproxy', '*', '--fail', '--silent',
                         '--cacert', PRIVATE + '/ca.crt', 'https://fixture-s3:9000/minio/health/ready'])
            if archive_s3:
                await_ready(['docker', 'exec', app, 'curl', '--noproxy', '*', '--fail', '--silent',
                             '--cacert', PRIVATE + '/ca.crt', 'https://fixture-archive-s3:9000/minio/health/ready'])
            inspected = json.loads(checked(['docker', 'network', 'inspect', network]))[0]
            require(inspected['Internal'] is True and set(inspected['Containers']) == set(containers))
            for cid in containers:
                info = json.loads(checked(['docker', 'inspect', '--type', 'container', cid]))[0]
                require(set(info['NetworkSettings']['Networks']) == {name}
                        and all(m['Type'] == 'tmpfs' for m in info['Mounts'])
                        and not any((info['NetworkSettings'].get('Ports') or {}).values()))
            print('DISPOSABLE_PROVIDER_ISOLATION=PASS', flush=True)
            def run_phase(arguments, data=b''):
                result = run(['docker', 'exec', '-i', '-w', PRIVATE + '/source', app,
                              'python', '-m', ('scripts.devcontainer.committed_storage_fixture' if args.committed
                                               else 'scripts.devcontainer.report_database_fixture'), *arguments],
                             data=data, timeout=720)
                lines = result.stdout.decode('utf-8', errors='replace').splitlines()
                for marker in markers:
                    if marker + '=PASS' in lines:
                        print(marker + '=PASS', flush=True)
                if result.returncode != 0:
                    failures = [line for line in lines if re.fullmatch(
                        r'(?:REPORT_DATABASE_ADAPTER_QUALIFICATION|COMMITTED_STORAGE_FIXTURE)=FAIL stage=[A-Z0-9_]+', line)]
                    if failures:
                        print(failures[-1], flush=True)
                require(result.returncode == 0)
                return set(lines)

            stage = 'ADAPTER_QUALIFICATION'
            lines = run_phase([], json.dumps(inputs).encode())
            if args.committed:
                require(all(marker + '=PASS' in lines for marker in markers))
                passed = True
            else:
                require('RECOVERY_LOCAL_CHECKPOINT=PASS' in lines)
                stage = 'RECOVERY_POSTGRES_RESTORE'
                # PostgreSQL 16 client tooling comes from the pinned provider image,
                # not the development image's possibly older client. Dump bytes are
                # synthetic and remain in process memory, never printed or exported.
                empty = checked(['docker', 'exec', recovery_pg, 'psql', '-X', '-At',
                                 '-U', 'fixture', '-d', 'fixture', '-c',
                                 "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"])
                require(empty.strip() == b'0')
                dump = checked(['docker', 'exec', pg, 'pg_dump', '-U', 'fixture', '-d', 'fixture',
                                '--format=custom', '--no-owner', '--no-privileges'], timeout=120)
                require(dump.startswith(b'PGDMP'))
                checked(['docker', 'exec', '-i', recovery_pg, 'pg_restore', '-U', 'fixture', '-d', 'fixture',
                         '--exit-on-error', '--single-transaction', '--no-owner', '--no-privileges'],
                        data=dump, timeout=120)
                del dump
                checked(['docker', 'stop', pg], timeout=60)
                require(checked(['docker', 'inspect', '--format', '{{.State.Running}}', pg]).strip() == b'false')
                print('RECOVERY_POSTGRES_RESTORE=PASS', flush=True)
                lines.add('RECOVERY_POSTGRES_RESTORE=PASS')
                stage = 'RECOVERY_ADAPTER_QUALIFICATION'
                lines.update(run_phase(['--recover']))
                require(all(marker + '=PASS' in lines for marker in MARKERS))
                passed = True
    except Exception:
        print('DISPOSABLE_REPORT_DATABASE_QUALIFICATION=FAIL stage=' + stage, flush=True)
    finally:
        for cid in reversed(containers):
            try:
                cleanup_ok = run(['docker', 'rm', '-f', '-v', cid]).returncode == 0 and cleanup_ok
            except Exception:
                cleanup_ok = False
        if network:
            try:
                cleanup_ok = run(['docker', 'network', 'rm', network]).returncode == 0 and cleanup_ok
            except Exception:
                cleanup_ok = False
    if not cleanup_ok:
        print('DISPOSABLE_REPORT_DATABASE_QUALIFICATION=FAIL stage=RESOURCE_CLEANUP', flush=True)
    if not passed or not cleanup_ok:
        raise SystemExit(1)
    print(('DISPOSABLE_COMMITTED_STORAGE_QUALIFICATION' if args.committed else
           'DISPOSABLE_REPORT_DATABASE_QUALIFICATION') + '=PASS', flush=True)


if __name__ == '__main__':
    main()
