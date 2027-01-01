"""One protected source-receipt signer process; no caller-selectable path or token."""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from scripts.devcontainer.combined_native_setup_host_job import _Frames
from scripts.devcontainer.combined_native_setup_owner_transport import LABEL, _stop
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_provider_source_signer_public import (
    IDENTITY,
    SourceSignerContext,
    source_receipt_statement,
)
from scripts.devcontainer.portable_worker_custody_setup import _job, _mount

ROOT = Path(__file__).resolve().parents[2]


def _deny():
    return ValueError('Protected native source signer job refused')


def context_wire(context):
    return dict(asdict(context), issued_at=context.issued_at.isoformat(), expires_at=context.expires_at.isoformat())


def read_context(value):
    if type(value) is not dict or set(value) != set(SourceSignerContext.__dataclass_fields__):
        raise _deny()
    return SourceSignerContext(
        **dict(
            value,
            issued_at=datetime.fromisoformat(value['issued_at']),
            expires_at=datetime.fromisoformat(value['expires_at']),
        )
    )


def main():
    from scripts.devcontainer.native_provider_source_signer import sign_source_receipt

    if os.geteuid() != 1000 or sys.stdin.isatty() or sys.stdout.isatty():
        raise _deny()

    def receive():
        raw = sys.stdin.buffer.readline(65537)
        if not 0 < len(raw) <= 65536 or not raw.endswith(b'\n'):
            raise _deny()
        value = json.loads(raw)
        if canonical(value) + b'\n' != raw:
            raise _deny()
        return value

    def send(value):
        sys.stdout.buffer.write(canonical(value) + b'\n')
        sys.stdout.buffer.flush()

    packet = receive()
    if type(packet) is not dict or set(packet) != {'context', 'statement'}:
        raise _deny()
    context = read_context(packet['context'])
    statement = bytes.fromhex(packet['statement'])

    def read_current():
        send({'op': 'current'})
        row = receive()
        if type(row) is not dict or set(row) != {'value'}:
            raise _deny()
        return read_context(row['value'])

    result = sign_source_receipt(
        context=context, statement=statement, read_current=read_current, clock=lambda: datetime.now(UTC)
    )
    send({'signature': result.hex()})


def require_signer_child_absent(*, docker_context, name, nonce, image):
    """Read daemon inventory even after the attached CLI process exits."""
    args = ['docker', '--context', docker_context]

    def inventory():
        result = subprocess.run(
            [*args, 'ps', '-a', '--no-trunc', '--filter', 'name=^/' + name + '$', '--format', '{{.ID}}|{{.Names}}'],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if result.returncode != 0:
            raise _deny()
        return result.stdout.strip().splitlines() if result.stdout.strip() else []

    rows = inventory()
    if not rows:
        return
    if len(rows) != 1:
        raise _deny()
    ident, actual_name = rows[0].split('|')
    if actual_name != name or re.fullmatch(r'[a-f0-9]{64}', ident) is None:
        raise _deny()
    probe = subprocess.run(
        [
            *args,
            'inspect',
            '--type',
            'container',
            '--format',
            '{{.Name}}|{{.Image}}|{{.Id}}|{{index .Config.Labels "' + LABEL + '"}}',
            ident,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if probe.returncode != 0 or probe.stdout.strip().split('|') != ['/' + name, image, ident, nonce]:
        raise _deny()
    subprocess.run([*args, 'rm', '-f', ident], check=True, capture_output=True, timeout=30)
    if inventory():
        raise _deny()
    # Cessation was restored, but the earlier result is uncertain.
    raise _deny()


def qualify_mounted_source(source):
    """The fixed read-only mounted code must match the exact installed Git checkout."""
    if re.fullmatch(r'[a-f0-9]{40}', source) is None:
        raise _deny()
    head = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True, timeout=10).strip()
    dirty = subprocess.check_output(
        ['git', '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=all', '--', 'app', 'scripts'],
        text=True,
        timeout=15,
    ).strip()
    if head != source or dirty:
        raise _deny()


def invoke_source_receipt_signer(host, *, context, statement, read_current, clock):
    """Fixed host job with exactly one signer identity and independently live readback.

    The protected source producer supplies the selected context and a current
    catalog/registration/receipt qualified read port. No UI or arbitrary key
    input, no pooled signing token, no Docker socket mounted in the child.
    """
    process = None
    try:
        expected = canonical(source_receipt_statement(context))
        wire = context_wire(context)
        project = context.scope['project']
        if (
            statement != expected
            or host.permit.project != project
            or host.permit.cluster_id != context.scope['cluster']
            or host.permit.source_sha != context.scope['source']
            or host.permit.workspace_image != context.scope['image']
            or host.permit.connection_id != context.scope['connection_id']
        ):
            raise _deny()

        def qualify():
            host.runtime()
            qualify_mounted_source(context.scope['source'])
            if (
                read_current() != context
                or context_wire(context) != wire
                or not context.issued_at <= clock() < context.expires_at
            ):
                raise _deny()
            return wire

        qualify()
        nonce = secrets.token_hex(16)
        name = 'kaori-native-provider-signer-' + nonce
        args = _job(project, str(ROOT), network=project + '_default')
        args.extend(
            [
                '--name',
                name,
                '--label',
                LABEL + '=' + nonce,
                '--interactive',
                '--mount',
                _mount(
                    project,
                    'combined-independent-witness/provider-signer/' + context.purpose + '/identity.pem',
                    IDENTITY,
                ),
                '--mount',
                _mount(project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                host.permit.job_image,
                '-B',
                '-m',
                'scripts.devcontainer.native_provider_source_signer_job',
            ]
        )
        process = subprocess.Popen(
            ['docker', '--context', host.context, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        frames = _Frames(process, time.monotonic() + min(90, (context.expires_at - clock()).total_seconds()))
        frames.send({'context': wire, 'statement': statement.hex()})
        count = 0
        while True:
            row = frames.receive()
            if row == {'op': 'current'}:
                count += 1
                if count > 8:
                    raise _deny()
                frames.send({'value': qualify()})
            elif type(row) is dict and set(row) == {'signature'}:
                sig = bytes.fromhex(row['signature'])
                if len(sig) != 64 or count != 3:
                    raise _deny()
                from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

                Ed25519PublicKey.from_public_bytes(bytes.fromhex(context.public_key)).verify(sig, statement)
                qualify()
                process.stdin.close()
                if process.wait(timeout=15) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                qualify()
                return sig
            else:
                raise _deny()
    except Exception:
        raise _deny() from None
    finally:
        if process is not None:
            try:
                _stop(process, context=host.context, name=name, nonce=nonce, image=host.permit.job_image)
            finally:
                require_signer_child_absent(
                    docker_context=host.context, name=name, nonce=nonce, image=host.permit.job_image
                )
            if not process.stdin.closed:
                process.stdin.close()
            process.stdout.close()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('ABORT: protected native source signer job refused') from None
