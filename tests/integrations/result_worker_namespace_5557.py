"""Disposable network-disabled PID namespace result-worker qualification only."""

from __future__ import annotations

import argparse
import json
import os
import select
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

DEST = '/run/kaori/automation-worker-authority'


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def digest(value):
    return sha256(wire(value)).hexdigest()


def public(key):
    return key.public_key().public_bytes_raw().hex()


def call(args, data=None):
    proc = subprocess.run(['docker', *args], input=data, capture_output=True, timeout=20, check=False)
    if proc.returncode:
        raise RuntimeError('Disposable fixture operation refused')
    return proc.stdout


def child():
    from app.bootstrap.result_key_operator import decode_result_context
    from app.infrastructure_automation.remote_preflight_facts import RemoteFactsReview, RemoteLinuxFacts
    from scripts.devcontainer.worker_authority_principals import parse_appointment
    from scripts.devcontainer.worker_result_runtime import run_result_worker_namespace

    packet = json.loads(sys.stdin.buffer.readline(65537))
    p = parse_appointment(bytes.fromhex(packet['appointment']))
    context = decode_result_context(bytes.fromhex(packet['context']), p, packet['scope'], now=datetime.now(UTC))
    if context is None:
        raise RuntimeError('Fixture context refused')
    # Synthetic local-only data; never a real SSH/provider collection.
    run_result_worker_namespace(
        p,
        context,
        reader=sys.stdin.buffer,
        writer=sys.stdout.buffer,
        collect=lambda session: session.finish(
            RemoteFactsReview(
                tuple(
                    RemoteLinuxFacts(
                        t.asset_id,
                        t.role,
                        'Ubuntu',
                        '24.04',
                        '6.8.0',
                        'x86_64',
                        'apt',
                        '3.12.0',
                        2,
                        4096,
                        40,
                        20,
                        1000,
                        True,
                        True,
                    )
                    for t in context.targets
                )
            ),
            now=datetime.now(UTC),
        ),
    )


def key_role_fixture():
    """Synthetic reviewer key + actual protected root writer; no real credentials."""
    from app.bootstrap.result_key_operator import decode_result_context
    from scripts.devcontainer import worker_result_key_transport as transport
    from scripts.devcontainer.worker_authority_principals import parse_appointment

    packet = json.loads(sys.stdin.buffer.readline(131073))
    p = parse_appointment(bytes.fromhex(packet['appointment']))
    if packet['role'] == 'writer-prewarmed':
        from app.bootstrap.result_transaction_operator import LaunchIdentity

        assert set(packet) == {'appointment', 'role', 'launch'}
        launch = LaunchIdentity(**packet['launch'])
        transport.serve_prewarmed_guarded(
            p, 'writer', launch, sys.stdin.buffer, sys.stdout.buffer, current=lambda: True
        )
        return
    if packet['role'] == 'writer':
        assert set(packet) == {'appointment', 'role'}
        transport.serve_guarded(p, 'writer', sys.stdin.buffer, sys.stdout.buffer)
        return
    context = decode_result_context(bytes.fromhex(packet['context']), p, packet['scope'], now=datetime.now(UTC))
    assert context is not None
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(packet['synthetic_reviewer']))
    if packet['role'] == 'reviewer-key':
        raw = transport.authorize_delivery(p, key, bytes.fromhex(packet['request']), now=datetime.now(UTC))
    elif packet['role'] == 'reviewer-current':
        proof = transport.confirm_current_context(p, key, context, nonce=packet['nonce'], now=datetime.now(UTC))
        assert proof is not None
        raw = transport.current_response(context, proof)
    else:
        raise RuntimeError('Fixture role refused')
    assert raw is not None
    sys.stdout.buffer.write(raw)


def host(image: str, tool_image: str, mode: str):
    root = Path(__file__).resolve().parents[2]
    label = uuid4().hex
    name = 'kaori-result-qa-' + label
    project = 'kaori-dev-fresh-vscode-' + label[:16]
    volume = project + '-automation-worker-authority'
    call(['volume', 'create', '--label', 'org.kaori.qa.temporary=' + label, volume])
    process = None
    try:
        keys = {k: Ed25519PrivateKey.generate() for k in ('reviewer', 'observer', 'provenance', 'review', 'runtime')}
        p = {
            'schema': 'kaori.automation.deployment_principals.v1',
            'project': project,
            'cluster': str(uuid4()),
            'connection_id': 2,
            'source_revision': 'b' * 40,
            'reviewer_key': public(keys['reviewer']),
            'observer_key': public(keys['observer']),
            'provenance_key': public(keys['provenance']),
            'review_identity_ref': '1' * 64,
            'measurement_identity_ref': '2' * 64,
            'review_root': public(keys['review']),
            'runtime_root': public(keys['runtime']),
        }
        scope = {
            'job_public_id': str(uuid4()),
            'task_id': str(uuid4()),
            'request_fingerprint': '7' * 64,
            'worker_identity': 'automation@fixture',
            'runtime_identity': '8' * 64,
            'launch_nonce': '9' * 64,
        }
        binding = {
            'job_public_id': scope['job_public_id'],
            'attempt_nonce': '1' * 64,
            'parameter_fingerprint': '2' * 64,
            'source_review_fingerprint': '3' * 64,
            'worker_review_fingerprint': '4' * 64,
            'target_review_fingerprint': '5' * 64,
            'runtime_evidence_fingerprint': '6' * 64,
        }
        now = datetime.now(UTC)
        expiry = now + timedelta(seconds=12 if mode == 'timeout' else 48)
        flags = {'runtime_activation_authorized': False, 'execution_authorized': False, 'mutation_authorized': False}
        ctx = {
            'appointment': digest(p),
            'project': project,
            'connection_id': 2,
            'scope': scope,
            'binding': binding,
            'checkpoint_fingerprint': 'a' * 64,
            'measurement': {
                'fingerprint': '6' * 64,
                'measured_at': now.isoformat(),
                'expires_at': expiry.isoformat(),
                **flags,
            },
            'targets': [
                {'alias': f'kaori-{i}', 'asset_id': f'00000000-0000-4000-8000-{i:012d}', 'role': role}
                for i, role in enumerate(('control_plane', 'worker', 'worker'), 1)
            ],
            'expires_at': expiry.isoformat(),
            'started_at': None,
            'start_fingerprint': None,
        }

        def publish(filename, content):
            # Fixture-only root writer, precisely named public file, no secret.
            code = (
                "import os,sys,re; n=sys.argv[1]; assert re.fullmatch(r'(runtime-root.pub|root.pub|result-key-[a-f0-9]{64}.json)',n); "
                "fd=os.open('/output/'+n,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o444); "
                'os.write(fd,sys.stdin.buffer.read(16385)); os.fsync(fd); os.close(fd)'
            )
            call(
                [
                    'run',
                    '--rm',
                    '--pull',
                    'never',
                    '--network',
                    'none',
                    '--user',
                    '0:0',
                    '--read-only',
                    '--cap-drop',
                    'ALL',
                    '--security-opt',
                    'no-new-privileges:true',
                    '-i',
                    '--mount',
                    f'type=volume,source={volume},target=/output,volume-nocopy',
                    '--entrypoint',
                    'python',
                    tool_image,
                    '-B',
                    '-c',
                    code,
                    filename,
                ],
                content,
            )

        def guarded_publish(offer):
            # Actual network-disabled root writer and synthetic isolated reviewer.
            # The native signing role is independently qualified in the native
            # custody fixture; this test qualifies writer→worker receipt delivery.
            mounts = []
            for directory in ('app', 'scripts', 'tests'):
                mounts += [
                    '--mount',
                    f'type=bind,source={root / directory},target=/workspace/kaori/{directory},readonly',
                ]
            base_args = [
                'run',
                '--rm',
                '--pull',
                'never',
                '--network',
                'none',
                '--read-only',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--log-driver',
                'none',
                '-i',
                '--workdir',
                '/workspace/kaori',
                '--entrypoint',
                'python',
                *mounts,
            ]
            command = [tool_image, '-B', '-m', 'tests.integrations.result_worker_namespace_5557', 'key-role']

            def review(role, **fields):
                packet = {
                    'role': role,
                    'appointment': wire(p).hex(),
                    'scope': scope,
                    'context': wire(ctx).hex(),
                    'synthetic_reviewer': keys['reviewer'].private_bytes_raw().hex(),
                    **fields,
                }
                return call([*base_args, '--user', '1000:1000', *command], wire(packet) + b'\n')

            request = wire(
                {
                    'schema': 'kaori.automation.result_key_delivery_intent.v1',
                    'scope': scope,
                    'context': wire(ctx).hex(),
                    'public_key': offer['public_key'],
                    'possession_proof': offer['proof'],
                    'signing_nonce': 'c' * 64,
                    'delivery_nonce': 'd' * 64,
                }
            )
            approved = review('reviewer-key', request=request.hex())
            candidate = json.loads(approved)
            statement = bytes.fromhex(candidate['statement'])
            signature = keys['runtime'].sign(statement)
            intake = wire(
                {
                    'schema': 'kaori.automation.result_key_custody_intake.v1',
                    'approved': approved.hex(),
                    'signature': signature.hex(),
                }
            )
            writer_args = [
                *base_args,
                '--user',
                '0:0',
                '--cap-add',
                'DAC_OVERRIDE',
                '--mount',
                f'type=volume,source={volume},target={DEST},volume-nocopy',
                *command,
            ]
            with subprocess.Popen(
                ['docker', *writer_args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            ) as writer_proc:
                assert writer_proc.stdin is not None and writer_proc.stdout is not None
                if mode == 'prewarmed':
                    launch = {
                        'task_id': scope['task_id'],
                        'launch_nonce': scope['launch_nonce'],
                        'container_id': 'f' * 64,
                    }
                    writer_proc.stdin.write(
                        wire({'role': 'writer-prewarmed', 'appointment': wire(p).hex(), 'launch': launch}) + b'\n'
                    )
                    writer_proc.stdin.flush()
                    assert select.select(
                        [writer_proc.stdout], [], [], max(0, (expiry - datetime.now(UTC)).total_seconds())
                    )[0]
                    assert json.loads(writer_proc.stdout.readline(131073)) == {
                        'schema': 'kaori.automation.result_key_role_ready.v1',
                        'role': 'writer',
                        'launch': launch,
                    }
                    writer_proc.stdin.write(intake + b'\n')
                else:
                    writer_proc.stdin.write(
                        wire({'role': 'writer', 'appointment': wire(p).hex()}) + b'\n' + intake + b'\n'
                    )
                writer_proc.stdin.flush()
                seen = set()
                while True:
                    assert select.select(
                        [writer_proc.stdout], [], [], max(0, (expiry - datetime.now(UTC)).total_seconds())
                    )[0]
                    frame = json.loads(writer_proc.stdout.readline(131073))
                    if frame == {'kind': 'result-key-installed'}:
                        writer_proc.stdin.close()
                        assert writer_proc.wait(timeout=5) == 0 and len(seen) >= 2
                        break
                    nonce = frame['challenge']
                    assert frame['kind'] == 'verify-current' and nonce not in seen
                    seen.add(nonce)
                    writer_proc.stdin.write(review('reviewer-current', nonce=nonce) + b'\n')
                    writer_proc.stdin.flush()
            print(
                'DISPOSABLE_GUARDED_RESULT_WRITER=PASS; exact worker offer, fresh reviewer challenges; mode=' + mode,
                flush=True,
            )
            return wire({'payload': json.loads(statement), 'signature': signature.hex()})

        publish('runtime-root.pub', p['runtime_root'].encode())
        publish('root.pub', p['review_root'].encode())
        args = [
            'docker',
            'run',
            '--pull',
            'never',
            '--name',
            name,
            '--label',
            'org.kaori.qa.temporary=' + label,
            '--network',
            'none',
            '--user',
            '1000:1000',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--pids-limit',
            '64',
            '--log-driver',
            'none',
            '-i',
            '--workdir',
            '/workspace/kaori',
            '--entrypoint',
            'python',
        ]
        for directory in ('app', 'scripts', 'tests'):
            args += ['--mount', f'type=bind,source={root / directory},target=/workspace/kaori/{directory},readonly']
        args += [
            '--mount',
            f'type=volume,source={volume},target={DEST},volume-nocopy,readonly',
            image,
            '-B',
            '-m',
            'tests.integrations.result_worker_namespace_5557',
            'child',
        ]
        process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        assert process.stdin is not None and process.stdout is not None

        def send(packet):
            process.stdin.write(wire(packet) + b'\n')
            process.stdin.flush()

        def receive(kind):
            end = time.monotonic() + 15
            buf = bytearray()
            while time.monotonic() < end:
                if not select.select([process.stdout], [], [], max(0, end - time.monotonic()))[0]:
                    break
                byte = os.read(process.stdout.fileno(), 1)
                if not byte:
                    break
                buf.extend(byte)
                if len(buf) > 65536:
                    raise RuntimeError('Fixture frame too large')
                if byte == b'\n':
                    obj = json.loads(buf)
                    if obj['kind'] != kind:
                        raise RuntimeError('Fixture worker frame refused')
                    return obj
            raise RuntimeError('Fixture worker frame missing')

        send({'appointment': wire(p).hex(), 'context': wire(ctx).hex(), 'scope': scope})
        offer = receive('result-key-offer')
        result_public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(offer['public_key']))
        result_public.verify(
            bytes.fromhex(offer['proof']),
            wire(
                {
                    'schema': 'kaori.automation.result_key_possession.v1',
                    'context_sha256': digest(ctx),
                    'public_key': offer['public_key'],
                }
            ),
        )
        if mode == 'timeout':
            assert process.wait(timeout=17) == 124
        else:
            issued = datetime.now(UTC)
            payload = {
                'schema': 'kaori.automation.remote_result_key.v1',
                'state': 'active',
                'binding': binding,
                'public_key': offer['public_key'],
                'issued_at': issued.isoformat(),
                'expires_at': expiry.isoformat(),
            }
            receipt = wire({'payload': payload, 'signature': keys['runtime'].sign(wire(payload)).hex()})
            if mode in ('guarded', 'prewarmed'):
                receipt = guarded_publish(offer)
            else:
                publish('result-key-' + digest(binding) + '.json', receipt)
            send({'kind': 'receipt-ready'})
            start = receive('worker-start-proof')
            result_public.verify(
                bytes.fromhex(start['proof']),
                wire(
                    {
                        'schema': 'kaori.automation.remote_facts_start.v1',
                        'binding': binding,
                        'task_id': scope['task_id'],
                        'result_key_receipt_fingerprint': sha256(receipt).hexdigest(),
                    }
                ),
            )
            started = datetime.now(UTC)
            ctx = {**ctx, 'started_at': started.isoformat(), 'start_fingerprint': 'b' * 64}
            principal = (1 << 62) | (
                int.from_bytes(
                    sha256(
                        b'kaori.deployment.principal.v1\0'
                        + project.encode()
                        + b'\0reviewer\0'
                        + bytes.fromhex(p['reviewer_key'])
                    ).digest()[:8],
                    'big',
                )
                & ((1 << 62) - 1)
            )
            statement = wire(
                {
                    'schema': 'kaori.automation.deployment_role_proof.v1',
                    'appointment_fingerprint': digest(p),
                    'project': project,
                    'connection_id': 2,
                    'principal_id': principal,
                    'role': 'reviewer',
                    'operation': 'confirm-result-start',
                    'content_ref': digest(ctx),
                    'nonce': scope['launch_nonce'],
                    'issued_at': started.isoformat(),
                    'expires_at': expiry.isoformat(),
                }
            )
            signer = keys['reviewer'] if mode in ('success', 'guarded', 'prewarmed') else keys['observer']
            send(
                {
                    'kind': 'start-confirmed',
                    'context': wire(ctx).hex(),
                    'proof': {
                        'statement': statement.hex(),
                        'signature': signer.sign(statement).hex(),
                        'nonce': scope['launch_nonce'],
                    },
                }
            )
            if mode == 'denied':
                assert process.wait(timeout=15) == 125
            else:
                packet = receive('signed-partial-result')
                result = json.loads(bytes.fromhex(packet['wire']))
                assert result['payload']['binding'] == binding
                result_public.verify(bytes.fromhex(result['signature']), wire(result['payload']))
                assert result['payload']['facts']['execution_authorized'] is False
                assert result['payload']['facts']['full_preflight_verified'] is False
                assert process.wait(timeout=15) == 0
        info = json.loads(call(['inspect', '--type', 'container', name]))[0]
        assert info['Config']['Labels']['org.kaori.qa.temporary'] == label and info['State']['Status'] == 'exited'
        assert info['HostConfig']['NetworkMode'] == 'none' and info['HostConfig']['ReadonlyRootfs'] is True
        print('DISPOSABLE_RESULT_NAMESPACE_' + mode.upper() + '=PASS', flush=True)
    finally:
        info = subprocess.run(
            ['docker', 'inspect', '--type', 'container', name], capture_output=True, check=False, timeout=10
        )
        if info.returncode == 0:
            obj = json.loads(info.stdout)[0]
            if obj['Config']['Labels'].get('org.kaori.qa.temporary') != label:
                raise RuntimeError('Fixture identity mismatch')
            call(['rm', '-f', obj['Id']])
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        inspected = json.loads(call(['volume', 'inspect', volume]))[0]
        assert inspected['Labels']['org.kaori.qa.temporary'] == label
        call(['volume', 'rm', volume])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('child', 'host', 'key-role'))
    parser.add_argument('--worker-image')
    parser.add_argument('--tool-image')
    parser.add_argument('--case', choices=('success', 'denied', 'timeout', 'guarded', 'prewarmed'), default='success')
    args = parser.parse_args()
    if args.mode == 'child':
        child()
    elif args.mode == 'key-role':
        key_role_fixture()
    else:
        import re

        assert re.fullmatch(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}', args.worker_image)
        assert re.fullmatch(r'sha256:[a-f0-9]{64}', args.tool_image)
        host(args.worker_image, args.tool_image, args.case)


if __name__ == '__main__':
    main()
