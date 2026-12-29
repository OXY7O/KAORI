"""Disposable host harness: separate Docker role jobs, producer and PG verifier.

Only synthetic fixture namespace is accepted. Captured parent handles never
appear in stdout, argv, environment or daemon logs. No Docker socket is
mounted in any job. This harness is not the installed controller.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer.managed_issuer_protocol import _DeadlineReader, _DeadlineWriter, canonical_statement
from scripts.devcontainer.managed_ssh_evidence_attempt_types import VerifiedManagedAttempt
from scripts.devcontainer.managed_ssh_evidence_host_attempt import prepare_attempt
from scripts.devcontainer.managed_ssh_evidence_host_finish import (
    drive_installer,
    finish_publication,
    public_workspace_session,
)
from scripts.devcontainer.managed_ssh_evidence_host_service import ManagedSSHHostService
from scripts.devcontainer.managed_ssh_evidence_ledger import claim, reserve_preparation, state
from scripts.devcontainer.managed_ssh_evidence_protocol import write
from scripts.devcontainer.managed_ssh_evidence_warm_jobs import READY, warm_jobs


def main():
    name, source, image = sys.argv[1:]
    source = Path(source)
    assert re.fullmatch(r'kaori-ssh-fixture-[a-f0-9]{10}', name)
    assert source.parent == Path('/tmp') and source.name.startswith('kaori-ssh-native.') and source.resolve() == source
    assert re.fullmatch(r'sha256:[a-f0-9]{64}', image)
    line = next(
        line for line in (source / 'setup.out').read_text().splitlines() if line.startswith('MANAGED_SEPARATE_PACKET=')
    )
    packet = base64.b64decode(line.split('=', 1)[1], validate=True)
    ref = sha256(base64.b64decode(json.loads(packet)['attempt'], validate=True)).hexdigest()
    encoded = base64.b64encode(packet).decode()
    # Job mount contents are synthetic; fixture code is a readonly source copy.
    base = [
        'docker',
        'run',
        '--rm',
        '-i',
        '--pull',
        'never',
        '--log-driver',
        'none',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges:true',
        '--user',
        '1000:1000',
        '--tmpfs',
        '/tmp:rw,noexec,nosuid,nodev,size=32m',
        '-v',
        f'{source}:/candidate:ro',
        '-v',
        f'{name}-authority:/run/kaori/issuer-authority:ro',
        '-w',
        '/candidate',
        '-e',
        'PYTHONPATH=/candidate',
        '-e',
        'PYTHONDONTWRITEBYTECODE=1',
        '-e',
        'APP_ENV=development',
        '--entrypoint',
        'python',
    ]
    provider = base + [
        '--network',
        name,
        '-v',
        f'{name}-receipt:/run/kaori/ssh-evidence:ro',
        '-e',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
        '-e',
        'INTEGRATION_OPENBAO_CA_BUNDLE=/candidate/fixture-ca.pem',
    ]
    ws = base + [
        '--network',
        name,
        '--name',
        name + '-workspace-verifier',
        '-e',
        'KAORI_SYNTHETIC_MANAGED_SSH_SEPARATE_FIXTURE=1',
        image,
        '-B',
        '-m',
        'scripts.devcontainer.managed_ssh_evidence_workspace_fixture',
    ]
    # Synthetic signer container has only its private synthetic volume and
    # source copy, never the role keys, DB connection, or provider network.
    signer = base.copy()
    signer[signer.index('--user') + 1] = '0:0'
    signer += ['--network', 'none', '-v', f'{name}-signer:/fixture-independent-signer:ro', image, '-B', '-c']
    signer_code = """import sys
from pathlib import Path
from scripts.devcontainer.managed_issuer_host_controller import sign_with_existing_host_key
d=Path('/fixture-independent-signer')
pin=bytes.fromhex((d/'root.pub').read_text())
raw=sys.stdin.buffer.read(16385)
sys.stdout.buffer.write(sign_with_existing_host_key(d,raw,pin))
"""
    pin_result = subprocess.run(
        signer + ["from pathlib import Path; print(Path('/fixture-independent-signer/root.pub').read_text())"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=20,
        check=True,
    )
    pin = bytes.fromhex(pin_result.stdout.decode().strip())

    def sign(raw):
        result = subprocess.run(
            signer + [signer_code], input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, check=True
        )
        return result.stdout

    public_only = next(
        (
            line.split('=', 1)[1]
            for line in (source / 'setup.out').read_text().splitlines()
            if line.startswith('MANAGED_PUBLIC_ONLY_PROOF=')
        ),
        None,
    )
    if public_only is not None:
        initial = json.loads(packet)
        attempt = json.loads(base64.b64decode(initial['attempt']))['payload']
        ticket = VerifiedManagedAttempt(
            ref,
            attempt['install_ref'],
            attempt['plan_fingerprint'],
            attempt['cohort_ref'],
            attempt['issuer_evidence_ref'],
            attempt['attempt_nonce'],
            datetime.fromisoformat(attempt['issued_at']),
            datetime.fromisoformat(attempt['expires_at']),
        )
        ledger = source / 'attempt-ledger'
        ledger.mkdir(mode=0o700)
        lease = claim(ledger, ticket, now=datetime.now(UTC))
        payload = base64.b64decode(public_only)
        proof_observed_at = datetime.now(UTC)
        lease.observe_proof(sha256(payload).hexdigest(), now=proof_observed_at)
        calls = 0
        print('MANAGED_PUBLIC_ONLY_OBSERVATION=PASS', flush=True)
    else:
        initial = json.loads(packet)
        observation_request = dict(
            schema='kaori.local.managed_ssh_observe.v1',
            project=initial['project'],
            connection_id=initial['connection_id'],
            source=initial['source'],
            image=initial['image'],
            identity_pins=initial['identity_pins'],
            install=initial['install'],
        )

        def observe():
            result = subprocess.run(
                ws,
                input=canonical_statement(
                    {
                        'schema': 'kaori.local.managed_ssh_workspace.observe.v1',
                        'packet': base64.b64encode(canonical_statement(observation_request)).decode(),
                    }
                )
                + b'\n',
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=True,
            )
            return json.loads(result.stdout)

        observation = observe()
        request = observation['request']
        ledger = source / 'attempt-ledger'
        ledger.mkdir(mode=0o700)
        reservation = reserve_preparation(
            ledger,
            plan=observation['plan_ref'],
            cohort=request['cohort_ref'],
            issuer=request['issuer_ref'],
            nonce=request['nonce'],
        )

        def cleanup(container):
            subprocess.run(
                ['docker', 'rm', '-f', container],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=10,
            )

        ws_warm = ws.copy()
        ws_warm[ws_warm.index('--name') + 1] = name + '-workspace-warm'
        index = ws_warm.index(image)
        ws_warm[index:index] = ['-e', 'KAORI_MANAGED_SSH_PREWARM=1']
        specs = {
            'workspace': (ws_warm, {'schema': READY, 'job': 'workspace'}, lambda: cleanup(name + '-workspace-warm'))
        }
        for purpose in ('sign', 'inspect'):
            for operation in ('login', 'retire'):
                label = purpose + '-' + operation
                container = name + '-' + label
                args = provider + [
                    '--name',
                    container,
                    '-e',
                    'KAORI_MANAGED_SSH_ROLE_JOB=1',
                    '-e',
                    'KAORI_MANAGED_SSH_PREWARM=1',
                ]
                if operation == 'login':
                    args += ['-v', f'{name}-{purpose}:/run/kaori/managed-ssh-role:ro']
                args += [
                    image,
                    '-B',
                    '-m',
                    'scripts.devcontainer.managed_ssh_evidence_identity_job',
                    operation,
                    purpose,
                ]
                specs[label] = (args, {'schema': READY, 'job': label}, lambda container=container: cleanup(container))
        producer = provider + [
            '--name',
            name + '-producer',
            '-e',
            'KAORI_MANAGED_SSH_PRODUCER_JOB=1',
            '-e',
            'KAORI_MANAGED_SSH_PREWARM=1',
            image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_evidence_producer_job',
        ]
        specs['producer'] = (producer, {'schema': READY, 'job': 'producer'}, lambda: cleanup(name + '-producer'))
        warm_started = time.monotonic()
        with warm_jobs(specs, timeout=90) as pool:
            print(
                f'MANAGED_NATIVE_JOB_PREWARM=PASS; six processes ready; elapsed_s={time.monotonic() - warm_started:.2f}',
                flush=True,
            )
            refreshed = observe()
            assert refreshed['request'] == request and refreshed['publication_ready'] is True
            packet, ticket = prepare_attempt(
                observation=refreshed,
                raw_install=base64.b64decode(initial['install']),
                project=initial['project'],
                connection_id=initial['connection_id'],
                source=initial['source'],
                image=initial['image'],
                identity_pins=tuple(initial['identity_pins']),
                receipt_name=initial['receipt_name'],
                cluster=initial['cluster'],
                now=datetime.now(UTC),
                sign=sign,
            )
            ref = ticket.evidence_ref
            encoded = base64.b64encode(packet).decode()
            lease = claim(ledger, ticket, now=datetime.now(UTC), preparation=reservation)
            print('MANAGED_HOST_OBSERVE_AND_ATTEMPT_CLAIM=PASS', flush=True)
            fixture = object.__new__(ManagedSSHHostService)
            calls = 0

            def current_installation():
                nonlocal calls
                calls += 1
                return True

            fixture.current_installation = current_installation
            started = time.monotonic()
            payload, proof_observed_at = fixture.produce_warm(pool, packet, ticket, lease)
            print(
                f'MANAGED_SEPARATE_PRODUCER_AND_RETIREMENT=PASS; checks={calls}; elapsed_s={time.monotonic() - started:.2f}',
                flush=True,
            )
    # Actual separate networkless public qualifier, independent signer, root
    # append-only installer, and PostgreSQL current six-record readback.
    public_job = base + ['--network', 'none', '-e', 'KAORI_MANAGED_SSH_PUBLIC_JOB=1']

    def invoke(command, message):
        started = time.monotonic()
        result = subprocess.run(
            command,
            input=canonical_statement(message) + b'\n',
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        if result.returncode:
            print('SYNTHETIC_PUBLIC_JOB_REFUSED=' + message.get('operation', message['schema']), flush=True)
            raise RuntimeError('Synthetic public job refused')
        value = json.loads(result.stdout)
        print(
            'SYNTHETIC_PUBLIC_JOB_PASS=' + value['schema'] + f'; elapsed={time.monotonic() - started:.2f}s', flush=True
        )
        return value

    def qualify(message):
        return invoke(
            public_job
            + [
                '-v',
                f'{name}-receipt:/run/kaori/ssh-evidence:ro',
                image,
                '-B',
                '-m',
                'scripts.devcontainer.managed_ssh_evidence_public_job',
                'qualify',
            ],
            message,
        )

    def install(message):
        public_request.prewarm()
        command = public_job.copy()
        command[command.index('--user') + 1] = '0:0'
        command += [
            '-v',
            f'{name}-authority:/issuer-install',
            image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_evidence_public_job',
            'install',
        ]
        deadline = time.monotonic() + 45
        with subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0
        ) as proc:
            try:
                writer = _DeadlineWriter(proc.stdin.fileno(), deadline)
                reader = _DeadlineReader(proc.stdout.fileno(), deadline)
                write(writer, message)

                def finalize():
                    print('PUBLIC_INSTALL_LIVE_VALIDATION=START', flush=True)
                    result = public_request(
                        {
                            'schema': 'kaori.local.managed_ssh_workspace.public_finish.v1',
                            'operation': 'finalize',
                            'attempt_ref': ref,
                            'packet': encoded,
                            'proof_observed_at': message['proof_observed_at'],
                            'payload': message['payload'],
                            'signature': message['signature'],
                        },
                    )
                    assert (
                        result['schema'] == 'kaori.local.managed_ssh_workspace.public_finished.v1'
                        and result['attempt_ref'] == ref
                    )
                    return {k: result[k] for k in ('name', 'artifact')}

                result = drive_installer(reader, writer, expected_ref=ref, finalize=finalize)
                assert proc.wait(timeout=10) == 0
                return result
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                for line in proc.stderr.read(4096).decode('utf-8', errors='replace').splitlines():
                    if re.fullmatch(r'MANAGED_SSH_PUBLIC_STAGE_REFUSED=(packet-qualification|immutable-append)', line):
                        print(line, flush=True)

    proof_refs = []
    finish_started = time.monotonic()
    with public_workspace_session(
        ws, packet=packet, attempt_ref=ref, proof_observed_at=proof_observed_at
    ) as public_request:
        digest = finish_publication(
            packet=packet,
            payload=payload,
            attempt_ref=ref,
            pin=pin,
            proof_observed_at=proof_observed_at,
            qualify=qualify,
            independent_sign=sign,
            install=install,
            readback=public_request,
            current=lambda: True,
            record_proof=lambda digest: (
                lease.qualify_observed(digest, now=datetime.now(UTC)),
                proof_refs.append(digest),
            ),
        )
    assert proof_refs == [sha256(payload).hexdigest()] and len(digest) == 64
    lease.complete(digest, readback=6)
    assert state(ledger, ticket) == 'complete'
    try:
        claim(ledger, ticket, now=ticket.issued_at)
    except ValueError:
        print('MANAGED_HOST_LEDGER_REPLAY_REFUSED=PASS', flush=True)
    else:
        raise AssertionError('Replay accepted')
    print(
        f'MANAGED_SEPARATE_PUBLIC_INSTALL_READBACK=PASS; draft_readback=6/6; elapsed_s={time.monotonic() - finish_started:.2f}; no grant or trust change',
        flush=True,
    )
    if public_only is None:
        print(
            f'MANAGED_SEPARATE_PROCESS_NATIVE_PROOF=PASS; currentness_checks={calls}; separate_role_key_mounts=2; producer_key_mounts=0; all_parents_retired',
            flush=True,
        )
    else:
        print('MANAGED_PUBLIC_ONLY_FIXTURE=PASS; no native role or provider operation', flush=True)


if __name__ == '__main__':
    main()
