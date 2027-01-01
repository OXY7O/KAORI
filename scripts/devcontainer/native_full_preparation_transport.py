"""Separate protected full-native preparation pipe, never an operational trigger.

The independently admitted combined artifact and the existing exact installed
package must already be authorized; merely publishing a package cannot use
this path. The portable operator requalifies actual existing topology, records
the static selector and reads the exact public mount projection. No Compose
apply, request/ACK, provider registration, host access, or worker execution.
"""

import os
import runpy
import secrets
import subprocess
import time
from dataclasses import fields

from scripts.devcontainer import combined_native_setup_host_job as host
from scripts.devcontainer import combined_native_setup_owner_transport as transport
from scripts.devcontainer.combined_native_setup_launch import (
    expected_full_attachment_layout,
    validate_native_setup_request,
)
from scripts.devcontainer.fresh_native_custody_exchange import _time
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_role_cleanup import require_signer_child_absent


def _deny():
    return ValueError('Protected full native preparation incomplete; preserve attempt')


def qualify_full_request(request):
    validate_native_setup_request(request)
    if request['phase'] != 'read-full-attachment':
        raise _deny()
    return request


def qualify_full_read(frame):
    if type(frame) is not dict or set(frame) != {'op', 'argument'}:
        raise _deny()
    op, arg = frame['op'], frame['argument']
    if op in ('full_deployment', 'full_base_context'):
        if arg is not None:
            raise _deny()
        return op, arg
    op, arg = host.qualify_host_read_request(frame)
    if op not in transport.READS | {'pin'} or op == 'pin' and not arg.startswith('provider:'):
        raise _deny()
    return op, arg


def expected_coordinator(request):
    from scripts.devcontainer.combined_native_setup_host_mounts import READ_TARGETS, _mount
    from scripts.devcontainer.combined_native_setup_launch import PURPOSES

    qualify_full_request(request)
    scope = request['scope']
    return [
        *[
            _mount(scope, 'providers/' + p, '/run/kaori/combined-native-provider-observation/' + p, readonly=True)
            for p in sorted(PURPOSES)
        ],
        _mount(scope, 'authority', READ_TARGETS['authority'], readonly=True),
        _mount(scope, 'evidence', READ_TARGETS['evidence'], readonly=True),
        _mount(scope, 'policy/' + request['policy_generation'], READ_TARGETS['policy'], readonly=True),
    ]


def qualify_full_result(request, result):
    qualify_full_request(request)
    qualified = host.qualify_native_setup_result(request, result)
    if canonical(qualified['attachment']) != canonical(
        expected_full_attachment_layout(request, expected_coordinator(request))
    ):
        raise _deny()
    return qualified


def bind_full_owner_reads(request, *, ports, clock):
    qualify_full_request(request)
    if type(ports) is not host.ProtectedNativeSetupHostPorts or not all(
        callable(getattr(ports, f.name)) for f in fields(ports)
    ):
        raise _deny()
    request_wire = canonical(request)
    read_base = host.bind_current_full_base(request, ports.read_full_base_context, clock=clock)

    def current():
        if canonical(request) != request_wire or not _time(request['issued_at']) <= clock() < _time(
            request['expires_at']
        ):
            raise _deny()
        context = host.require_current_context(request, ports)
        host.require_full_deployment(request, ports)
        if not _time(request['issued_at']) <= clock() < _time(request['expires_at']):
            raise _deny()
        return context

    def read(frame):
        op, arg = qualify_full_read(frame)
        context = current()
        if op == 'current_context':
            return context
        if op == 'full_deployment':
            value = host.require_full_deployment(request, ports)
        elif op == 'full_base_context':
            value = read_base()
        elif op in context:
            value = context[op]
        elif op == 'owner':
            root, excluded = ports.read_owner_authorities()
            if (
                type(root) is not bytes
                or len(root) != 32
                or type(excluded) is not tuple
                or any(type(k) is not bytes or len(k) != 32 for k in excluded)
            ):
                raise _deny()
            value = [root.hex(), [k.hex() for k in excluded]]
        elif op == 'pin':
            value = ports.read_native_pin(arg)
            if (
                value is None
                or type(value) is not dict
                or set(value) != {'public_key', 'authority_ref'}
                or not all(host._hex(v) for v in value.values())
            ):
                raise _deny()
        else:
            value = getattr(ports, 'read_' + op.replace('policy', 'policy_generation'))()
            if value is not None and not host._hex(value):
                raise _deny()
        current()
        return value

    def final():
        current()
        read_base()
        current()

    final()
    return read, final


def invoke_full_native_preparation_operator(request, *, ports, clock):
    """Private explicit full preparation; admitted plan reader must be supplied.

    The actual UI-first deployment/plan authority is a separate prerequisite.
    No generic CLI, implicit fallback to partial, or caller-supplied role plan.
    """
    process = None
    ceased = False
    nonce = secrets.token_hex(16)
    try:
        if os.name != 'posix':
            raise _deny()
        read, current = bind_full_owner_reads(request, ports=ports, clock=clock)
        portable = runpy.run_path(str(transport.ROOT / '.devcontainer/initialize-portable.py'))
        context, socket, identity, source = portable['preflight']()
        scope = request['scope']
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
        if args[args.index('--name') + 1] != name or '--tty' in args or '--interactive' not in args:
            raise _deny()
        args[1:1] = ['--pull', 'never', '--log-driver', 'none', '--label', transport.LABEL + '=' + nonce]
        current()
        process = subprocess.Popen(
            [*cmd, *args], cwd=transport.ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        window = min(1200, (_time(request['expires_at']) - clock()).total_seconds())
        if window <= 0:
            raise _deny()
        frames = host._Frames(process, time.monotonic() + window)
        frames.send({'full_native_preparation': request})
        while True:
            row = frames.receive()
            if type(row) is dict and set(row) == {'result'}:
                result = qualify_full_result(request, row['result'])
                current()
                process.stdin.close()
                if process.wait(timeout=20) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                require_signer_child_absent(docker_context=context, name=name, nonce=nonce, image=image)
                ceased = True
                if portable['preflight']() != (context, socket, identity, source):
                    raise _deny()
                current()
                return result
            frames.send({'value': read(row)})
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
