"""One exact protected native setup owner service operation inside the operator."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from hashlib import sha256

from scripts.devcontainer import combined_native_setup_host_job as host
from scripts.devcontainer.combined_native_setup_host_mounts import install_approved_native_setup_stock
from scripts.devcontainer.combined_native_setup_launch import CATALOG_PHASES, MAX_FRAME, SOURCE_PHASES, canonical
from scripts.devcontainer.combined_native_setup_owner_transport import (
    _qualify_request,
    qualify_owner_operation_result,
    qualify_owner_read,
)
from scripts.devcontainer.portable_docker import PARENT, PROJECT
from scripts.devcontainer.portable_technical_witness_install import (
    read_technical_custody_preflight,
    recheck_qualified_technical_custody,
    technical_readback_command,
)

_TECHNICAL_ROLES = {
    'appointment': 'technical-appointment',
    'dns-policy': 'technical-dns-policy',
    'witness:dns_resolution': 'technical-dns',
    'witness:network_path_policy': 'technical-network',
    'witness:privileged_identity': 'technical-privilege',
    'witness:independent_clock_reference': 'technical-clock',
}


def _deny():
    return ValueError('Protected native setup portable operator refused; preserve attempt')


def _locks(project):
    state = host._state(project)
    for fd, path in ((8, PARENT / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
        if path.resolve(strict=True) != path:
            raise _deny()
        handle = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(handle)
            actual = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 1000
                or info.st_gid != 1000
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or (info.st_dev, info.st_ino) != (actual.st_dev, actual.st_ino)
            ):
                raise _deny()
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if handle != fd:
                os.dup2(handle, fd)
        finally:
            if handle != fd:
                os.close(handle)
    host._locks(state)


class StockTechnicalMetadata:
    """Each native custody metadata read uses only its existing role workload.

    The stock operator owns the lifecycle locks, and the private credential
    never enters the outer owner controller or the networkless phase child.
    """

    def __init__(self, scope, checkout):
        self.scope, self.checkout = scope, checkout
        self.binding = (
            scope['project'],
            scope['cluster'],
            scope['source'],
            scope['image'],
            checkout,
            PARENT / scope['project'],
        )
        self.sessions = {}
        self.baseline = None

    def current(self):
        if self.baseline is None:
            self.baseline = read_technical_custody_preflight(*self.binding)
        value = recheck_qualified_technical_custody(*self.binding, self.baseline)
        if value != self.baseline or value.completed is None:
            raise _deny()
        return value.completed

    def prior_roots(self):
        return tuple(sorted(bytes.fromhex(k) for k in self.current().prior.roots))

    def read(self, role):
        completed = self.current()
        purpose = _TECHNICAL_ROLES.get(role)
        if purpose is None:
            raise _deny()
        expected = next((r[1:] for r in completed.pins if r[0] == purpose), None)
        if expected is None:
            raise _deny()
        if purpose not in self.sessions:
            nonce = secrets.token_hex(16)
            args = technical_readback_command(
                project=self.scope['project'],
                cluster=self.scope['cluster'],
                source=completed.origin,
                image=self.scope['image'],
                checkout=self.checkout,
                purpose=purpose,
                session=True,
            )
            args[1:1] = ['--name', 'kaori-native-source-setup-' + nonce, '--label', host.LABEL + '=' + nonce]
            process = subprocess.Popen(
                ['docker', *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
            self.sessions[purpose] = (process, nonce, host._Frames(process, time.monotonic() + 1200))
        process, _, frames = self.sessions[purpose]
        if process.poll() is not None:
            raise _deny()
        frames.send({'op': 'read'})
        row = frames.receive()
        if type(row) is not dict or set(row) != {'value'} or type(row['value']) is not dict:
            raise _deny()
        value = row['value']
        if value != dict(
            public_key=expected[0], authority_ref=expected[1], custody_fingerprint=sha256(completed.proof).hexdigest()
        ):
            raise _deny()
        if self.current() != completed:
            raise _deny()
        return {k: value[k] for k in ('public_key', 'authority_ref')}

    def close(self):
        error = None
        for process, nonce, frames in self.sessions.values():
            try:
                if not process.stdin.closed:
                    process.stdin.close()
                if process.wait(timeout=15) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                host._stop_exact_child(process, nonce, self.scope['image'])
            except Exception as exc:
                error = exc
                try:
                    host._stop_exact_child(process, nonce, self.scope['image'])
                except Exception as cleanup:
                    error = cleanup
            finally:
                process.stdout.close()
        if error is not None:
            raise _deny() from None


def run_owner_request(
    request, *, project, checkout, read_owner, clock, publish_review=False, stock_metadata=False, full_preparation=False
):
    if type(full_preparation) is not bool:
        raise _deny()
    if full_preparation:
        from scripts.devcontainer.native_full_preparation_transport import qualify_full_request

        qualify_full_request(request)
        if publish_review or not stock_metadata:
            raise _deny()
    else:
        _qualify_request(request)
    if type(publish_review) is not bool or (publish_review and request['phase'] != 'prepare-package'):
        raise _deny()
    if request['scope']['project'] != project or not checkout or os.geteuid() != 1000:
        raise _deny()
    _locks(project)
    metadata = (
        StockTechnicalMetadata(request['scope'], checkout)
        if stock_metadata and request['phase'] not in SOURCE_PHASES
        else None
    )

    def read(op, arg=None):
        if full_preparation:
            from scripts.devcontainer.native_full_preparation_transport import qualify_full_read

            qualify_full_read({'op': op, 'argument': arg})
        else:
            qualify_owner_read({'op': op, 'argument': arg})
        return read_owner(op, arg)

    def owner():
        value = read('owner')
        if (
            type(value) is not list
            or len(value) != 2
            or not host._hex(value[0])
            or type(value[1]) is not list
            or not all(host._hex(x) for x in value[1])
        ):
            raise _deny()
        root = bytes.fromhex(value[0])
        excluded = tuple(bytes.fromhex(x) for x in value[1])
        if metadata is not None:
            excluded = tuple(sorted(set(excluded) | set(metadata.prior_roots())))
            if root in excluded:
                raise _deny()
        return root, excluded

    ports = host.ProtectedNativeSetupHostPorts(
        read_scope=lambda: read('scope'),
        read_owner_authorities=owner,
        read_native_pin=lambda role: (
            metadata.read(role) if metadata is not None and role in _TECHNICAL_ROLES else read('pin', role)
        ),
        read_policy_generation=lambda: read('policy'),
        read_catalog_fingerprint=lambda: read('catalog_fingerprint'),
        read_catalog_approval=lambda: read('catalog_approval'),
        read_intent_approval=lambda: read('intent_approval'),
        read_package_fingerprint=lambda: read('package_fingerprint'),
        read_renewal_approval=lambda: read('renewal_approval'),
        read_role_mounts=lambda: {},  # Actual stock installation replaces this port with independently probed local mounts.
        read_current_context=lambda: read('current_context'),
        read_deployment=lambda: bytes.fromhex(read('full_deployment')),
        read_full_base_context=lambda: read('full_base_context'),
    )
    try:
        if full_preparation:
            from dataclasses import replace

            from scripts.devcontainer.combined_native_setup_host_mounts import (
                prepare_approved_full_attachment_stock,
                prepare_approved_full_selection_stock,
                read_existing_full_role_mounts_stock,
            )

            roles = read_existing_full_role_mounts_stock(request, checkout=checkout, ports=ports, clock=clock)
            qualified = replace(ports, read_role_mounts=roles)
            selection = {k: v for k, v in request.items() if k != 'policy_generation'}
            selection['phase'] = 'prepare-full-selection'
            selected = prepare_approved_full_selection_stock(selection, checkout=checkout, ports=qualified, clock=clock)
            attached = prepare_approved_full_attachment_stock(request, checkout=checkout, ports=qualified, clock=clock)
            if selected['selection_fingerprint'] != attached['selection_fingerprint']:
                raise _deny()
            return attached
        if request['phase'] in CATALOG_PHASES:
            result = host.launch_native_setup_phase(request, checkout=checkout, ports=ports)
        else:
            result = install_approved_native_setup_stock(request, checkout=checkout, ports=ports, clock=clock)
            from scripts.devcontainer.combined_native_review_mailbox import publish_current_setup_status

            publish_current_setup_status(request, result, checkout=checkout, ports=ports, clock=clock)
        result = qualify_owner_operation_result(request, result)
        if publish_review:
            from scripts.devcontainer.combined_native_review_mailbox import publish_current_review

            result = dict(
                result,
                offer_fingerprint=publish_current_review(
                    request,
                    result,
                    checkout=checkout,
                    ports=ports,
                    clock=clock,
                    read_deployment=lambda: read_owner('deployment', None),
                ),
            )
        return result
    finally:
        if metadata is not None:
            metadata.close()


def run_metadata_workload_request(
    request, purpose, *, project, checkout, read_owner, clock, read_only=False, workload_kind='metadata'
):
    from scripts.devcontainer.combined_native_setup_owner_transport import (
        metadata_workload_expected,
        qualify_metadata_workload_result,
    )
    from scripts.devcontainer.portable_native_provider_metadata import prepare_metadata_workload

    _qualify_request(request)
    if (
        request['scope']['project'] != project
        or not checkout
        or os.geteuid() != 1000
        or type(read_only) is not bool
        or workload_kind not in ('metadata', 'signer')
    ):
        raise _deny()
    _locks(project)

    def current():
        scope = read_owner('scope', None)
        fingerprint = read_owner('catalog_fingerprint', None)
        approval = read_owner('catalog_approval', None)
        owner = read_owner('owner', None)
        if (
            scope != request['scope']
            or fingerprint != request['catalog_fingerprint']
            or approval != fingerprint
            or type(owner) is not list
            or len(owner) != 2
            or not host._hex(owner[0])
            or type(owner[1]) is not list
            or not all(host._hex(x) for x in owner[1])
            or owner[0] in owner[1]
        ):
            raise _deny()
        return metadata_workload_expected(request, purpose, bytes.fromhex(owner[0]), now=clock())

    expected = current()
    result = prepare_metadata_workload(
        expected,
        checkout=checkout,
        read_approved=current,
        allow_create=not read_only and request['predecessor_fingerprint'] is None,
        **({'workload_kind': 'signer'} if workload_kind == 'signer' else {}),
    )
    if current() != expected:
        raise _deny()
    return qualify_metadata_workload_result(result)


def run_source_generation_request(request, *, project, checkout, read_owner, clock):
    from scripts.devcontainer.combined_native_setup_host_mounts import prepare_source_generation_directories_stock
    from scripts.devcontainer.combined_native_setup_owner_transport import (
        qualify_source_generation_result,
        source_generation_expected,
    )

    _qualify_request(request)
    if request['scope']['project'] != project or not checkout or os.geteuid() != 1000:
        raise _deny()
    _locks(project)

    def current_owner():
        scope = read_owner('scope', None)
        fingerprint = read_owner('catalog_fingerprint', None)
        approval = read_owner('catalog_approval', None)
        value = read_owner('owner', None)
        if (
            scope != request['scope']
            or fingerprint != request['catalog_fingerprint']
            or approval != fingerprint
            or type(value) is not list
            or len(value) != 2
            or not host._hex(value[0])
            or type(value[1]) is not list
            or not all(host._hex(x) for x in value[1])
            or value[0] in value[1]
        ):
            raise _deny()
        source_generation_expected(request, bytes.fromhex(value[0]), now=clock())
        return bytes.fromhex(value[0]), tuple(bytes.fromhex(x) for x in value[1])

    root = current_owner()

    def current(value):
        if current_owner() != root:
            raise _deny()
        return value

    ports = host.ProtectedNativeSetupHostPorts(
        read_scope=lambda: current(request['scope']),
        read_owner_authorities=current_owner,
        read_native_pin=lambda _: (_ for _ in ()).throw(_deny()),
        read_policy_generation=lambda: None,
        read_catalog_fingerprint=lambda: current(request['catalog_fingerprint']),
        read_catalog_approval=lambda: current(request['catalog_fingerprint']),
        read_intent_approval=lambda: None,
        read_package_fingerprint=lambda: None,
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: (_ for _ in ()).throw(_deny()),
    )
    result = prepare_source_generation_directories_stock(request, checkout=checkout, ports=ports, clock=clock)
    current(None)
    return qualify_source_generation_result(request, result)


def main(project):
    if PROJECT.fullmatch(project) is None or os.environ.get('KAORI_PORTABLE_PROJECT') != project:
        raise _deny()

    def receive():
        raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
        if not raw.endswith(b'\n') or len(raw) > MAX_FRAME:
            raise _deny()
        value = json.loads(raw)
        if canonical(value) + b'\n' != raw:
            raise _deny()
        return value

    def send(value):
        raw = canonical(value) + b'\n'
        if len(raw) > MAX_FRAME:
            raise _deny()
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()

    def read_owner(op, arg):
        send({'op': op, 'argument': arg})
        row = receive()
        if type(row) is not dict or set(row) != {'value'}:
            raise _deny()
        return row['value']

    request = receive()
    if type(request) is dict and set(request) == {'full_artifact_review_offer'}:
        from scripts.devcontainer.native_full_artifact_admission import parse_offer
        from scripts.devcontainer.native_full_artifact_offer_transport import run_stock_offer

        data = parse_offer(bytes.fromhex(request['full_artifact_review_offer']), now=datetime.now(UTC))
        if data['scope']['project'] != project or os.geteuid() != 1000:
            raise _deny()
        _locks(project)
        result = run_stock_offer(
            request['full_artifact_review_offer'],
            checkout=os.environ.get('KAORI_PORTABLE_SOURCE'),
            read_owner=read_owner,
            clock=lambda: datetime.now(UTC),
        )
        send({'result': result})
        return
    if type(request) is dict and set(request) == {'full_native_preparation'}:
        result = run_owner_request(
            request['full_native_preparation'],
            project=project,
            checkout=os.environ.get('KAORI_PORTABLE_SOURCE'),
            read_owner=read_owner,
            clock=lambda: datetime.now(UTC),
            stock_metadata=True,
            full_preparation=True,
        )
        send({'result': result})
        return
    if type(request) is dict and set(request) == {'workspace_rebind'}:
        from scripts.devcontainer.managed_workspace_rebind import qualify_packet, run_stock_rebind

        def clock():
            return datetime.now(UTC)

        packet = request['workspace_rebind']
        qualify_packet(packet, now=clock())
        if packet['project'] != project or os.geteuid() != 1000:
            raise _deny()
        _locks(project)
        result = run_stock_rebind(
            packet, checkout=os.environ.get('KAORI_PORTABLE_SOURCE'), read_owner=read_owner, clock=clock
        )
        send({'result': result})
        return
    if type(request) is dict and set(request) == {'five_key_install'}:
        from scripts.devcontainer.native_five_key_stock_dispatch import run_stock_five_key_install
        from scripts.devcontainer.native_five_key_stock_lifecycle import qualify_begin

        def clock():
            return datetime.now(UTC)

        begin, _ = qualify_begin(request['five_key_install'], now=clock())
        if begin['scope']['project'] != project or os.geteuid() != 1000:
            raise _deny()
        _locks(project)

        def exchange(op, argument, nested):
            send({'op': op, 'argument': argument})
            for _ in range(512):
                reply = receive()
                if type(reply) is not dict:
                    raise _deny()
                if set(reply) == {'value'}:
                    return reply['value']
                if set(reply) != {'stock-read'}:
                    raise _deny()
                send({'stock-value': nested(reply['stock-read'])})
            raise _deny()

        result = run_stock_five_key_install(
            begin, checkout=os.environ.get('KAORI_PORTABLE_SOURCE'), exchange=exchange, clock=clock
        )
        send({'result': result})
        return
    if type(request) is dict and set(request) == {'dns_policy_approved_delivery'}:
        from scripts.devcontainer.native_dns_policy_stock_review import qualify_request
        from scripts.devcontainer.native_dns_stock_role import run_stock_approved_delivery

        def clock():
            return datetime.now(UTC)

        review = qualify_request(request['dns_policy_approved_delivery'], now=clock())
        if review['scope']['project'] != project or os.geteuid() != 1000:
            raise _deny()
        _locks(project)
        result = run_stock_approved_delivery(
            review, checkout=os.environ.get('KAORI_PORTABLE_SOURCE'), read_owner=read_owner, clock=clock
        )
        send({'result': result})
        return
    if type(request) is dict and set(request) == {'dns_policy_review'}:
        from scripts.devcontainer.native_dns_policy_stock_review import qualify_request, run_stock_offer

        def clock():
            return datetime.now(UTC)

        review = qualify_request(request['dns_policy_review'], now=clock())
        if review['scope']['project'] != project or os.geteuid() != 1000:
            raise _deny()
        _locks(project)
        result = run_stock_offer(
            review, checkout=os.environ.get('KAORI_PORTABLE_SOURCE'), read_owner=read_owner, clock=clock
        )
        send({'result': result})
        return
    if type(request) is dict and set(request) == {'five_key_review'}:
        from scripts.devcontainer.native_five_key_mailbox_transport import qualify_request, run_mailbox_request

        def clock():
            return datetime.now(UTC)

        review = qualify_request(request['five_key_review'], now=clock())
        if review['scope']['project'] != project or os.geteuid() != 1000:
            raise _deny()
        _locks(project)
        result = run_mailbox_request(
            review, checkout=os.environ.get('KAORI_PORTABLE_SOURCE'), read_owner=read_owner, clock=clock
        )
        send({'result': result})
        return
    if type(request) is dict and set(request) == {'request', 'prepare_generation'}:
        if request['prepare_generation'] is not True:
            raise _deny()
        result = run_source_generation_request(
            request['request'],
            project=project,
            checkout=os.environ.get('KAORI_PORTABLE_SOURCE'),
            read_owner=read_owner,
            clock=lambda: datetime.now(UTC),
        )
        send({'result': result})
        return
    if type(request) is dict and set(request) in (
        {'request', 'metadata_purpose'},
        {'request', 'metadata_purpose', 'metadata_read_only'},
        {'request', 'metadata_purpose', 'metadata_read_only', 'workload_kind'},
    ):
        result = run_metadata_workload_request(
            request['request'],
            request['metadata_purpose'],
            project=project,
            read_only=request.get('metadata_read_only', False),
            workload_kind=request.get('workload_kind', 'metadata'),
            checkout=os.environ.get('KAORI_PORTABLE_SOURCE'),
            read_owner=read_owner,
            clock=lambda: datetime.now(UTC),
        )
        send({'result': result})
        return
    publish_review = False
    if type(request) is dict and set(request) == {'request', 'publish_review'}:
        if request['publish_review'] is not True:
            raise _deny()
        publish_review = True
        request = request['request']
    result = run_owner_request(
        request,
        project=project,
        checkout=os.environ.get('KAORI_PORTABLE_SOURCE'),
        read_owner=read_owner,
        clock=lambda: datetime.now(UTC),
        publish_review=publish_review,
        stock_metadata=True,
    )
    send({'result': result})


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2 or sys.stdin.isatty() or sys.stdout.isatty():
            raise _deny()
        main(sys.argv[1])
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: protected native setup refused; preserve attempt') from None
