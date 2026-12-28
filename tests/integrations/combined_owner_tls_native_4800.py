"""Disposable real TLS PostgreSQL owner read, no current request or live material.

The native reviewer signs only an exact synthetic missing-request challenge.
The native owner uses its production protected DB startup envelope, verify-full
TLS, exact accepted readonly Operations source, real security transaction and
audit query. The server records TLS, advisory lock, SELECT and ROLLBACK; no
request, approval, host access, provider read, or write is created.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from tests.integrations.combined_prepared_group_native_4800 import LABEL
from tests.integrations.combined_prepared_roles_native_4800 import (
    checked,
    docker,
    isolated_contract,
    parse_mount,
    require,
)

MODULE = 'tests.integrations.combined_owner_tls_native_4800'
PG = 'sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a'
SOURCE = '2acdce2bafd68ea8a63e806fa21909251a412aa8'


def init():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    from app.security.runtime_connection_contract import DATABASE_SCHEMA
    from scripts.worker_custody_recovery import canonical

    q = json.load(sys.stdin)
    require(os.geteuid() == 0 and re.fullmatch(r'[a-f0-9]{32}', q['db_password']) is not None)
    b, _, _ = isolated_contract(q, 'owner')
    root = Path('/fixture-state') / b.project
    tls = Path('/fixture-tls')
    require(root.is_dir() and not list(tls.iterdir()))
    start = datetime.now(UTC) - timedelta(minutes=1)
    end = start + timedelta(hours=1)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Disposable KAORI QA CA')])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'db')]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('db')]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    (tls / 'db.crt').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tls / 'db.key').write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    (tls / 'pg_hba.conf').write_text('local all postgres trust\nhostssl kaori kaori_runtime 0.0.0.0/0 scram-sha-256\n')
    for f in tls.iterdir():
        os.chown(f, 999, 999)
        f.chmod(0o600 if f.name == 'db.key' else 0o644)
    ca_file = root / 'ca/ca.crt'
    ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    uri = (
        'postgresql://kaori_runtime:'
        + q['db_password']
        + '@db:5432/kaori?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt'
    )
    (root / 'startup/postgresql-runtime.json').write_bytes(
        canonical({'version': 1, 'material': {'schema': DATABASE_SCHEMA, 'DATABASE_URL': uri}})
    )
    src, dst = Path('/fixture-source'), Path('/fixture-target')
    require(not list(dst.iterdir()))
    shutil.copytree(src, dst, dirs_exist_ok=True)
    for path in (dst, *dst.rglob('*')):
        require(not path.is_symlink())
        os.chown(path, 1000, 1000)
    print('FIXTURE_TLS_SOURCE_SEEDED')


def controller():
    from dataclasses import replace

    from scripts.devcontainer.worker_authority_principals import parse_appointment, verify_role_proof
    from scripts.devcontainer.worker_combined_technical_prepared_group import PreparedCombinedRoleGroup
    from scripts.devcontainer.worker_combined_technical_request_transport import (
        _result,
        read_request_packet,
        request_read_ref,
        request_wire,
    )
    from scripts.devcontainer.worker_ledger_transport import decode_read_proof

    q = json.load(sys.stdin)
    b, reservation, _ = isolated_contract(q, 'owner')
    p = parse_appointment(bytes.fromhex(q['appointment']))
    require(p.project == b.project and p.cluster == b.cluster and p.connection_id == b.connection_id)
    b = replace(b, appointment=bytes.fromhex(q['appointment']))
    label = LABEL + '=' + b.project
    role = PreparedCombinedRoleGroup(
        b,
        reservation,
        q['request_fp'],
        docker=lambda *a: docker(a[0], '--label', label, *a[1:]) if a[0] == 'create' else docker(*a),
    )
    try:
        deadline = datetime.now(UTC) + timedelta(seconds=90)
        role.create(deadline)
        role.start(deadline)
        scope = {'request_fingerprint': q['request_fp']}
        nonce = uuid4().hex * 2
        raw = request_wire(scope)
        proof = decode_read_proof(role.exchange('combined-request-prove', raw, 15, nonce), expected_nonce=nonce)
        require(
            proof is not None
            and verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='read-combined-request',
                content_ref=request_read_ref(p, scope),
                nonce=nonce,
                now=datetime.now(UTC),
            )
        )
        start = time.monotonic()
        result = role.exchange('combined-request-read', read_request_packet(raw, proof), 30, nonce)
        require(result == _result(nonce, None))
        print('ACTUAL_NATIVE_TLS_MISSING_REQUEST=PASS; seconds=%.3f' % (time.monotonic() - start), flush=True)
    finally:
        require(role.close(datetime.now(UTC) + timedelta(seconds=45)))
        print('ACTUAL_NATIVE_TLS_ROLE_CLEANUP=PASS', flush=True)


def host(image, controller_image, source):
    require(all(re.fullmatch(r'sha256:[a-f0-9]{64}', x) for x in (image, controller_image)))
    root = Path(__file__).resolve().parents[2]
    source = Path(source).resolve(strict=True)
    require(
        str(root).startswith('/tmp/kaori-combined-app-') and str(source).startswith('/tmp/kaori-combined-accepted-')
    )
    require(subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip() == SOURCE)
    require(not subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain', '--untracked-files=all']))
    key = uuid4().hex[:16]
    project = 'kaori-dev-fresh-vscode-' + key
    volume = 'kaori-qa-prepared-' + key
    tls, data = project + '-qa-db-tls', project + '-qa-db-data'
    label = LABEL + '=' + project
    packet = {
        'project': project,
        'volume': volume,
        'image': image,
        'checkout': str(root),
        'cluster': str(uuid4()),
        'task_id': str(uuid4()),
        'nonce': uuid4().hex * 2,
        'request_fp': uuid4().hex * 2,
        'include_decisions': False,
        'include_publication': False,
        'db_password': uuid4().hex,
    }

    def payload():
        return json.dumps(packet).encode()

    common = [
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--read-only',
        '--log-driver',
        'none',
        '--mount',
        f'type=bind,source={root},target=/workspace/kaori,readonly',
        '--workdir',
        '/workspace/kaori',
        '--entrypoint',
        'python',
        '-i',
    ]
    commands = json.loads(
        checked(
            [*common, image, '-B', '-m', 'tests.integrations.combined_prepared_roles_native_4800', 'derive'],
            data=payload(),
        )
    )
    volumes = {tls, data}
    for argv in commands.values():
        for i, arg in enumerate(argv):
            if arg == '--mount':
                m = parse_mount(argv[i + 1])
                if m['type'] == 'volume':
                    require(m['source'] == volume or m['source'].startswith(project + '-'))
                    volumes.add(m['source'])
    require(volume in volumes and project + '-remote-combined-technical-source' in volumes)
    made = []
    network = None
    dbid = None
    try:
        require(not (volumes & set(docker('volume', 'ls', '--format', '{{.Name}}').splitlines())))
        for name in sorted(volumes):
            require(docker('volume', 'create', '--label', label, name) == name)
            made.append(name)
        seed = [
            *common,
            '--user',
            '0:0',
            '--mount',
            f'type=volume,source={volume},target=/fixture-state,volume-nocopy',
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target=/fixture-authority,volume-nocopy',
            image,
            '-B',
            '-m',
            'tests.integrations.combined_prepared_group_native_4800',
            'seed',
        ]
        generated = json.loads(checked(seed, data=payload(), timeout=60))
        require(set(generated) == {'appointment', 'broker_pin'})
        packet.update(generated)
        init_args = [
            *common,
            '--user',
            '0:0',
            '--mount',
            f'type=volume,source={volume},target=/fixture-state,volume-nocopy',
            '--mount',
            f'type=volume,source={tls},target=/fixture-tls,volume-nocopy',
            '--mount',
            f'type=bind,source={source},target=/fixture-source,readonly',
            '--mount',
            f'type=volume,source={project}-remote-combined-technical-source,target=/fixture-target,volume-nocopy',
            image,
            '-B',
            '-m',
            MODULE,
            'init',
        ]
        require(checked(init_args, data=payload(), timeout=60).strip() == b'FIXTURE_TLS_SOURCE_SEEDED')
        network = docker('network', 'create', '--internal', '--label', label, project + '_default')
        require(re.fullmatch(r'[a-f0-9]{64}', network) is not None)
        dbid = docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--name',
            project + '-qa-db',
            '--label',
            label,
            '--network',
            project + '_default',
            '--network-alias',
            'db',
            '--mount',
            f'type=volume,source={tls},target=/fixture-tls,readonly,volume-nocopy',
            '--mount',
            f'type=volume,source={data},target=/var/lib/postgresql/data,volume-nocopy',
            '-e',
            'POSTGRES_USER=postgres',
            '-e',
            'POSTGRES_PASSWORD=' + uuid4().hex,
            '-e',
            'POSTGRES_DB=kaori',
            PG,
            '-c',
            'ssl=on',
            '-c',
            'ssl_cert_file=/fixture-tls/db.crt',
            '-c',
            'ssl_key_file=/fixture-tls/db.key',
            '-c',
            'hba_file=/fixture-tls/pg_hba.conf',
            '-c',
            'log_connections=on',
            '-c',
            'log_statement=all',
            '-c',
            'log_line_prefix=%p|%u|%d| ',
        )
        require(re.fullmatch(r'[a-f0-9]{64}', dbid) is not None)
        for _ in range(60):
            status = subprocess.run(
                ['docker', 'exec', dbid, 'pg_isready', '-U', 'postgres', '-d', 'kaori'], capture_output=True
            )
            if status.returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise ValueError('Disposable database not ready')
        # Wait for real main server ready (the init server may briefly report ready).
        for _ in range(60):
            logs = subprocess.run(['docker', 'logs', dbid], capture_output=True)
            if (
                b'PostgreSQL init process complete' in logs.stdout + logs.stderr
                and subprocess.run(
                    ['docker', 'exec', dbid, 'pg_isready', '-U', 'postgres', '-d', 'kaori'], capture_output=True
                ).returncode
                == 0
            ):
                break
            time.sleep(0.5)
        else:
            raise ValueError('Disposable main database not ready')
        ddl = (
            "CREATE ROLE kaori_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '"
            + packet['db_password']
            + "'; "
            'CREATE TABLE audit_events (id integer PRIMARY KEY,actor_user_id integer,target_type varchar(80) NOT NULL,'
            'target_id varchar(120),action varchar(120) NOT NULL,summary varchar(255) NOT NULL,metadata_json json,'
            'ip_address varchar(100),user_agent varchar(255),created_at timestamptz NOT NULL); '
            'GRANT SELECT ON audit_events TO kaori_runtime;'
        )
        checked(
            ['docker', 'exec', '-i', dbid, 'psql', '-U', 'postgres', '-d', 'kaori', '-v', 'ON_ERROR_STOP=1'],
            data=ddl.encode(),
        )
        command = [
            *common,
            '--user',
            '0:0',
            '--mount',
            'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,size=64m',
            controller_image,
            '-B',
            '-m',
            MODULE,
            'controller',
        ]
        result = subprocess.run(command, input=payload(), capture_output=True, timeout=150)
        for line in result.stdout.decode().splitlines():
            if re.fullmatch(r'ACTUAL_NATIVE_TLS_[A-Z_]+=PASS(?:; seconds=[0-9.]+)?', line):
                print(line, flush=True)
        if result.returncode:
            for line in result.stderr.decode().splitlines():
                if re.fullmatch(r'FIXTURE_REFUSED_AT=[A-Za-z0-9_.:,<>-]+', line):
                    print(line, flush=True)
        require(result.returncode == 0 and b'ACTUAL_NATIVE_TLS_MISSING_REQUEST=PASS' in result.stdout)
        raw = subprocess.run(['docker', 'logs', dbid], capture_output=True, check=True)
        log = (raw.stdout + raw.stderr).decode(errors='replace')
        runtime = '\n'.join(line for line in log.splitlines() if '|kaori_runtime|kaori|' in line)
        require(
            'SSL enabled' in runtime
            and 'SHOW transaction_isolation' in runtime
            and 'pg_advisory_xact_lock' in runtime
            and 'FROM audit_events' in log
            and 'ROLLBACK' in runtime
        )
        require(not re.search(r'statement: (INSERT|UPDATE|DELETE|ALTER|CREATE|DROP|TRUNCATE)\b', runtime, re.I))
        require(
            docker('exec', dbid, 'psql', '-U', 'postgres', '-d', 'kaori', '-Atc', 'SELECT count(*) FROM audit_events')
            == '0'
        )
        print('ACTUAL_NATIVE_TLS_VERIFY_FULL_LOCKED_READ_ROLLBACK=PASS; no mutation', flush=True)
    finally:
        if dbid:
            row = json.loads(docker('inspect', '--type', 'container', dbid))[0]
            require(row['Id'] == dbid and row['Config']['Labels'][LABEL] == project and row['Image'] == PG)
            require(docker('rm', '-f', dbid) == dbid)
        require(not docker('ps', '-aq', '--no-trunc', '--filter', 'label=' + label))
        if network:
            row = json.loads(docker('network', 'inspect', network))[0]
            require(row['Id'] == network and row['Labels'][LABEL] == project and not row['Containers'])
            docker('network', 'rm', network)
        for name in reversed(made):
            row = json.loads(docker('volume', 'inspect', name))[0]
            require(row['Labels'][LABEL] == project and not docker('ps', '-aq', '--filter', 'volume=' + name))
            require(docker('volume', 'rm', name) == name)
        print('ACTUAL_NATIVE_TLS_FIXTURE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'host' and len(sys.argv) == 5:
            host(*sys.argv[2:])
        elif sys.argv[1] == 'init':
            init()
        elif sys.argv[1] == 'controller':
            controller()
        else:
            raise ValueError()
    except Exception as exc:
        import traceback

        print(
            'FIXTURE_REFUSED_AT='
            + ','.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(exc.__traceback__)),
            file=sys.stderr,
        )
        raise SystemExit(1) from None
