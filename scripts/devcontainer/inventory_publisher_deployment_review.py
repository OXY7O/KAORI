"""Independent local deployment approval for inventory publisher registration."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

_ROOT = Path(__file__).resolve().parents[2]


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate candidate field.')
        result[key] = value
    return result


def review_decision(candidate: dict, *, target: str, confirm, sign, clock) -> dict:
    """Sign only the displayed registration scope after explicit private-console consent."""
    expected = {
        'schema',
        'target',
        'cluster_id',
        'source_sha',
        'image',
        'inventory_review_event',
        'review_expires_at',
        'enrollment_authorized',
        'publication_authorized',
        'execution_authorized',
        'plan',
    }
    try:
        plan = candidate['plan']
        connection, provider = plan['connection_id'], plan['provider_id']
        cluster = str(UUID(candidate['cluster_id']))
        expiry = datetime.fromisoformat(candidate['review_expires_at'])
        if (
            set(candidate) != expected
            or candidate['schema'] not in ('kaori.inventory.publisher.local_candidate.v1',
                                           'kaori.inventory.publisher.local_setup_candidate.v1')
            or candidate['target'] != target
            or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', target) is None
            or re.fullmatch(r'[a-f0-9]{40}', candidate['source_sha']) is None
            or re.fullmatch(r'sha256:[a-f0-9]{64}', candidate['image']) is None
            or any(
                type(item) is not int or item <= 0
                for item in (connection, provider, candidate['inventory_review_event'])
            )
            or cluster != candidate['cluster_id']
            or plan['cluster_id'] != cluster
            or plan['schema'] != 'kaori.inventory.publisher.enrollment.v2'
            or plan['role'] != 'publisher'
            or plan['auth_mount'] != f'kaori-inv-{connection}-jwt'
            or re.fullmatch(r'[a-f0-9]{64}', plan['inventory_fingerprint']) is None
            or any(candidate[key] is not False for key in expected if key.endswith('_authorized'))
            or plan['execution_authorized'] is not False
            or plan['publication_authorized'] is not False
            or expiry.utcoffset() != timedelta(0)
            or not clock() < expiry <= clock() + timedelta(minutes=15)
        ):
            raise ValueError()
        (pem,) = plan['auth_config']['jwt_validation_pubkeys']
        if (
            not isinstance(pem, str)
            or not 0 < len(pem) <= 1024
            or not pem.isascii()
            or not pem.startswith('-----BEGIN PUBLIC KEY-----\n')
        ):
            raise ValueError()
        raw = _canonical(candidate)
        if len(raw) > 32768:
            raise ValueError()
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError('Not a current candidate for this local deployment.') from None
    setup_only = candidate['schema'] == 'kaori.inventory.publisher.local_setup_candidate.v1'
    digest = sha256(raw).hexdigest()
    summary = '\n'.join(
        (
            'Publisher registration only. This does not publish inventory or run Kubespray.',
            *(['Initial setup from a PENDING request; this is not an inventory approval.'] if setup_only else []),
            f'Target: {target}; OpenBao provider: {provider}; connection: {connection}; review: {candidate["inventory_review_event"]}',
            f'OpenBao cluster: {cluster}',
            f'Inventory fingerprint: {plan["inventory_fingerprint"]}',
            f'Publisher public key SHA-256: {sha256(pem.encode("ascii")).hexdigest()}',
            f'Installed source: {candidate["source_sha"]}; image: {candidate["image"]}',
            f'Candidate SHA-256: {digest}',
        )
    )
    phrase = 'APPROVE ' + digest[:16]
    if not hmac.compare_digest(confirm(summary, phrase).encode('utf-8'), phrase.encode('ascii')):
        raise ValueError('Publisher registration was not approved.')
    issued = clock()
    if not issued < expiry:
        raise ValueError('Review expired before deployment approval.')
    decision = {
        'schema': 'kaori.inventory.publisher.local_decision.v1',
        'action': 'enroll_inventory_publisher_setup' if setup_only else 'enroll_inventory_publisher',
        'candidate_sha256': digest,
        'issued_at': issued.isoformat(),
        'expires_at': min(expiry, issued + timedelta(minutes=5)).isoformat(),
    }
    signature = sign(_canonical(decision))
    if type(signature) is not bytes or len(signature) != 64:
        raise ValueError('Deployment signing failed.')
    return {**decision, 'signature': signature.hex()}


def _sign_existing(statement: bytes, custody: Path, host: dict) -> bytes:
    if not (custody / 'root.key').is_file() or not (custody / 'root.pub').is_file():
        raise ValueError('Existing deployment signer is required; no key was created.')
    host['ensure_deployment_signer'](custody)
    openssl = shutil.which('openssl')
    if openssl is None:
        raise ValueError('OpenSSL is required.')
    with tempfile.TemporaryDirectory(prefix='kaori-publisher-decision-') as directory:
        source = Path(directory) / 'statement'
        source.write_bytes(statement)
        result = subprocess.run(
            [openssl, 'pkeyutl', '-sign', '-rawin', '-inkey', str(custody / 'root.key'), '-in', str(source)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
    if result.returncode != 0:
        raise ValueError('Deployment signing failed.')
    return result.stdout


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--requester', type=int, required=True)
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(32769)
    try:
        if os.name != 'posix' or args.requester < 1 or not 0 < len(raw) <= 32768 or not raw.isascii():
            raise ValueError('Local WSL/Linux deployment review required.')
        host = runpy.run_path(str(_ROOT / '.devcontainer/initialize-portable.py'))
        _, _, identity, _ = host['preflight']()
        candidate = json.loads(raw, object_pairs_hook=_unique)
        custody = Path.home() / '.kaori-deployment-signers' / identity

        def confirm(summary: str, phrase: str) -> str:
            with open('/dev/tty', encoding='utf-8') as reader, open('/dev/tty', 'w', encoding='utf-8') as writer:
                writer.write(summary + '\nType ' + phrase + ' to approve, or Enter to cancel: ')
                writer.flush()
                return reader.readline(128).strip()

        decision = review_decision(
            candidate,
            target='kaori-dev-fresh-vscode-' + identity[:16],
            confirm=confirm,
            sign=lambda statement: _sign_existing(statement, custody, host),
            clock=lambda: datetime.now(UTC),
        )
        plan = candidate['plan']
        packet = dict(
            connection=plan['connection_id'],
            provider=plan['provider_id'],
            requester=args.requester,
            review_event=candidate['inventory_review_event'],
            public_pem=plan['auth_config']['jwt_validation_pubkeys'][0],
            decision=decision,
        )
        result = subprocess.run(
            [sys.executable, str(_ROOT / '.devcontainer/initialize-portable.py'),
             '--stage-inventory-publisher-setup' if candidate['schema'] == 'kaori.inventory.publisher.local_setup_candidate.v1'
             else '--stage-inventory-publisher'],
            input=_canonical(packet),
            cwd=_ROOT,
            check=False,
        )
        if result.returncode != 0:
            raise ValueError('Installer rejected the signed candidate; publisher remains unchanged.')
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        raise SystemExit('Publisher registration decision not staged; no publisher was enrolled.') from None


if __name__ == '__main__':
    main()
