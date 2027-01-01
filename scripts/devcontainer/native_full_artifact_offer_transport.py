"""Fixed protected public offer publisher, separate from full preparation."""

import os
import runpy
import secrets
import subprocess
import time
from hashlib import sha256

from scripts.devcontainer import combined_native_setup_host_job as host
from scripts.devcontainer import combined_native_setup_owner_transport as transport
from scripts.devcontainer import native_full_artifact_admission as artifact
from scripts.devcontainer.native_role_cleanup import require_signer_child_absent
from scripts.devcontainer.portable_native_setup_display import _utc


def _deny():
    return ValueError('Protected full artifact review publication refused')


def result_for(raw):
    return dict(
        state='artifact_review_required',
        offer_fingerprint=sha256(raw).hexdigest(),
        **{f: False for f in artifact.FLAGS},
    )


def run_stock_offer(raw_hex, *, checkout, read_owner, clock):
    from scripts.devcontainer.combined_native_review_mailbox import publish_full_artifact_offer

    raw = bytes.fromhex(raw_hex)
    if raw.hex() != raw_hex:
        raise _deny()
    artifact.parse_offer(raw, now=clock())

    def current():
        value = read_owner('full_artifact_offer', None)
        if value != raw_hex:
            raise _deny()
        return raw

    current()
    if (
        publish_full_artifact_offer(raw, checkout=checkout, read_current_offer=current, clock=clock)
        != sha256(raw).hexdigest()
    ):
        raise _deny()
    current()
    return result_for(raw)


def invoke_full_artifact_offer_operator(raw, *, read_current_offer, clock):
    process = None
    ceased = False
    nonce = secrets.token_hex(16)
    try:
        if os.name != 'posix':
            raise _deny()
        data = artifact.parse_offer(raw, now=clock())
        scope = data['scope']

        def current():
            if read_current_offer() != raw or artifact.parse_offer(raw, now=clock()) != data:
                raise _deny()

        current()
        portable = runpy.run_path(str(transport.ROOT / '.devcontainer/initialize-portable.py'))
        context, socket, identity, source = portable['preflight']()
        if scope['project'] != 'kaori-dev-fresh-vscode-' + identity[:16] or scope['source'] != source:
            raise _deny()
        cmd = ['docker', '--context', context]
        tag = 'kaori-dev-portable-operator:' + source
        record = (
            subprocess.check_output(
                [
                    *cmd,
                    'image',
                    'inspect',
                    '--format',
                    '{{.Id}}|{{index .Config.Labels "org.opencontainers.image.revision"}}',
                    tag,
                ],
                text=True,
                timeout=20,
            )
            .strip()
            .split('|')
        )
        if (
            len(record) != 2
            or not record[0].startswith('sha256:')
            or not host._hex(record[0][7:])
            or record[1] != source
        ):
            raise _deny()
        image = record[0]
        if (
            subprocess.check_output(
                [*cmd, 'volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', portable['STATE_VOLUME']],
                text=True,
                timeout=15,
            ).strip()
            != portable['VOLUME_LABEL'].split('=', 1)[1]
        ):
            raise _deny()
        args = portable['operator_args'](socket, identity, image, 'native-source-owner-setup')
        name = 'kaori-portable-operator-' + identity[:16]
        if (
            args[args.index('--name') + 1] != name
            or '--tty' in args
            or '--interactive' not in args
            or args[args.index('--network') + 1] != 'none'
        ):
            raise _deny()
        args[1:1] = ['--pull', 'never', '--log-driver', 'none', '--label', transport.LABEL + '=' + nonce]
        current()
        process = subprocess.Popen(
            [*cmd, *args], cwd=transport.ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        window = min(180, (_utc(data['expires_at']) - clock()).total_seconds())
        if window <= 0:
            raise _deny()
        frames = host._Frames(process, time.monotonic() + window)
        frames.send({'full_artifact_review_offer': raw.hex()})
        while True:
            row = frames.receive()
            if type(row) is dict and set(row) == {'result'}:
                if row['result'] != result_for(raw):
                    raise _deny()
                current()
                process.stdin.close()
                if process.wait(timeout=20) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                require_signer_child_absent(docker_context=context, name=name, nonce=nonce, image=image)
                ceased = True
                if portable['preflight']() != (context, socket, identity, source):
                    raise _deny()
                current()
                return row['result']
            if row != {'op': 'full_artifact_offer', 'argument': None}:
                raise _deny()
            current()
            frames.send({'value': raw.hex()})
    except Exception:
        raise _deny() from None
    finally:
        if process is not None:
            try:
                if not ceased:
                    if process.poll() is None:
                        if not process.stdin.closed:
                            process.stdin.close()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
                    running = process.poll() is None
                    try:
                        require_signer_child_absent(docker_context=context, name=name, nonce=nonce, image=image)
                    finally:
                        if running:
                            process.wait(timeout=15)
                            require_signer_child_absent(docker_context=context, name=name, nonce=nonce, image=image)
            finally:
                if not process.stdin.closed:
                    process.stdin.close()
                process.stdout.close()
