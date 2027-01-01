"""Stock portable installer host: fixed public native setup phase launch and readback.

No App route, generic operation, provider token, role private key, Docker
socket or network in the isolated package child. The owner service supplies
independently authenticated current metadata and explicit approvals and holds
the existing installer lifecycle locks. This module does not deploy a service
or grant authority; it invokes only the fixed native phase.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import selectors
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, fields
from hashlib import sha256

from scripts.devcontainer.combined_native_setup_launch import (
    CATALOG_PHASES,
    ENROLLMENT_PHASES,
    FULL_SELECTION_PHASES,
    MAX_FRAME,
    PURPOSES,
    RENEWAL_PHASES,
    SOURCE_PHASES,
    canonical,
    public_custody_readback,
    validate_native_setup_request,
)
from scripts.devcontainer.fresh_native_custody_retirement import _locks, _state
from scripts.devcontainer.portable_docker import PARENT, ROOT, VOLUME
from scripts.devcontainer.portable_technical_witness_install import (
    read_technical_custody_preflight,
    recheck_qualified_technical_custody,
)
from scripts.devcontainer.portable_worker_custody_setup import _docker, _git, _job, _read_private

LABEL = 'org.kaori.native-source-setup'
CUSTODY_ROLES = {'appointment', 'dns-policy', *('witness:' + p for p in PURPOSES)}
ALL_ROLES = CUSTODY_ROLES | {'provider:' + p for p in PURPOSES}
WRITE_PHASES = {
    'publish-source-identity',
    'prepare-enrollment',
    'prepare-renewal',
    'publish-package',
    'publish-status',
    'activate-package',
    'select-package',
    'publish-full-selection',
}
READ_OPS = {
    'current_context',
    'scope',
    'custody',
    'owner',
    'policy',
    'catalog_fingerprint',
    'catalog_approval',
    'package_fingerprint',
    'intent_approval',
    'renewal_approval',
    'roles',
    'deployment',
    'full_base_context',
}


def _deny():
    return ValueError('Protected native setup host job refused; preserve attempt')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{' + str(size) + '}', value) is not None


def native_setup_phase_command(request, *, checkout, nonce):
    mounts = validate_native_setup_request(request)
    if not _hex(nonce, 32):
        raise _deny()
    scope = request['scope']
    args = _job(scope['project'], checkout, network='none')
    if request['phase'] in WRITE_PHASES or request['phase'] in ('read-enrollment', 'read-renewal'):
        # The public owner-journal reader is intentionally root-only; its
        # exact mount is read-only and all capabilities remain dropped.
        args[args.index('--user') + 1] = '0:0'
    args.extend(['--interactive', '--name', 'kaori-native-source-setup-' + nonce, '--label', LABEL + '=' + nonce])
    for mount in mounts:
        args.extend(['--mount', mount])
    return [*args, scope['image'], '-B', '-m', 'scripts.devcontainer.combined_native_setup_job']


def qualify_host_read_request(frame):
    if type(frame) is not dict or set(frame) != {'op', 'argument'} or type(frame['op']) is not str:
        raise _deny()
    op, argument = frame['op'], frame['argument']
    if op == 'pin':
        if type(argument) is not str or argument not in ALL_ROLES:
            raise _deny()
    elif op == 'origin':
        if not _hex(argument, 40):
            raise _deny()
    elif op not in READ_OPS or argument is not None:
        raise _deny()
    return op, argument


def _roles(value, scope):
    names = {
        'authority-writer',
        'evidence-writer',
        'result-owner',
        'provider-reader',
        'passive-worker',
        'policy-writer',
        'policy-reader',
        'coordinator',
        *('provider-writer:' + p for p in PURPOSES),
    }
    if type(value) is not dict or not set(value) <= names:
        raise _deny()
    result = {}
    for role, mounts in value.items():
        if type(mounts) not in (tuple, list) or len(mounts) > 16:
            raise _deny()
        rows = []
        for mount in mounts:
            if type(mount) is not str or len(mount) > 1024:
                raise _deny()
            parts = mount.split(',')
            row = dict(v.split('=', 1) if '=' in v else (v, True) for v in parts)
            if (
                len(parts) != len(row)
                or not set(row) <= {'type', 'source', 'volume-subpath', 'volume-nocopy', 'target', 'readonly'}
                or row.get('type') != 'volume'
                or row.get('source') != VOLUME
                or type(row.get('volume-subpath')) is not str
                or not row['volume-subpath'].startswith(scope['project'] + '/combined-independent-witness/')
                or not re.fullmatch(r'[a-zA-Z0-9_./-]+', row['volume-subpath'])
                or '..' in row['volume-subpath'].split('/')
                or row.get('volume-nocopy') is not True
                or type(row.get('target')) is not str
                or not re.fullmatch(r'/run/kaori/[a-zA-Z0-9_./-]+', row['target'])
                or '..' in row['target'].split('/')
                or ('readonly' in row and row['readonly'] is not True)
            ):
                raise _deny()
            rows.append(mount)
        result[role] = rows
    return result


def qualify_native_setup_result(request, value):
    phase = request['phase']
    if phase == 'publish-source-identity':
        if (
            type(value) is not dict
            or set(value)
            != {
                'state',
                'purpose',
                'receipt_fingerprint',
                'execution_authorized',
                'mutation_authorized',
                'full_preflight_verified',
            }
            or value['state'] not in ('published', 'already-recorded')
            or value['purpose'] != request['source_purpose']
            or value['receipt_fingerprint'] != sha256(bytes.fromhex(request['source_receipt_wire'])).hexdigest()
            or any(
                value[k] is not False
                for k in ('execution_authorized', 'mutation_authorized', 'full_preflight_verified')
            )
        ):
            raise _deny()
        return value
    states = {
        'prepare-enrollment': {'enrollment_prepared'},
        'read-enrollment': {'enrollment_recorded'},
        'prepare-renewal': {'renewal_prepared'},
        'read-renewal': {'renewal_recorded'},
        'prepare-package': {'approval_required'},
        'publish-package': {'published', 'already-recorded'},
        'read-package': {'package_recorded'},
        'publish-status': {'published', 'already-recorded'},
        'activate-package': {'activation_recorded'},
        'select-package': {'active'},
        'read-installed-package': {'setup_required', 'setup_recorded'},
        'prepare-full-selection': {'selection_prepared'},
        'publish-full-selection': {'published', 'already-recorded'},
        'read-full-selection': {'selection_recorded'},
        'read-full-attachment': {'attachment_prepared'},
    }
    extra = {'prepare-package': {'intent_wire', 'intent_fingerprint'}, 'read-package': {'roles'}}.get(phase, set())
    if phase in FULL_SELECTION_PHASES:
        extra = {'selection_fingerprint'}
        if phase == 'read-full-attachment':
            extra.add('attachment')
    if (
        type(value) is not dict
        or set(value)
        != {
            'state',
            'registered_count',
            'unavailable_count',
            'execution_authorized',
            'mutation_authorized',
            'full_preflight_verified',
            *extra,
        }
        or value['state'] not in states[phase]
        or type(value['registered_count']) is not int
        or type(value['unavailable_count']) is not int
        or not 0 <= value['registered_count'] <= 4
        or (phase in ENROLLMENT_PHASES | RENEWAL_PHASES and not value['registered_count'])
        or value['registered_count'] + value['unavailable_count'] != 4
        or any(
            value[k] is not False for k in ('execution_authorized', 'mutation_authorized', 'full_preflight_verified')
        )
    ):
        raise _deny()
    if phase in FULL_SELECTION_PHASES and (
        value['registered_count'] != 4 or value['unavailable_count'] != 0 or not _hex(value['selection_fingerprint'])
    ):
        raise _deny()
    if phase == 'prepare-package':
        raw = value['intent_wire']
        if (
            type(raw) is not str
            or not 0 < len(raw) <= 16384
            or re.fullmatch(r'(?:[a-f0-9]{2})+', raw) is None
            or not _hex(value['intent_fingerprint'])
            or sha256(bytes.fromhex(raw)).hexdigest() != value['intent_fingerprint']
        ):
            raise _deny()
        statement = json.loads(bytes.fromhex(raw))
        if (
            canonical(statement) != bytes.fromhex(raw)
            or statement.get('scope') != request['scope']
            or statement.get('source_catalog_fingerprint') != request['catalog_fingerprint']
            or statement.get('execution_authorized') is not False
            or statement.get('mutation_authorized') is not False
        ):
            raise _deny()
    if phase == 'read-package':
        _roles(value['roles'], request['scope'])
    if phase == 'read-installed-package' and (value['state'] == 'setup_recorded') != (value['registered_count'] == 4):
        raise _deny()
    return value


def qualify_full_attachment_result(request, result, ports):
    from scripts.devcontainer.combined_native_setup_host_mounts import qualify_public_role_plan
    from scripts.devcontainer.combined_native_setup_launch import expected_full_attachment_layout

    result = qualify_native_setup_result(request, result)
    plan = qualify_public_role_plan(request['scope'], ports.read_role_mounts())
    expected = expected_full_attachment_layout(request, plan['coordinator'])
    if (
        canonical(result['attachment']) != canonical(expected)
        or validate_native_setup_request(request)[-1] not in plan['coordinator']
        or len(expected['controller_public_mounts']) != len(set(expected['controller_public_mounts']))
        or not all(m.endswith(',readonly') for m in expected['controller_public_mounts'])
        or ports.read_policy_generation() != request['policy_generation']
    ):
        raise _deny()
    return result


def bind_current_full_base(request, read_base, *, clock):
    """Pin the first independently read scope; moving expiry may only cover it."""
    from scripts.devcontainer.native_full_base_context import freeze_full_base, qualify_full_base
    from scripts.devcontainer.portable_native_setup_display import _utc

    first = None

    def current():
        nonlocal first
        if request['phase'] != 'read-full-attachment':
            raise _deny()
        try:
            raw = read_base()
            now = clock()
            expected = raw['base']['deployment'] if first is None else first['base']['deployment']
            value = qualify_full_base(raw, scope=request['scope'], deployment=expected, now=now)
            if first is None:
                first = value
            elif freeze_full_base(value, until=_utc(first['base']['expires_at']), now=now) != first:
                raise _deny()
            return json.loads(canonical(first))
        except Exception:
            raise _deny() from None

    return current


def _no_context():
    return None


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedNativeSetupHostPorts:
    """Only the already authenticated native owner controller constructs these ports."""

    read_scope: Callable
    read_owner_authorities: Callable
    read_native_pin: Callable
    read_policy_generation: Callable
    read_catalog_fingerprint: Callable
    read_catalog_approval: Callable
    read_intent_approval: Callable
    read_package_fingerprint: Callable
    read_renewal_approval: Callable
    read_role_mounts: Callable
    read_current_context: Callable = _no_context
    # Only an independently admitted, current exact combined deployment reader.
    # Existing setup callers cannot implicitly select full mode.
    read_deployment: Callable = _no_context
    read_full_base_context: Callable = _no_context


def require_full_deployment(request, ports):
    from scripts.devcontainer.combined_result_deployment import decode_combined_plan

    if request['phase'] not in FULL_SELECTION_PHASES:
        raise _deny()
    try:
        raw = ports.read_deployment()
        plan = decode_combined_plan(raw)
        scope = request['scope']
        artifact = plan.artifact
        if plan.fingerprint != request['deployment_fingerprint'] or (
            artifact.project,
            artifact.connection_id,
            artifact.source,
        ) != (scope['project'], scope['connection_id'], scope['source']):
            raise _deny()
        if (
            request['phase'] == 'read-full-attachment'
            and ports.read_policy_generation() != request['policy_generation']
        ):
            raise _deny()
        return raw.hex()
    except Exception:
        raise _deny() from None


def require_current_context(request, ports):
    """One fresh, exact, independently guarded snapshot per native boundary.

    Direct host callers qualify separate read ports. The stock outer owner
    protocol can return this same checked snapshot in one round trip,
    avoiding multiplicative repeat checks across the two nested pipes.
    No snapshot persists across checks, and a malformed snapshot is refused.
    """
    catalog_only = request['phase'] in CATALOG_PHASES
    expected = dict(
        scope=request['scope'],
        catalog_fingerprint=request['catalog_fingerprint'],
        catalog_approval=request['catalog_fingerprint'],
        intent_approval=None if catalog_only else request['intent_fingerprint'],
        package_fingerprint=None if catalog_only else request['package_fingerprint'],
    )
    if ports.read_current_context is _no_context:
        observed = dict(
            scope=ports.read_scope(),
            catalog_fingerprint=ports.read_catalog_fingerprint(),
            catalog_approval=ports.read_catalog_approval(),
            intent_approval=None if catalog_only else ports.read_intent_approval(),
            package_fingerprint=None if catalog_only else ports.read_package_fingerprint(),
        )
    else:
        observed = ports.read_current_context()
    if type(observed) is not dict or canonical(observed) != canonical(expected):
        raise _deny()
    return expected


class _Frames:
    def __init__(self, process, deadline):
        self.process = process
        self.deadline = deadline
        self.buffer = bytearray()

    def send(self, value):
        raw = canonical(value) + b'\n'
        if len(raw) > MAX_FRAME or time.monotonic() >= self.deadline:
            raise _deny()
        self.process.stdin.write(raw)
        self.process.stdin.flush()

    def receive(self):
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while b'\n' not in self.buffer:
                remaining = self.deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise _deny()
                chunk = os.read(self.process.stdout.fileno(), 8192)
                if not chunk:
                    raise _deny()
                self.buffer.extend(chunk)
                if len(self.buffer) > MAX_FRAME:
                    raise _deny()
        line, rest = self.buffer.split(b'\n', 1)
        self.buffer = bytearray(rest)
        value = json.loads(line)
        if canonical(value) != line:
            raise _deny()
        return value


def _stop_exact_child(process, nonce, image):
    from scripts.devcontainer.native_role_cleanup import require_setup_child_absent

    # Attached Docker CLI exit is not evidence of daemon cessation. Always
    # inspect exact name/image/nonce; a scoped residual is cleaned but refused.
    if process.poll() is None:
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    running = process.poll() is None
    try:
        require_setup_child_absent(nonce=nonce, image=image)
    finally:
        if running:
            process.wait(timeout=15)
            require_setup_child_absent(nonce=nonce, image=image)


def _require_host_context(scope, checkout):
    project = scope['project']
    if (
        os.name != 'posix'
        or os.geteuid() != 1000
        or os.getenv('KAORI_PORTABLE_PROJECT') != project
        or os.getenv('KAORI_PORTABLE_SOURCE') != checkout
    ):
        raise _deny()
    state = _state(project)
    _locks(state)
    installed = _read_private(state / 'installed-source', 128).decode('ascii').strip()
    cluster = _read_private(state / 'cluster-id', 128).decode('ascii').strip()
    if (
        not _hex(installed, 40)
        or cluster != scope['cluster']
        or _read_private(state / 'native-local-recovery-verified', 128) != f'{installed} {cluster}\n'.encode('ascii')
        or _git('rev-parse', 'HEAD') != scope['source']
        or _git('status', '--porcelain', '--untracked-files=all')
    ):
        raise _deny()
    subprocess.run(
        ['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', installed, scope['source']],
        check=True,
        capture_output=True,
        timeout=15,
    )
    cid = _docker(
        'ps',
        '--no-trunc',
        '-q',
        '--filter',
        'label=com.docker.compose.project=' + project,
        '--filter',
        'label=com.docker.compose.service=workspace',
    )
    if not _hex(cid) or _docker('inspect', '--type', 'container', '--format', '{{.Image}}', cid) != scope['image']:
        raise _deny()
    if (
        _docker(
            'network', 'inspect', '--format', '{{index .Labels "com.docker.compose.project"}}', project + '_default'
        )
        != project
    ):
        raise _deny()
    _locks(state)
    return state


def launch_native_setup_phase(request, *, checkout, ports):
    """Run one fixed isolated native job under the caller's authenticated owner/lifecycle.

    The full actual native custody readback is performed once by the host
    per phase; subsequent readbacks recheck its exact public files, fresh
    independently scoped native pin/source metadata is still obtained via
    the protected host callbacks. No credentials are sent down the pipe.
    """
    process = None
    ceased = False
    nonce = secrets.token_hex(16)
    try:
        validate_native_setup_request(request)
        if type(ports) is not ProtectedNativeSetupHostPorts or not all(
            callable(getattr(ports, item.name)) for item in fields(ports)
        ):
            raise _deny()
        scope = request['scope']
        state = _require_host_context(scope, checkout)

        full_selection = request['phase'] in FULL_SELECTION_PHASES
        attachment = request['phase'] == 'read-full-attachment'
        if attachment:
            from datetime import UTC, datetime

            read_full_base = bind_current_full_base(
                request, ports.read_full_base_context, clock=lambda: datetime.now(UTC)
            )
            read_full_base()

        def current():
            _locks(state)
            context = require_current_context(request, ports)
            if full_selection:
                require_full_deployment(request, ports)
            return context

        current()
        binding = (
            scope['project'],
            scope['cluster'],
            scope['source'],
            scope['image'],
            checkout,
            PARENT / scope['project'],
        )
        source_phase = request['phase'] in SOURCE_PHASES
        baseline = None if source_phase else read_technical_custody_preflight(*binding)
        if not source_phase and baseline.completed is None:
            raise _deny()

        def response(op, argument):
            context = current()
            if source_phase and (
                (
                    op not in {'scope', 'owner', 'catalog_fingerprint', 'catalog_approval', 'pin', 'current_context'}
                    and not (request['phase'] in RENEWAL_PHASES and op == 'renewal_approval')
                )
                or (op == 'pin' and not argument.startswith('provider:'))
            ):
                raise _deny()
            if (
                request['phase'] == 'publish-source-identity'
                and op == 'pin'
                and argument != 'provider:' + request['source_purpose']
            ):
                raise _deny()
            if op == 'current_context':
                return context  # Already freshly validated; no operation or mutable read follows.
            if op == 'scope':
                value = scope
            elif op == 'custody':
                value = public_custody_readback(recheck_qualified_technical_custody(*binding, baseline))
            elif op == 'origin':
                value = argument == baseline.completed.origin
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
                value = ports.read_native_pin(argument)
                if value is not None and (
                    type(value) is not dict
                    or set(value) != {'public_key', 'authority_ref'}
                    or not all(_hex(value[k]) for k in value)
                ):
                    raise _deny()
            elif op == 'roles':
                value = _roles(ports.read_role_mounts(), scope)
            elif op == 'full_base_context':
                if request['phase'] != 'read-full-attachment':
                    raise _deny()
                value = read_full_base()
                if type(value) is not dict or len(canonical(value)) > 16384:
                    raise _deny()
            elif op == 'deployment':
                if not full_selection:
                    raise _deny()
                value = require_full_deployment(request, ports)
            elif op in context:
                value = context[op]
            else:
                value = getattr(ports, 'read_' + op.replace('policy', 'policy_generation'))()
                if value is not None and not _hex(value):
                    raise _deny()
            current()
            return value

        command = native_setup_phase_command(request, checkout=checkout, nonce=nonce)
        process = subprocess.Popen(
            ['docker', *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        frames = _Frames(process, time.monotonic() + 300)
        frames.send(request)
        while True:
            row = frames.receive()
            if type(row) is dict and set(row) == {'result'}:
                result = qualify_native_setup_result(request, row['result'])
                if attachment:
                    qualify_full_attachment_result(request, result, ports)
                    read_full_base()
                current()
                process.stdin.close()
                if process.wait(timeout=15) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                _stop_exact_child(process, nonce, scope['image'])
                ceased = True
                current()
                _require_host_context(scope, checkout)
                if attachment:
                    qualify_full_attachment_result(request, result, ports)
                    read_full_base()
                    current()
                return result
            op, argument = qualify_host_read_request(row)
            frames.send({'value': response(op, argument)})
    except Exception:
        raise _deny() from None
    finally:
        if process is not None:
            try:
                if not ceased:
                    _stop_exact_child(process, nonce, request['scope']['image'])
            finally:
                if process.stdin is not None and not process.stdin.closed:
                    process.stdin.close()
                process.stdout.close()
