"""One explicit Development operator-console publication from KAORI modal.

The app records a non-authorizing, fresh Checker attestation only.
The independently controlled console owner must explicitly launch this bounded
host-side operation after reviewing the exact request reference. Existing key
custody only, no unattended scheduler, no SSH, no credential grant or trust.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import portable_console_authority as console

evidence = console.evidence
job = console.job
metadata = console.metadata
ROOT = console.ROOT


def qualify_packet(packet_raw, targets_raw, *, connection, checker, ref, now):
    """Independently verify the exact public request before accessing signer custody."""
    packet = json.loads(packet_raw)
    target_packet = json.loads(targets_raw)
    body = packet['attestation']
    fields = {
        'schema',
        'connection_id',
        'checker_id',
        'batch_ref',
        'observations',
        'nonce',
        'observed_at',
        'expires_at',
        'trust_authorized',
        'execution_authorized',
    }
    previous_refs = body.get('previous_refs')
    if previous_refs is not None:
        fields.add('previous_refs')
    job.require(
        type(packet) is dict
        and set(packet) == {'targets', 'attestation', 'request_ref', 'console_pin', 'issuer_pin'}
        and all(
            type(packet[k]) is str and re.fullmatch(r'[a-f0-9]{64}', packet[k]) is not None
            for k in ('console_pin', 'issuer_pin')
        )
        and packet['console_pin'] != packet['issuer_pin']
        and evidence.canonical(packet) == packet_raw
        and evidence.canonical(packet['targets']) == targets_raw
        and target_packet['connection_id'] == connection
        and type(body) is dict
        and set(body) == fields
        and body['schema'] == 'kaori.automation.operator_console_observation.v1'
        and body['connection_id'] == connection
        and body['checker_id'] == checker
        and body['trust_authorized'] is False
        and body['execution_authorized'] is False
        and body['batch_ref'] == hashlib.sha256(targets_raw).hexdigest()
        and re.fullmatch(r'[a-f0-9]{64}', body['nonce']) is not None
        and packet['request_ref'] == ref == hashlib.sha256(evidence.canonical(body)).hexdigest(),
        'Exact human console attestation not qualified',
    )
    observed_at = datetime.fromisoformat(body['observed_at'])
    expires = datetime.fromisoformat(body['expires_at'])
    job.require(
        observed_at.utcoffset() == timedelta(0)
        and expires.utcoffset() == timedelta(0)
        and observed_at.isoformat() == body['observed_at']
        and expires.isoformat() == body['expires_at']
        and observed_at <= now < expires == observed_at + timedelta(minutes=10),
        'Console request expired',
    )
    rows = target_packet['targets']
    job.require(
        0 < len(rows) <= 32
        and type(body['observations']) is dict
        and set(body['observations']) == {str(r['target']['assignment_id']) for r in rows}
        and all(
            type(r['target']['assignment_id']) is int
            and r['target']['connection_id'] == connection
            and r['target']['verified_by_user_id'] == checker
            and r['target']['requested_by_user_id'] != checker
            and r['target']['revision_number'] >= 3
            for r in rows
        ),
        'Exact console cohort changed',
    )
    job.require(
        previous_refs is None
        or (
            type(previous_refs) is dict
            and set(previous_refs) == set(body['observations'])
            and all(
                type(x) is str and re.fullmatch(r'sha256:[a-f0-9]{64}', x) is not None for x in previous_refs.values()
            )
            and len(set(previous_refs.values())) == len(previous_refs)
        ),
        'Exact console predecessor set changed',
    )
    return body, rows, observed_at


def read_request(target, source, connection, checker, ref, *, initial=False):
    evidence.exact_source(source)
    args = metadata.workspace_args(target)
    cid = args[args.index('python') - 1]
    job.require(
        job._docker('exec', '--user', '1000:1000', '-w', '/workspace/kaori', cid, 'git', 'rev-parse', 'HEAD') == source,
        'Workspace source differs',
    )
    args[args.index(cid) : args.index(cid)] = ['-e', 'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1']
    command = [
        *args,
        '-m',
        'scripts.operator_console_workspace',
        '--connection',
        str(connection),
        '--checker',
        str(checker),
        '--request-ref',
        ref,
    ]
    if initial:
        command.append('--initial')
    result = subprocess.run(command, capture_output=True, cwd=ROOT, timeout=90)
    job.require(result.returncode == 0 and 0 < len(result.stdout) <= 65536, 'Independent console request refused')
    return result.stdout


def claim_once(custody, body, ref):
    # Exclusive claim by exact batch, never by a replaceable request nonce.
    job.require(re.fullmatch(r'[a-f0-9]{64}', body['batch_ref']) is not None, 'Invalid batch')
    fd = os.open(custody, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        job.require(
            info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700, 'Independent custody unavailable'
        )
        previous_refs = body.get('previous_refs')
        generation = body['batch_ref']
        if previous_refs is not None:
            job.require(
                type(previous_refs) is dict
                and previous_refs
                and all(
                    type(x) is str and re.fullmatch(r'sha256:[a-f0-9]{64}', x) is not None
                    for x in previous_refs.values()
                ),
                'Invalid generation',
            )
            generation = hashlib.sha256(
                evidence.canonical({'batch_ref': body['batch_ref'], 'previous_refs': previous_refs})
            ).hexdigest()
        name = 'operator-console-' + generation + '.claim'
        handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(handle, 'wb') as stream:
            stream.write(
                evidence.canonical(
                    dict(
                        schema='kaori.automation.operator_console_claim.v1',
                        request_ref=ref,
                        batch_ref=body['batch_ref'],
                        **({'previous_refs': previous_refs} if previous_refs is not None else {}),
                    )
                )
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)


def renewal_payloads(payloads, body, ref):
    """Bind all independently observed members to the same exact new generation."""
    previous_refs = body.get('previous_refs')
    if previous_refs is None:
        return payloads
    job.require(
        ref == hashlib.sha256(evidence.canonical(body)).hexdigest()
        and set(previous_refs) == {str(p['target']['assignment_id']) for p in payloads}
        and len(previous_refs) == len(payloads),
        'Exact renewal payload cohort required',
    )
    members = sorted(
        'console-renewal-'
        + hashlib.sha256(
            evidence.canonical(
                {'target': p['target'], 'previous_ref': previous_refs[str(p['target']['assignment_id'])]}
            )
        ).hexdigest()
        + '.json'
        for p in payloads
    )
    return [
        dict(
            p,
            schema='kaori.automation.ssh_console_evidence.v2',
            previous_ref=previous_refs[str(p['target']['assignment_id'])],
            request_ref=ref,
            batch_ref=body['batch_ref'],
            members=members,
        )
        for p in payloads
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--connection', type=int, required=True)
    parser.add_argument('--checker', type=int, required=True)
    parser.add_argument('--request-ref', required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--prepare-only', action='store_true')
    group.add_argument('--publish-exact', action='store_true')
    args = parser.parse_args()
    try:
        job.require(
            os.getuid() == os.getgid() == 1000
            and not os.environ.get('DOCKER_HOST')
            and job._docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
            == 'unix:///var/run/docker.sock'
            and re.fullmatch(r'[a-f0-9]{64}', args.request_ref) is not None,
            'Exact local console owner required',
        )
        source = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        target = job.resolve_target(args.project)
        packet = read_request(target, source, args.connection, args.checker, args.request_ref, initial=True)
        raw = console.targets(target, source, args.connection, args.checker)
        body, rows, observed_at = qualify_packet(
            packet, raw, connection=args.connection, checker=args.checker, ref=args.request_ref, now=datetime.now(UTC)
        )
        payloads = []
        for row in rows:
            key, expected = console.public_pin(row, Path.home() / '.ssh' / 'known_hosts')
            observed = body['observations'][str(row['target']['assignment_id'])]
            payloads.append(console.verify_observation(row, key, expected, observed, now=observed_at))
        payloads = renewal_payloads(payloads, body, args.request_ref)
        if args.prepare_only:
            print(f'OPERATOR_CONSOLE_REQUEST_QUALIFIED={len(rows)}; no signer or publication accessed')
            return 0
        # This separate host-owner operation is deliberately not triggered by an HTTP request.
        custody = Path.home() / '.kaori-console-signers' / target.project
        pin = evidence.existing_signer_pin(custody)
        job.require(
            pin.decode('ascii').strip() == json.loads(packet)['console_pin'],
            'Existing console signer differs from mounted pin',
        )
        name = console.volume(target, create=False)
        job.require(
            read_request(target, source, args.connection, args.checker, args.request_ref, initial=True) == packet,
            'Request drift before claim',
        )
        claim_once(custody, body, args.request_ref)
        packets = []
        with tempfile.TemporaryDirectory(dir='/run/user/1000', prefix='kaori-console-ui-public-') as tmp:
            for payload in payloads:
                job.require(
                    read_request(target, source, args.connection, args.checker, args.request_ref) == packet,
                    'Request drift before signing',
                )
                sig = evidence.sign_public_proof(custody, Path(tmp), evidence.canonical(payload))
                packets.append({'target': payload['target'], 'envelope': {'payload': payload, 'signature': sig}})
        checkpoint = console.save_checkpoint(custody, raw, packets)
        print('CONSOLE_ATTESTED_CHECKPOINT=' + checkpoint, flush=True)
        for public in packets:
            job.require(
                read_request(target, source, args.connection, args.checker, args.request_ref) == packet,
                'Request drift before publication',
            )
            console.install(target, name, 'install', evidence.canonical(public))
        print(f'CONSOLE_EVIDENCE_PUBLICATION=PASS; {len(packets)} public artifacts; trust and execution unchanged')
        return 0
    except Exception:
        print(
            'Operator console publication held. Preserve custody and checkpoint; no automatic retry.', file=sys.stderr
        )
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
