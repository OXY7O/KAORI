"""Actual disposable reviewer role channel, synthetic appointment only.

Measures one prewarm and repeated independent real Ed25519 role exchanges. No
live credentials, DB, provider, host SSH, or Docker socket in the role.
"""

from __future__ import annotations

import argparse
import json
import os
import select
import subprocess
import sys
import time
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from uuid import uuid4


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def prepare():
    from app.bootstrap.result_transaction_operator import LaunchIdentity, OwnerRequest, request_wire
    from app.bootstrap.runtime_decision_operator import encode_projection, project_current_decisions
    from scripts.devcontainer.worker_authority_principals import _encode
    from tests.integrations.test_runtime_decision_delivery_5562 import current

    p, keys, ledger, prep, review, scope, now, _ = getattr(current, '__wrapped__')()
    projection = project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    assert projection is not None
    launch = LaunchIdentity(str(uuid4()), uuid4().hex * 2, 'a' * 64)
    activation = OwnerRequest('activate', launch, projection.scope, encode_projection(projection))
    result_scope = {k: scope[k] for k in ('request_fingerprint', 'worker_identity', 'runtime_identity')}
    result_scope.update({'job_public_id': str(uuid4()), 'task_id': launch.task_id, 'launch_nonce': launch.launch_nonce})
    print(
        json.dumps(
            {
                'appointment': _encode(p).hex(),
                'key': keys['reviewer'].private_bytes_raw().hex(),
                'launch': asdict(launch),
                'activation': request_wire(activation).hex(),
                'scope': result_scope,
            }
        )
    )


def role():
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.bootstrap.result_transaction_operator import LaunchIdentity
    from scripts.devcontainer.worker_authority_principals import parse_appointment
    from scripts.devcontainer.worker_result_ledger_session import RoleSession, reviewer_response, serve_role

    packet = json.loads(sys.stdin.buffer.readline(16385))
    p = parse_appointment(bytes.fromhex(packet['appointment']))
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(packet['key']))
    session = RoleSession(p, LaunchIdentity(**packet['launch']), 'reviewer')
    serve_role(
        session,
        sys.stdin.buffer,
        sys.stdout.buffer,
        current=lambda: True,
        invoke=lambda op, nonce, raw: reviewer_response(session, key, op, nonce, raw, now=datetime.now(UTC)),
    )


def verify():
    from datetime import datetime

    from app.bootstrap.result_key_operator import result_read_ref
    from app.bootstrap.result_transaction_operator import decode_request, request_ref
    from scripts.devcontainer.worker_authority_principals import parse_appointment, verify_role_proof
    from scripts.devcontainer.worker_ledger_transport import decode_read_proof

    packet = json.loads(sys.stdin.buffer.read(262145))
    p = parse_appointment(bytes.fromhex(packet['appointment']))
    for row in packet['proofs']:
        raw = bytes.fromhex(row['body'])
        proof = decode_read_proof(bytes.fromhex(row['proof']), expected_nonce=row['nonce'])
        assert proof is not None
        now = datetime.fromisoformat(row['checked_at'])
        if row['operation'] == 'owner-prove':
            req = decode_request(raw, p, now=now)
            assert req is not None
            ref, operation = request_ref(p, req), 'authorize-result-transaction'
        else:
            ref, operation = result_read_ref(p, json.loads(raw)['scope']), 'read-result-key'
        assert verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation=operation,
            content_ref=ref,
            nonce=row['nonce'],
            now=now,
        )
    assert len(packet['proofs']) == 13
    print('NATIVE_ROLE_SIGNATURES=PASS')


def host(image: str):
    from datetime import UTC, datetime

    root = Path(__file__).resolve().parents[2]
    label = uuid4().hex
    args = [
        '--pull',
        'never',
        '--network',
        'none',
        '--user',
        '1000:1000',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges:true',
        '--log-driver',
        'none',
        '--label',
        'kaori.fixture=' + label,
        '-i',
        '--workdir',
        '/workspace/kaori',
        '--mount',
        f'type=bind,source={root},target=/workspace/kaori,readonly',
        '--entrypoint',
        'python',
        image,
        '-B',
        '-m',
        'tests.integrations.result_role_session_native_5562',
    ]
    packet = json.loads(subprocess.check_output(['docker', 'run', '--rm', *args, 'prepare'], timeout=20))
    ident = subprocess.check_output(['docker', 'create', *args, 'role'], timeout=20).decode().strip()
    start = time.monotonic()
    process = subprocess.Popen(
        ['docker', 'start', '-ai', ident],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    try:
        reader, writer = process.stdout, process.stdin
        assert reader is not None and writer is not None

        def send(obj):
            writer.write(wire(obj) + b'\n')
            writer.flush()

        def receive():
            result = bytearray()
            deadline = time.monotonic() + 15
            while b'\n' not in result:
                remaining = deadline - time.monotonic()
                assert remaining > 0 and select.select([reader], [], [], remaining)[0]
                data = os.read(reader.fileno(), 65536)
                assert data and len(result) + len(data) <= 400128
                result.extend(data)
            assert result.endswith(b'\n') and result.count(b'\n') == 1
            return json.loads(result)

        send({k: packet[k] for k in ('appointment', 'key', 'launch')})
        assert receive() == {
            'schema': 'kaori.automation.result_role_ready.v1',
            'role': 'reviewer',
            'launch': packet['launch'],
        }
        warm = time.monotonic() - start
        started = time.monotonic()
        send({'activation': packet['activation']})
        assert receive() == {'bound': sha256(bytes.fromhex(packet['activation'])).hexdigest()}
        proofs = []
        for i in range(13):
            operation = 'owner-prove' if i == 0 else 'result-prove'
            nonce = uuid4().hex * 2
            body = packet['activation'] if i == 0 else wire({'scope': packet['scope']}).hex()
            send(
                {
                    'schema': 'kaori.automation.result_role_request.v1',
                    'operation': operation,
                    'nonce': nonce,
                    'wire': body,
                }
            )
            out = receive()
            assert out['operation'] == operation and out['nonce'] == nonce
            assert out['request_ref'] == sha256(bytes.fromhex(body)).hexdigest()
            proofs.append(
                {
                    'operation': operation,
                    'nonce': nonce,
                    'body': body,
                    'proof': out['wire'],
                    'checked_at': datetime.now(UTC).isoformat(),
                }
            )
        elapsed = time.monotonic() - started
        writer.close()
        assert process.wait(timeout=10) == 0 and not reader.read(1)
        proof = subprocess.check_output(
            ['docker', 'run', '--rm', *args, 'verify'],
            input=wire({'appointment': packet['appointment'], 'proofs': proofs}),
            timeout=20,
        )
        assert proof.strip() == b'NATIVE_ROLE_SIGNATURES=PASS'
        print(
            f'NATIVE_PREWARMED_REVIEWER=PASS; prewarm={warm:.3f}s; bind+13 signed exchanges={elapsed:.3f}s; isolated fixture only'
        )
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        row = json.loads(subprocess.check_output(['docker', 'inspect', ident], timeout=10))[0]
        assert row['Id'] == ident and row['Config']['Labels']['kaori.fixture'] == label
        assert subprocess.check_output(['docker', 'rm', '-f', ident], timeout=10).decode().strip() == ident
        assert not subprocess.check_output(
            ['docker', 'ps', '-aq', '--filter', 'label=kaori.fixture=' + label], timeout=10
        ).strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('host', 'prepare', 'role', 'verify'))
    parser.add_argument('--tool-image')
    args = parser.parse_args()
    if args.mode == 'host':
        assert args.tool_image
        host(args.tool_image)
    elif args.mode == 'prepare':
        prepare()
    elif args.mode == 'role':
        role()
    else:
        verify()


if __name__ == '__main__':
    main()
