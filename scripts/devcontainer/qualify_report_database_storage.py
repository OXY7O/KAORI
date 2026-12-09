"""Disposable real PostgreSQL/MinIO Report adapter qualification (#5788).

Trusted local Docker host only. Explicit locally available trusted images;
no pulls, existing mounts, ports, deployment credentials or profile changes.
"""

from __future__ import annotations

import argparse
import hashlib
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
PRIVATE = '/run/kaori-report-fixture'
CLIENT_WORKSPACE = '/run/kaori-report-client'
APP_WORKSPACE = f'{PRIVATE}:rw,exec,nosuid,nodev,size=768m,uid=1000,gid=1000,mode=0700'
MC_WORKSPACE = f'{CLIENT_WORKSPACE}:rw,noexec,nosuid,nodev,size=32m,uid=1000,gid=1000,mode=0700'
MC_CONFIG = CLIENT_WORKSPACE + '/mc'
MARKERS = (
    'ENCRYPTED_POSTGRESQL',
    'LOCAL_ARTIFACT',
    'CANONICAL_CANDIDATE_TASK',
    'ACTUAL_BROKER_DISPATCH',
    'CANONICAL_COMMITTED_PROOF',
    'REAL_S3_CANDIDATE_READBACK',
    'INITIAL_ACTIVATION_PREFLIGHT',
    'ACTIVE_JOB_PREFLIGHT_DENIED',
    'HISTORICAL_S3_PREFLIGHT_DENIED',
    'S3_WRITE_AND_LOCAL_READ',
    'S3_CONSUMER_CONVERGENCE',
    'LOCAL_WRITE_RETAINED_S3_READ',
    'RETAINED_READER_CONSUMER_CONVERGENCE',
    'S3_STRICT_READINESS',
    'RETAINED_READER_STRICT_READINESS',
    'S3_RECURRENT_PROFILE_READINESS',
    'WRONG_REVISION_DENIED',
    'WRONG_KEYRING_DENIED',
    'RECOVERY_LOCAL_CHECKPOINT',
    'RECOVERY_POSTGRES_RESTORE',
    'RECOVERY_RETAINED_READER',
    'RECOVERY_WRONG_KEYRING_DENIED',
    'ARTIFACT_CLEANUP',
    'REPORT_DATABASE_ADAPTER_QUALIFICATION',
)


COMMITTED_MARKERS = (
    'INDEPENDENT_CANDIDATE_PROOF',
    'PAIRED_LOCAL_AUTHORITY',
    'LOCAL_REPORT_ARCHIVE_READBACK',
    'ENV_FREE_LOCAL_WORKER_CONVERGENCE',
    'CROSS_PROCESS_STORAGE_LOCK_CONTENTION',
    'DURABLE_STORAGE_FENCE_DENIAL',
    'FENCED_CANONICAL_PRODUCERS_DENIED',
    'COMMITTED_FENCE_RECOVERY',
    'COMMITTED_S3_REPORT_ARCHIVE_READBACK',
    'STALE_STORAGE_PROOF_AND_ACTIVE_ESTATE_DENIED',
    'RETAINED_LOCAL_READBACK',
    'ENV_FREE_S3_WORKER_CONVERGENCE',
    'COMMITTED_ROLLBACK',
    'ENV_FREE_WORKER_CONVERGENCE',
    'CANONICAL_REPORT_GENERATION_DOWNLOAD',
    'COMMITTED_DOMAIN_POLICY',
    'INDEPENDENT_CREDENTIAL_ROTATION_AND_REPIN',
    'ROTATED_CREDENTIAL_ROLLBACK',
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
    ext.write_text(
        'basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n'
        'subjectAltName=DNS:fixture-s3,DNS:fixture-archive-s3\n',
        encoding='ascii',
    )
    checked(
        [
            'openssl',
            'req',
            '-x509',
            '-newkey',
            'rsa:2048',
            '-nodes',
            '-keyout',
            str(ca_key),
            '-out',
            str(ca),
            '-days',
            '1',
            '-subj',
            '/CN=KAORI disposable Report CA',
            '-addext',
            'basicConstraints=critical,CA:TRUE',
            '-addext',
            'keyUsage=critical,keyCertSign,cRLSign',
        ]
    )
    checked(
        [
            'openssl',
            'req',
            '-new',
            '-newkey',
            'rsa:2048',
            '-nodes',
            '-keyout',
            str(key),
            '-out',
            str(csr),
            '-subj',
            '/CN=fixture-s3',
        ]
    )
    checked(
        [
            'openssl',
            'x509',
            '-req',
            '-in',
            str(csr),
            '-CA',
            str(ca),
            '-CAkey',
            str(ca_key),
            '-CAcreateserial',
            '-out',
            str(cert),
            '-days',
            '1',
            '-extfile',
            str(ext),
        ]
    )
    checked(
        ['openssl', 'verify', '-purpose', 'sslserver', '-verify_hostname', 'fixture-s3', '-CAfile', str(ca), str(cert)]
    )
    return ca, certs


def await_ready(args):
    deadline = time.monotonic() + 90
    while True:
        if run(args, timeout=10).returncode == 0:
            return
        require(time.monotonic() < deadline)
        time.sleep(1)


def provision_fixture_identities(mc, ca, inputs):
    """Provision separate scoped writers only on the two disposable providers."""
    config = MC_CONFIG
    checked(['docker', 'exec', mc, 'mkdir', '-p', config + '/certs/CAs'])
    checked(
        [
            'docker',
            'exec',
            '-i',
            mc,
            '/bin/sh',
            '-ec',
            'umask 077; cat > "$1"',
            'fixture',
            config + '/certs/CAs/fixture.crt',
        ],
        data=ca.read_bytes(),
    )
    command = ['docker', 'exec', mc, 'mc', '--config-dir', config]
    for domain, endpoint, bucket, prefix, access, secret in (
        ('report', 'https://fixture-s3:9000', 'fixture-reports', 'reports', inputs['access_key'], inputs['secret_key']),
        (
            'archive',
            'https://fixture-archive-s3:9000',
            'fixture-archives',
            'archives',
            inputs['archive_access_key'],
            inputs['archive_secret_key'],
        ),
    ):
        checked([*command, 'alias', 'set', domain, endpoint, access, secret, '--api', 'S3v4', '--path', 'on'])
        policy = json.dumps(
            {
                'Version': '2012-10-17',
                'Statement': [
                    {
                        'Effect': 'Allow',
                        'Action': ['s3:ListBucket', 's3:GetBucketLocation'],
                        'Resource': ['arn:aws:s3:::' + bucket],
                    },
                    {
                        'Effect': 'Allow',
                        'Action': ['s3:GetObject', 's3:PutObject', 's3:DeleteObject'],
                        'Resource': ['arn:aws:s3:::' + bucket + '/' + prefix + '/*'],
                    },
                ],
            }
        ).encode()
        policy_path = f'{CLIENT_WORKSPACE}/{domain}-rotation-policy.json'
        checked(
            ['docker', 'exec', '-i', mc, '/bin/sh', '-ec', 'umask 077; cat > "$1"', 'fixture', policy_path], data=policy
        )
        policy_name = 'fixture-' + domain + '-rotation'
        user = inputs[domain + '_rotated_access_key']
        checked([*command, 'admin', 'policy', 'create', domain, policy_name, policy_path])
        checked([*command, 'admin', 'user', 'add', domain, user, inputs[domain + '_rotated_secret_key']])
        checked([*command, 'admin', 'policy', 'attach', domain, policy_name, '--user', user])


def qualify_offline_archive(revision, pg, recovery_pg, redis, app, mc, ca, inputs):
    """Use canonical catalog query, independent provider identity and stopped DB/broker."""
    query = checked(['git', '-C', str(ROOT), 'show', revision + ':deploy/server/archive-recovery-catalog.sql']).decode()
    raw = checked(
        [
            'docker',
            'exec',
            pg,
            'psql',
            '-X',
            '-At',
            '-v',
            'ON_ERROR_STOP=1',
            '-U',
            'fixture',
            '-d',
            'fixture',
            '-c',
            query,
        ]
    )
    catalog = json.loads(raw)
    rows = [row for row in catalog['archives'] if row['backend'] == 's3']
    require(catalog['schema_version'] == 1 and len(rows) == 2)
    ca_bytes = ca.read_bytes()
    ca_digest = hashlib.sha256(ca_bytes).hexdigest()
    for row in rows:
        require(row['binding']['domain'] == 'archive' and row['supplements'])
        require(re.fullmatch(r'[a-f0-9-]{36}', row['id']) is not None)
        require(row['ca_sha256'] == ca_digest)
    require(len({row['binding']['revision'] for row in rows}) == 1)
    target = {
        'endpoint_url': 'https://fixture-archive-s3:9000',
        'bucket': 'fixture-archives',
        'region': 'us-east-1',
        'prefix': 'archives',
        'force_path_style': True,
    }
    require(all(row['locator'].get('s3_' + key) == value for row in rows for key, value in target.items()))
    reader = {
        **target,
        'schema_version': 1,
        'domain': 'archive',
        'ca_sha256': ca_digest,
        'access_key_id': secrets.token_hex(16),
        'secret_access_key': secrets.token_hex(24),
    }
    require(len({*inputs.values(), reader['access_key_id'], reader['secret_access_key']}) == len(inputs) + 2)

    # Reuse the isolated client and the Archive admin alias; no runtime pair is exported.
    reader_policy_path = f'{CLIENT_WORKSPACE}/archive-reader-policy.json'
    command = ['docker', 'exec', mc, 'mc', '--config-dir', MC_CONFIG]
    policy = json.dumps(
        {
            'Version': '2012-10-17',
            'Statement': [
                {
                    'Effect': 'Allow',
                    'Action': ['s3:GetObject'],
                    'Resource': ['arn:aws:s3:::fixture-archives/archives/*'],
                }
            ],
        }
    ).encode()
    checked(
        [
            'docker',
            'exec',
            '-i',
            mc,
            '/bin/sh',
            '-ec',
            'umask 077; cat > "$1"',
            'fixture',
            reader_policy_path,
        ],
        data=policy,
    )
    checked([*command, 'admin', 'policy', 'create', 'archive', 'fixture-recovery', reader_policy_path])
    checked([*command, 'admin', 'user', 'add', 'archive', reader['access_key_id'], reader['secret_access_key']])
    checked([*command, 'admin', 'policy', 'attach', 'archive', 'fixture-recovery', '--user', reader['access_key_id']])

    custody = PRIVATE + '/offline-recovery'
    checked(['docker', 'exec', app, '/bin/sh', '-ec', 'umask 077; mkdir "$1"', 'fixture', custody])

    def private_file(name, content):
        checked(
            ['docker', 'exec', '-i', app, '/bin/sh', '-ec', 'umask 077; cat > "$1"', 'fixture', custody + '/' + name],
            data=content,
        )

    checkpoint_format = b'native-server-v2\n'
    private_file('archive-recovery-catalog.json', raw)
    private_file('checkpoint-format', checkpoint_format)
    private_file(
        'SHA256SUMS',
        (
            hashlib.sha256(checkpoint_format).hexdigest()
            + '  checkpoint-format\n'
            + hashlib.sha256(raw).hexdigest()
            + '  archive-recovery-catalog.json\n'
        ).encode(),
    )
    private_file('reader.json', json.dumps(reader).encode())
    private_file('ca.crt', ca_bytes)

    # Neither application PostgreSQL instance nor the broker can service recovery.
    checked(['docker', 'stop', pg, recovery_pg, redis], timeout=90)
    for cid in (pg, recovery_pg, redis):
        require(checked(['docker', 'inspect', '--format', '{{.State.Running}}', cid]).strip() == b'false')
    for row in rows:
        result = checked(
            [
                'docker',
                'exec',
                '-w',
                PRIVATE + '/source',
                app,
                'python',
                '-m',
                'app.artifact_storage.offline_archive_recovery',
                '--catalog',
                custody + '/archive-recovery-catalog.json',
                '--reader',
                custody + '/reader.json',
                '--archive-id',
                row['id'],
                '--output',
                custody + '/recovered-' + row['id'],
                '--ca',
                custody + '/ca.crt',
            ],
            timeout=180,
        )
        count = 2 + len(row['supplements'])
        require(
            result.decode().strip()
            == f'ARCHIVE_OFFLINE_RECOVERY=PASS; verified_objects={count}; database_unchanged=true'
        )

    # Prove provider authorization, not merely that the CLI avoids mutation.
    # All keys are disposable; the deletion target is deliberately nonexistent.
    probe = """
import json
import os
import sys
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
reader = json.load(sys.stdin)
for key in tuple(os.environ):
    if key.startswith('AWS_') or key.lower() in {'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', 'boto_config'}:
        os.environ.pop(key, None)
client = boto3.client(
    's3', endpoint_url=reader['endpoint_url'], region_name=reader['region'],
    aws_access_key_id=reader['access_key_id'], aws_secret_access_key=reader['secret_access_key'],
    verify=sys.argv[1], config=Config(s3={'addressing_style': 'path'}, proxies={}, connect_timeout=2,
                                    read_timeout=3, retries={'total_max_attempts': 1}),
)
try:
    client.head_object(Bucket=reader['bucket'], Key=sys.argv[2])
    for operation in (lambda: client.put_object(Bucket=reader['bucket'], Key=sys.argv[3], Body=b'fixture'),
                      lambda: client.delete_object(Bucket=reader['bucket'], Key=sys.argv[3])):
        try:
            operation()
        except ClientError as exc:
            if exc.response['Error']['Code'] != 'AccessDenied':
                raise
        else:
            raise ValueError('Recovery reader unexpectedly has mutation permission')
finally:
    client.close()
"""
    checked(
        [
            'docker',
            'exec',
            '-i',
            app,
            'python',
            '-c',
            probe,
            custody + '/ca.crt',
            row['data_key'],
            'archives/fixture-reader-denied-' + uuid4().hex,
        ],
        data=json.dumps(reader).encode(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-image', required=True, help='Trusted local KAORI development image reference/ID')
    parser.add_argument('--postgres-image', required=True, help='Trusted local PostgreSQL 16 image reference/ID')
    parser.add_argument('--s3-image', required=True, help='Trusted local MinIO server image reference/ID')
    parser.add_argument('--redis-image', required=True, help='Trusted local Redis 7 server image reference/ID')
    parser.add_argument(
        '--committed', action='store_true', help='Qualify durable Report/Archive selectors with separate providers'
    )
    parser.add_argument('--mc-image', help='Trusted local MinIO Client image (required with --committed)')

    args = parser.parse_args()
    if args.committed and not args.mc_image:
        parser.error('--committed requires --mc-image for independent read-only Archive recovery')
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
            image_id,
            (args.app_image, args.postgres_image, args.s3_image, args.redis_image),
        )
        mc_image = image_id(args.mc_image) if args.committed else None
        stage = 'TRACKED_SOURCE'
        revision = checked(['git', '-C', str(ROOT), 'rev-parse', 'HEAD']).decode().strip()
        require(re.fullmatch(r'[a-f0-9]{40}', revision) is not None)
        checked(
            [
                'git',
                '-C',
                str(ROOT),
                'diff',
                '--quiet',
                'HEAD',
                '--',
                'scripts/devcontainer/qualify_report_database_storage.py',
                'scripts/devcontainer/report_database_fixture.py',
                'scripts/devcontainer/report_database_fixture_worker.py',
                'scripts/devcontainer/committed_storage_fixture.py',
                'deploy/server/archive-recovery-catalog.sql',
            ]
        )
        print('FIXTURE_RUN_ID=' + suffix, flush=True)
        print('FIXTURE_SOURCE_SHA=' + revision, flush=True)
        print('FIXTURE_APP_IMAGE_ID=' + app_image, flush=True)
        print('FIXTURE_POSTGRES_IMAGE_ID=' + postgres_image, flush=True)
        print('FIXTURE_S3_IMAGE_ID=' + s3_image, flush=True)
        print('FIXTURE_REDIS_IMAGE_ID=' + redis_image, flush=True)
        if mc_image is not None:
            print('FIXTURE_MC_IMAGE_ID=' + mc_image, flush=True)
        inputs = {
            'db_password': secrets.token_hex(24),
            'recovery_password': secrets.token_hex(24),
            'access_key': secrets.token_hex(16),
            'secret_key': secrets.token_hex(24),
        }
        if args.committed:
            inputs.update(archive_access_key=secrets.token_hex(16), archive_secret_key=secrets.token_hex(24))
            for domain in ('report', 'archive'):
                inputs[domain + '_rotated_access_key'] = secrets.token_hex(16)
                inputs[domain + '_rotated_secret_key'] = secrets.token_hex(24)
        stage = 'INTERNAL_NETWORK'
        network_id = (
            checked(
                [
                    'docker',
                    'network',
                    'create',
                    '--internal',
                    '--driver',
                    'bridge',
                    '--label',
                    'kaori.disposable=' + suffix,
                    name,
                ]
            )
            .decode()
            .strip()
        )
        require(re.fullmatch(r'[a-f0-9]{64}', network_id) is not None)
        network = network_id
        row = json.loads(checked(['docker', 'network', 'inspect', network]))[0]
        require(row['Internal'] is True and row['Driver'] == 'bridge' and not row['Containers'])

        def create(alias, options, image, command, env=None):
            cid = (
                checked(
                    [
                        'docker',
                        'create',
                        '--pull',
                        'never',
                        '--name',
                        name + '-' + alias,
                        '--network',
                        name,
                        '--network-alias',
                        alias,
                        '--label',
                        'kaori.disposable=' + suffix,
                        '--security-opt',
                        'no-new-privileges:true',
                        *options,
                        image,
                        *command,
                    ],
                    env=env,
                )
                .decode()
                .strip()
            )
            require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None)
            containers.append(cid)
            row = json.loads(checked(['docker', 'inspect', '--type', 'container', cid]))[0]
            host = row['HostConfig']
            require(
                not host['Privileged']
                and not host.get('PortBindings')
                and not host.get('PublishAllPorts')
                and host['NetworkMode'] in {name, network}
                and all(m['Type'] == 'tmpfs' for m in row['Mounts'])
            )
            return cid

        with tempfile.TemporaryDirectory(prefix='kaori-report-fixture-') as tmp:
            directory = Path(tmp)
            stage = 'SYNTHETIC_TLS'
            ca, certs = certificates(directory)
            stage = 'DISPOSABLE_PROVIDERS'
            pg_env = {
                **os.environ,
                'POSTGRES_USER': 'fixture',
                'POSTGRES_DB': 'fixture',
                'POSTGRES_PASSWORD': inputs['db_password'],
            }
            pg = create(
                'fixture-db',
                [
                    '--tmpfs',
                    '/var/lib/postgresql/data:rw,nosuid,size=256m',
                    '-e',
                    'POSTGRES_USER',
                    '-e',
                    'POSTGRES_DB',
                    '-e',
                    'POSTGRES_PASSWORD',
                ],
                postgres_image,
                [],
                env=pg_env,
            )
            recovery_env = {**pg_env, 'POSTGRES_PASSWORD': inputs['recovery_password']}
            recovery_pg = create(
                'fixture-recovery-db',
                [
                    '--tmpfs',
                    '/var/lib/postgresql/data:rw,nosuid,size=256m',
                    '-e',
                    'POSTGRES_USER',
                    '-e',
                    'POSTGRES_DB',
                    '-e',
                    'POSTGRES_PASSWORD',
                ],
                postgres_image,
                [],
                env=recovery_env,
            )
            require(recovery_pg != pg)
            s3_env = {
                **os.environ,
                'MINIO_ROOT_USER': inputs['access_key'],
                'MINIO_ROOT_PASSWORD': inputs['secret_key'],
            }
            s3 = create(
                'fixture-s3',
                [
                    '--user',
                    '0:0',
                    '--tmpfs',
                    '/data:rw,nosuid,size=2g',
                    '-e',
                    'MINIO_ROOT_USER',
                    '-e',
                    'MINIO_ROOT_PASSWORD',
                    '--entrypoint',
                    'minio',
                ],
                s3_image,
                ['server', '/data', '--certs-dir', '/certs', '--address', ':9000', '--console-address', ':9001'],
                env=s3_env,
            )
            checked(['docker', 'cp', str(certs), s3 + ':/certs'])
            archive_s3 = None
            if args.committed:
                archive_env = {
                    **os.environ,
                    'MINIO_ROOT_USER': inputs['archive_access_key'],
                    'MINIO_ROOT_PASSWORD': inputs['archive_secret_key'],
                }
                archive_s3 = create(
                    'fixture-archive-s3',
                    [
                        '--user',
                        '0:0',
                        '--tmpfs',
                        '/data:rw,nosuid,size=2g',
                        '-e',
                        'MINIO_ROOT_USER',
                        '-e',
                        'MINIO_ROOT_PASSWORD',
                        '--entrypoint',
                        'minio',
                    ],
                    s3_image,
                    ['server', '/data', '--certs-dir', '/certs', '--address', ':9000', '--console-address', ':9001'],
                    env=archive_env,
                )
                checked(['docker', 'cp', str(certs), archive_s3 + ':/certs'])
            mc = None
            if mc_image is not None:
                mc = create(
                    'fixture-mc',
                    [
                        '--user',
                        '1000:1000',
                        '--read-only',
                        '--cap-drop',
                        'ALL',
                        '--tmpfs',
                        MC_WORKSPACE,
                        '-e',
                        f'HOME={CLIENT_WORKSPACE}',
                        '--entrypoint',
                        '/bin/sh',
                    ],
                    mc_image,
                    ['-c', 'exec sleep infinity'],
                )
            redis = create(
                'fixture-redis',
                [
                    '--tmpfs',
                    '/data:rw,nosuid,size=128m',
                ],
                redis_image,
                ['redis-server', '--save', '', '--appendonly', 'no'],
            )
            checked(
                [
                    'docker',
                    'start',
                    pg,
                    recovery_pg,
                    s3,
                    redis,
                    *([archive_s3] if archive_s3 else []),
                    *([mc] if mc else []),
                ]
            )
            stage = 'ISOLATED_APPLICATION'
            app = create(
                'fixture-app',
                [
                    '--user',
                    '1000:1000',
                    '--read-only',
                    '--cap-drop',
                    'ALL',
                    '--tmpfs',
                    APP_WORKSPACE,
                    '--entrypoint',
                    '/bin/sh',
                    '--workdir',
                    PRIVATE,
                    '-e',
                    f'TMPDIR={PRIVATE}',
                    '-e',
                    f'HOME={PRIVATE}',
                    '-e',
                    'KAORI_CONFIG_ENV_MODE=process',
                    '-e',
                    'APP_ENV=testing',
                    '-e',
                    'PYTHONDONTWRITEBYTECODE=1',
                ],
                app_image,
                ['-c', 'exec sleep infinity'],
            )
            checked(['docker', 'start', app])
            checked(['docker', 'exec', app, 'mkdir', '-p', PRIVATE + '/source'])
            checked(
                ['docker', 'exec', '-i', app, '/bin/sh', '-ec', 'cat > "$1"', 'fixture', PRIVATE + '/ca.crt'],
                data=ca.read_bytes(),
            )
            archive = directory / 'source.tar'
            with archive.open('wb') as output:
                result = subprocess.run(
                    ['git', '-C', str(ROOT), 'archive', revision, 'app', 'scripts'],
                    stdout=output,
                    stderr=subprocess.PIPE,
                    check=False,
                    timeout=120,
                )
                require(result.returncode == 0)
            with archive.open('rb') as source:
                result = subprocess.run(
                    ['docker', 'exec', '-i', app, 'tar', '-xf', '-', '-C', PRIVATE + '/source'],
                    stdin=source,
                    capture_output=True,
                    check=False,
                    timeout=120,
                )
                require(result.returncode == 0)
            stage = 'PROVIDER_READINESS'
            await_ready(['docker', 'exec', redis, 'redis-cli', 'ping'])
            require(checked(['docker', 'exec', redis, 'redis-cli', 'ping']).strip() == b'PONG')
            require(re.search(rb'v=7\.', checked(['docker', 'exec', redis, 'redis-server', '--version'])) is not None)
            await_ready(['docker', 'exec', pg, 'pg_isready', '-h', '127.0.0.1', '-U', 'fixture', '-d', 'fixture'])
            await_ready(
                ['docker', 'exec', recovery_pg, 'pg_isready', '-h', '127.0.0.1', '-U', 'fixture', '-d', 'fixture']
            )
            version = checked(['docker', 'exec', pg, 'postgres', '--version']).decode().strip()
            require(re.search(r'PostgreSQL\) 16\.', version) is not None)
            await_ready(
                [
                    'docker',
                    'exec',
                    app,
                    'curl',
                    '--noproxy',
                    '*',
                    '--fail',
                    '--silent',
                    '--cacert',
                    PRIVATE + '/ca.crt',
                    'https://fixture-s3:9000/minio/health/ready',
                ]
            )
            if archive_s3:
                await_ready(
                    [
                        'docker',
                        'exec',
                        app,
                        'curl',
                        '--noproxy',
                        '*',
                        '--fail',
                        '--silent',
                        '--cacert',
                        PRIVATE + '/ca.crt',
                        'https://fixture-archive-s3:9000/minio/health/ready',
                    ]
                )
            inspected = json.loads(checked(['docker', 'network', 'inspect', network]))[0]
            require(inspected['Internal'] is True and set(inspected['Containers']) == set(containers))
            for cid in containers:
                info = json.loads(checked(['docker', 'inspect', '--type', 'container', cid]))[0]
                require(
                    set(info['NetworkSettings']['Networks']) == {name}
                    and all(m['Type'] == 'tmpfs' for m in info['Mounts'])
                    and not any((info['NetworkSettings'].get('Ports') or {}).values())
                )
            print('DISPOSABLE_PROVIDER_ISOLATION=PASS', flush=True)
            if args.committed:
                stage = 'DISPOSABLE_SCOPED_WRITER_IDENTITIES'
                require(mc is not None)
                provision_fixture_identities(mc, ca, inputs)

            def run_phase(arguments, data=b''):
                result = run(
                    [
                        'docker',
                        'exec',
                        '-i',
                        '-w',
                        PRIVATE + '/source',
                        app,
                        'python',
                        '-m',
                        (
                            'scripts.devcontainer.committed_storage_fixture'
                            if args.committed
                            else 'scripts.devcontainer.report_database_fixture'
                        ),
                        *arguments,
                    ],
                    data=data,
                    timeout=1500 if args.committed else 720,
                )
                lines = result.stdout.decode('utf-8', errors='replace').splitlines()
                for marker in markers:
                    if marker + '=PASS' in lines:
                        print(marker + '=PASS', flush=True)
                if result.returncode != 0:
                    failures = [
                        line
                        for line in lines
                        if re.fullmatch(
                            r'(?:REPORT_DATABASE_ADAPTER_QUALIFICATION|COMMITTED_STORAGE_FIXTURE)=FAIL stage=[A-Z0-9_]+',
                            line,
                        )
                    ]
                    if failures:
                        print(failures[-1], flush=True)
                require(result.returncode == 0)
                return set(lines)

            stage = 'ADAPTER_QUALIFICATION'
            lines = run_phase([], json.dumps(inputs).encode())
            if args.committed:
                require(all(marker + '=PASS' in lines for marker in markers))
                stage = 'INDEPENDENT_ARCHIVE_OFFLINE_RECOVERY'
                require(mc is not None)
                qualify_offline_archive(revision, pg, recovery_pg, redis, app, mc, ca, inputs)
                print('INDEPENDENT_ARCHIVE_OFFLINE_RECOVERY=PASS', flush=True)
                passed = True
            else:
                require('RECOVERY_LOCAL_CHECKPOINT=PASS' in lines)
                stage = 'RECOVERY_POSTGRES_RESTORE'
                # PostgreSQL 16 client tooling comes from the pinned provider image,
                # not the development image's possibly older client. Dump bytes are
                # synthetic and remain in process memory, never printed or exported.
                empty = checked(
                    [
                        'docker',
                        'exec',
                        recovery_pg,
                        'psql',
                        '-X',
                        '-At',
                        '-U',
                        'fixture',
                        '-d',
                        'fixture',
                        '-c',
                        "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'",
                    ]
                )
                require(empty.strip() == b'0')
                dump = checked(
                    [
                        'docker',
                        'exec',
                        pg,
                        'pg_dump',
                        '-U',
                        'fixture',
                        '-d',
                        'fixture',
                        '--format=custom',
                        '--no-owner',
                        '--no-privileges',
                    ],
                    timeout=120,
                )
                require(dump.startswith(b'PGDMP'))
                checked(
                    [
                        'docker',
                        'exec',
                        '-i',
                        recovery_pg,
                        'pg_restore',
                        '-U',
                        'fixture',
                        '-d',
                        'fixture',
                        '--exit-on-error',
                        '--single-transaction',
                        '--no-owner',
                        '--no-privileges',
                    ],
                    data=dump,
                    timeout=120,
                )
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
    print(
        ('DISPOSABLE_COMMITTED_STORAGE_QUALIFICATION' if args.committed else 'DISPOSABLE_REPORT_DATABASE_QUALIFICATION')
        + '=PASS',
        flush=True,
    )


if __name__ == '__main__':
    main()
