"""Installed owner-side stock dispatch. Root and recovery input never use signer frames."""

from __future__ import annotations

import json
import os
import re
import runpy
import secrets
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import combined_native_setup_host_job as stock_host
from scripts.devcontainer import fresh_installer_input_bridge as input_bridge
from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_five_key_dispatch as dispatch
from scripts.devcontainer import managed_native_owner_host_review as review
from scripts.devcontainer import native_five_key_dispatch_protocol as protocol
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_five_key_private_wire as wire
from scripts.devcontainer.fresh_custodian_identity import CustodianGate
from scripts.devcontainer.fresh_installer_https import ProtectedInstallerUI
from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI
from scripts.devcontainer.managed_issuer_host_service import ROOT, HostService
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_existing_development_custody import ExistingDevelopmentCustodyGate
from scripts.devcontainer.native_five_key_credential_sequence import qualify_request
from scripts.devcontainer.native_five_key_daemon_exec_transport import (
    DirectDaemonExecInput,
    DirectDaemonPeer,
    transport_mode,
)
from scripts.devcontainer.portable_native_setup_display import _utc

LABEL = 'org.kaori.native-five-key-stock-owner'


def _deny():
    return ValueError('Protected installed five-key dispatch unavailable; preserve exact attempt')


def qualify_stock_presentation(row, prepared, permit, pin, *, now, operation_expires_at=None):
    try:
        p = prepared.intent.authority_plan
        ref = sha256(prepared.offer_wire).hexdigest()
        public = offer.parse_key_offer(prepared.offer_wire, now=now)
        s = asdict(p.scope)
        if (
            type(row) is not dict
            or set(row)
            != {
                'project',
                'scope',
                'offer_fingerprint',
                'lifecycle_ref',
                'owner_pin',
                'permit_ref',
                'expires_at',
                *offer.FLAGS,
            }
            or row['project'] != p.scope.project
            or row['scope'] != s
            or row['offer_fingerprint'] != ref
            or type(pin) is not bytes
            or pin != p.deployment_owner
            or row['owner_pin'] != pin.hex()
            or row['permit_ref'] != permit.evidence_ref
            or not offer._hex(row['lifecycle_ref'])
            or (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
            != (p.scope.project, p.scope.cluster, p.scope.source, p.scope.image, p.scope.connection_id)
            or row['expires_at'] != (operation_expires_at.isoformat() if operation_expires_at is not None else public['expires_at'])
            or not now < _utc(row['expires_at']) <= permit.expires_at
            or any(row[f] is not False for f in offer.FLAGS)
        ):
            raise _deny()
        return json.loads(canonical(row))
    except Exception:
        raise _deny() from None


class FiveKeyProtectedInputs:
    """Existing protected HTTPS wizard and custodian gate, one private native peer.

    The issuer signer sees only request hashes and ready acknowledgements.
    The socket server transfers private values directly to the qualified native
    child, never via public stock/operator/signature frames.
    """

    def __init__(self, public, secure, gate, *, refresh_trust):
        if (
            type(public) is not InstallerUI
            or type(secure) is not ProtectedInstallerUI
            or type(gate) not in (CustodianGate, ExistingDevelopmentCustodyGate)
            or secure.public_origin != public.origin
            or not callable(refresh_trust)
        ):
            raise _deny()
        self.public, self.secure, self.gate = public, secure, gate
        self._refresh_trust = refresh_trust
        self._pool = None
        self._future = None
        self._server = None
        self.folder = None
        self._folder_identity = None
        self._sequence = 1

    def start(self, context, *, live):
        if self._pool is not None or os.geteuid() != 1000:
            raise _deny()
        self.context = json.loads(canonical(context))
        self._live = live
        session = context['lifecycle_ref'][:32]
        if type(self.gate) is ExistingDevelopmentCustodyGate:
            self.gate.bind_live(live)
            self.gate.require_context(context)
            self.public.begin_existing_development(self.gate)
        else:
            roster = self.gate._roster
            if (roster.project, roster.source, roster.session_nonce) != (
                context['project'],
                context['scope']['source'],
                session,
            ):
                raise _deny()
        live()
        try:
            self.secure.require_browser_trust(session)
        except ValueError:
            self._refresh_trust()
            self.secure.require_browser_trust(session)
        if type(self.gate) is ExistingDevelopmentCustodyGate:
            self.secure.bind_existing_development_gate(self.gate)
        self.nonce = secrets.token_hex(16)
        if transport_mode(os.getenv('WSL_DISTRO_NAME', '')) == 'daemon-exec':
            # The WSL host never exposes a private Unix socket to the daemon.
            self._pool = ThreadPoolExecutor(max_workers=1)
            return self.nonce
        parent = Path('/run/user/1000')
        parent_identity = native._directory(parent)
        if (
            parent_identity != native._directory(parent)
            or subprocess.check_output(['stat', '-f', '-c', '%T', str(parent)], text=True, timeout=5).strip() != 'tmpfs'
        ):
            raise _deny()
        folder = parent / ('kaori-five-key-input-' + self.nonce)
        folder.mkdir(mode=0o700)
        self._folder_identity = native._directory(folder)
        self.folder = folder
        if native._directory(parent) != parent_identity:
            raise _deny()
        self._server = native.NativeInputServer(self.folder)
        self._pool = ThreadPoolExecutor(max_workers=1)
        return self.nonce

    def finish_previous(self):
        if self._future is not None:
            self._future.result(timeout=300)
            self._future = None

    def serve(self, request, *, host, peer, clock):
        from scripts.devcontainer.native_five_key_private_job import credential_ready

        self.finish_previous()
        if self._pool is None:
            raise _deny()
        qualify_request(
            request,
            scope=self.context['scope'],
            offer_fingerprint=self.context['offer_fingerprint'],
            lifecycle_ref=self.context['lifecycle_ref'],
            sequence=self._sequence,
        )
        mode = transport_mode(os.getenv('WSL_DISTRO_NAME', ''))
        if (
            type(peer) is not dict
            or set(peer) != {'container', 'image', 'pid', 'lifecycle_ref', 'nonce', 'socket_identity', 'transport'}
            or peer['transport'] != mode
            or not offer._hex(peer['container'])
            or peer['image'] != self.context['scope']['image']
            or type(peer['pid']) is not int
            or peer['pid'] <= 0
            or peer['lifecycle_ref'] != self.context['lifecycle_ref']
            or not offer._hex(peer['nonce'])
            or (mode == 'unix-peer' and (self._server is None or
                peer['socket_identity'] != list(native._socket_identity(self._server.path))))
            or (mode == 'daemon-exec' and (self._server is not None or peer['socket_identity'] is not None))
        ):
            raise _deny()

        def current():
            self._live()
            row = json.loads(host.invoke(['inspect', '--type', 'container', peer['container']]))
            if type(row) is not list or len(row) != 1:
                raise _deny()
            actual = row[0]
            if (
                actual['Id'] != peer['container']
                or actual['Image'] != peer['image']
                or actual['State']['Pid'] != peer['pid']
                or actual['State']['Running'] is not True
                or actual['Config']['User'] != '1000:1000'
                or actual['Name'] != '/kaori-native-five-key-' + peer['nonce'][:32]
                or actual['Config']['Entrypoint'] != ['python']
                or actual['Config']['Cmd'] != ['-B', '-m', 'scripts.devcontainer.native_five_key_private_job']
                or [v for v in actual['Config']['Env'] if v.split('=', 1)[0] == 'KAORI_NATIVE_FIVE_KEY_INPUT_TRANSPORT']
                    != ['KAORI_NATIVE_FIVE_KEY_INPUT_TRANSPORT=' + mode]
                or actual['HostConfig']['ReadonlyRootfs'] is not True
                or actual['HostConfig']['Privileged'] is not False
                or actual['HostConfig']['CapDrop'] != ['ALL']
                or actual['HostConfig']['CapAdd'] not in (None, [])
                or actual['HostConfig']['SecurityOpt'] != ['no-new-privileges:true']
                or actual['HostConfig']['PidMode'] not in ('', 'private')
                or set(actual['NetworkSettings']['Networks']) != {self.context['project'] + '_default'}
                or any('docker.sock' in m['Destination'] or 'root.key' in m['Destination'] for m in actual['Mounts'])
                or actual['Config']['Labels'].get('org.kaori.native-five-key-private') != peer['nonce']
                or (mode == 'unix-peer' and
                    peer['socket_identity'] != list(native._socket_identity(self._server.path)))
                or (mode == 'daemon-exec' and any(
                    m['Destination'] == '/run/kaori/five-key-input' for m in actual['Mounts']))
                or not clock() < _utc(self.context['expires_at'])
            ):
                raise _deny()

        direct_peer = DirectDaemonPeer(
            peer['container'], peer['image'], peer['nonce'], peer['lifecycle_ref']
        ) if mode == 'daemon-exec' else None

        def qualify(native_peer, offered):
            current()
            if offered != request:
                raise _deny()
            if direct_peer is not None:
                if type(native_peer) is not DirectDaemonPeer or native_peer != direct_peer:
                    raise _deny()
            elif type(native_peer) is not native.Peer or native_peer.uid != 1000 or native_peer.pid != peer['pid']:
                raise _deny()

        def authenticate(offered):
            current()
            if offered != request:
                raise _deny()
            body = native.server_proof_payload(offered, clock())
            signed = issuer.sign_with_existing_host_key(host.directory, canonical(body), host.pin)
            proof = canonical(dict(payload=body, signature=signed.hex()))
            current()
            native.verify_server_proof(proof, host.pin, offered, clock())
            return proof

        current()
        seconds = min(300, (_utc(self.context['expires_at']) - clock()).total_seconds())
        if seconds <= 0:
            raise _deny()
        if type(self.gate) is ExistingDevelopmentCustodyGate:
            serve = input_bridge.serve_existing_development_input
            gate = dict(existing_gate=self.gate)
        else:
            serve = input_bridge.serve_protected_input
            gate = dict(custodian_gate=self.gate)
        deadline = time.monotonic() + seconds
        channel = self._server if direct_peer is None else DirectDaemonExecInput(
            context=host.context, peer=direct_peer, current=current, deadline=deadline,
        )
        self._future = self._pool.submit(
            serve,
            self.public,
            self.secure,
            channel,
            request,
            qualify=qualify,
            live=current,
            deadline=deadline,
            authenticate=authenticate,
            **gate,
        )
        self._sequence += 1
        return credential_ready(request)

    def finish(self):
        self.finish_previous()
        if self._sequence != len(native.FIVE_KEY_STEPS) + 1 or (
            type(self.gate) is ExistingDevelopmentCustodyGate and not self.gate.complete_all
        ):
            raise _deny()

    def close(self):
        self.secure.abort()
        if type(self.gate) is ExistingDevelopmentCustodyGate:
            self.gate.abort()
        if self._future is not None:
            try:
                self.finish_previous()
            except Exception:
                pass
        if self._pool is not None:
            self._pool.shutdown(wait=True)
        if self._server is not None:
            self._server.__exit__(None, None, None)
        if self.folder is not None:
            if native._directory(self.folder) != self._folder_identity:
                raise _deny()
            self.folder.rmdir()
            self.folder = None


class NativePeerNamespaceUnavailable(ValueError):
    """The Docker daemon process cannot be identified in the installer namespace."""


def qualify_stock_peer_namespace(read_container, read_cgroups, *, name, image, nonce):
    """Fail before custody or a durable claim if daemon PIDs are not host-visible.

    This read-only preflight is necessary, not sufficient: the existing per-child
    SO_PEERCRED, exact image/container, socket, lifecycle and currentness checks
    still apply to every private input.
    """

    def identity(row):
        cid, pid = row['Id'], row['State']['Pid']
        if (
            not offer._hex(cid)
            or type(pid) is not int
            or pid <= 0
            or row['Name'] != '/' + name
            or row['Image'] != image
            or row['State']['Running'] is not True
            or row['Config']['Labels'].get(LABEL) != nonce
            or row['HostConfig']['PidMode'] != ''
        ):
            raise ValueError()
        return cid, pid

    def cgroups(cid, pid):
        raw = read_cgroups(pid)
        if type(raw) is not str or not 0 < len(raw) <= 65536:
            raise ValueError()
        # Only complete Docker cgroup components qualify, never substring matches.
        expected = {cid, 'docker-' + cid + '.scope'}
        paths = [line.split(':', 2)[2] for line in raw.splitlines()]
        if not any(expected.intersection(path.split('/')) for path in paths):
            raise ValueError()
        return raw

    try:
        cid, pid = identity(read_container())
        observed = cgroups(cid, pid)
        if identity(read_container()) != (cid, pid) or cgroups(cid, pid) != observed:
            raise ValueError()
    except Exception:
        raise NativePeerNamespaceUnavailable(
            'Protected installer peer namespace unavailable; no private custody or claim started'
        ) from None


def qualify_stock_daemon_exec(read_container, probe, *, name, image, nonce):
    """Qualify the direct daemon pipe before private UI or durable claim."""

    def identity(row):
        cid, pid = row['Id'], row['State']['Pid']
        if (
            not offer._hex(cid)
            or type(pid) is not int
            or pid <= 0
            or row['Name'] != '/' + name
            or row['Image'] != image
            or row['State']['Running'] is not True
            or row['Config']['Labels'].get(LABEL) != nonce
            or row['HostConfig']['PidMode'] != ''
        ):
            raise _deny()
        return cid, pid

    try:
        cid, pid = identity(read_container())
        challenge = secrets.token_bytes(32)
        if probe(cid, challenge) != challenge or identity(read_container()) != (cid, pid):
            raise _deny()
    except Exception:
        raise NativePeerNamespaceUnavailable(
            'Protected installer daemon pipe unavailable; no private custody or claim started'
        ) from None


def _read_stock_cgroups(pid):
    with Path('/proc', str(pid), 'cgroup').open(encoding='ascii') as stream:
        return stream.read(65537)


def _open_private_dispatch(factory, context, *, live, claim, qualify_peer, require_budget):
    """Qualify the exact daemon peer and private browser/socket before the host attempt."""
    qualify_peer()
    require_budget()
    private = factory(context)
    if type(private) is not FiveKeyProtectedInputs:
        raise _deny()
    try:
        nonce = private.start(context, live=live)
        if type(nonce) is not str or re.fullmatch(r'[a-f0-9]{32}', nonce) is None:
            raise _deny()
        live()
        require_budget()
        return private, nonce, claim(private)
    except (Exception, KeyboardInterrupt):
        private.close()
        raise


def invoke_stock_five_key_installer(
    host,
    *,
    private_ui_factory,
    scope,
    offer_fingerprint,
    read_scope,
    read_members,
    read_vmware_pins,
    read_assets,
    read_binding,
    clock,
    parallel_bindings=False,
    legacy_selection_wire=None,
    operation_lease=None,
):
    """Exact approved existing Development installation. No public route or general command.

    The trusted installer owns the protected UI and actual qualified custodian
    gate factory. Do not invoke until these are available; there is no fallback
    to a terminal, stored plaintext or a generic signer command.
    """
    if type(host) is not HostService or not callable(private_ui_factory) or os.name != 'posix':
        raise _deny()
    ports = dict(
        scope=scope,
        offer_fingerprint=offer_fingerprint,
        read_scope=read_scope,
        read_members=read_members,
        read_vmware_pins=read_vmware_pins,
        read_assets=read_assets,
        read_binding=read_binding,
        clock=clock,
        parallel_bindings=parallel_bindings,
        **({'legacy_selection_wire': legacy_selection_wire} if legacy_selection_wire is not None else {}),
    )
    initial = review.prepare_managed_approved_five_key_review(host, **ports)
    if initial is None:
        raise _deny()
    prepared, decision = initial.prepared, json.loads(initial.approval_wire)

    public = offer.parse_key_offer(prepared.offer_wire, now=clock())
    timed = 'approval_expires_at' in public
    if timed != (operation_lease is not None):
        raise _deny()

    def current_operation():
        if timed:
            return dispatch.require_timed_operation(host, operation_lease, scope=scope,
                                                    offer_wire=prepared.offer_wire, decision=decision, clock=clock)
        return prepared.intent.authority_plan.expires_at

    operation_expiry = current_operation()
    if timed:
        operation_lease.start()

    def require_budget():
        dispatch.require_ceremony_budget(current_operation(), clock=clock)

    require_budget()
    permit, pin = host.permit, host.pin
    fd = issuer._directory_fd(host.directory)
    try:
        raw = issuer._read(fd, 'managed-issuer-' + permit.source_sha + '.json', 16384)
        if (
            issuer.verify_install_permit(raw, pin, project=permit.project, source=permit.source_sha, now=clock())
            != permit
        ):
            raise _deny()
    finally:
        os.close(fd)
    begin = dict(
        schema='kaori.automation.native_five_key_stock_begin.v1',
        scope=asdict(scope),
        offer_fingerprint=offer_fingerprint,
        permit=raw.hex(),
        expires_at=operation_expiry.isoformat(),
        **({'offer_expires_at': public['expires_at']} if timed else {}),
    )
    portable = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
    context, socket, identity, source = portable['preflight']()
    if context != host.context or source != scope.source or scope.project != 'kaori-dev-fresh-vscode-' + identity[:16]:
        raise _deny()
    cmd = ['docker', '--context', context]
    image_row = (
        subprocess.check_output(
            [
                *cmd,
                'image',
                'inspect',
                '--format',
                '{{.Id}}|{{index .Config.Labels "org.opencontainers.image.revision"}}',
                'kaori-dev-portable-operator:' + source,
            ],
            text=True,
            timeout=20,
        )
        .strip()
        .split('|')
    )
    if (
        len(image_row) != 2
        or not image_row[0].startswith('sha256:')
        or not offer._hex(image_row[0][7:])
        or image_row[1] != source
    ):
        raise _deny()
    if (
        subprocess.check_output(
            [*cmd, 'volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', portable['STATE_VOLUME']],
            text=True,
            timeout=15,
        ).strip()
        != portable['VOLUME_LABEL'].split('=', 1)[1]
    ):
        raise _deny()
    image = image_row[0]
    args = portable['operator_args'](socket, identity, image, 'native-source-owner-setup')
    name = 'kaori-portable-operator-' + identity[:16]
    if (
        args[args.index('--name') + 1] != name
        or '--tty' in args
        or '--interactive' not in args
        or args[args.index('--network') + 1] != 'none'
    ):
        raise _deny()
    nonce = secrets.token_hex(16)
    args[1:1] = ['--pull', 'never', '--label', LABEL + '=' + nonce, '--log-driver', 'none']
    process = None
    private = None
    stock_context = None
    socket_nonce = None
    socket_announced = False
    packet = None
    channel = None
    retired_ref = None

    with ExitStack() as stack:
        reader = stack.enter_context(review.ManagedNativeOwnerWorkspaceRead(
            host, scope=asdict(scope), clock=clock, **({'timed_operation': True} if timed else {})
        ))
        runtime = host.runtime()

        def current_pair(ref):
            if current_operation() != operation_expiry:
                raise _deny()
            if (
                ref != offer_fingerprint
                or host.pin != pin
                or host.permit != permit
                or not clock() < prepared.intent.authority_plan.expires_at
            ):
                raise _deny()
            if legacy_selection_wire is None:
                value = reader.read_key_approved_context(ref)
            else:
                current = reader.read_existing_development_custody_approval(ref)
                if current is None or current[2] != legacy_selection_wire:
                    raise _deny()
                value = current[:2]
            if value != (prepared.offer_wire, decision):
                raise _deny()
            return value

        def live():
            current_pair(offer_fingerprint)
            if process is None or process.poll() is not None:
                raise _deny()

        try:
            current_pair(offer_fingerprint)
            process = subprocess.Popen(
                [*cmd, *args], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
            deadline = time.monotonic() + min(1800 if timed else 900, (_utc(begin['expires_at']) - clock()).total_seconds())
            frames = stock_host._Frames(process, deadline)
            frames.send({'five_key_install': begin})

            def nested(op):
                if stock_context is None:
                    raise _deny()
                frames.send({'stock-read': {'op': op, 'lifecycle_ref': stock_context['lifecycle_ref']}})
                row = frames.receive()
                if type(row) is not dict or set(row) != {'stock-value'}:
                    raise _deny()
                return row['stock-value']

            def lifecycle():
                ref = nested('lifecycle')
                if ref != stock_context['lifecycle_ref']:
                    raise _deny()
                return ref

            def current_dispatch():
                updated = review.prepare_managed_approved_five_key_review(host, **ports)
                if updated != initial:
                    raise _deny()
                return protocol.build_dispatch_packet(
                    updated.prepared, decision, lifecycle_ref=lifecycle(), now=clock()
                )

            def native_authority():
                row = nested('network-authority')
                return None if row is None else wire.qualify_authority_row(row)

            while True:
                row = frames.receive()
                if private is not None:
                    private.finish_previous()
                live()
                if type(row) is not dict:
                    raise _deny()
                if set(row) == {'result'}:
                    expected = dict(
                        state='private-recovery-retired',
                        result_fingerprint=retired_ref,
                        **{f: False for f in offer.FLAGS},
                    )
                    if retired_ref is None or row['result'] != expected or private is None or not socket_announced:
                        raise _deny()
                    private.finish()
                    process.stdin.close()
                    if process.wait(timeout=30) != 0 or frames.buffer or process.stdout.read(1):
                        raise _deny()
                    if subprocess.check_output(
                        [*cmd, 'ps', '-a', '--no-trunc', '-q', '--filter', 'name=^/' + name + '$'],
                        text=True,
                        timeout=15,
                    ).strip():
                        raise _deny()
                    if host.runtime() != runtime:
                        raise _deny()
                    current_pair(offer_fingerprint)
                    return expected
                if set(row) != {'op', 'argument'}:
                    raise _deny()
                op, arg = row['op'], row['argument']
                if op == 'five-key-packet' and stock_context is None:
                    stock_context = qualify_stock_presentation(arg, prepared, permit, pin, now=clock(),
                                                               operation_expires_at=operation_expiry if timed else None)
                    packet = current_dispatch()

                    def claim(private_input):
                        if (type(private_input.gate) is ExistingDevelopmentCustodyGate) != (
                            legacy_selection_wire is not None
                        ):
                            raise _deny()
                        read_custody_audit = (
                            private_input.gate.audit_metadata
                            if type(private_input.gate) is ExistingDevelopmentCustodyGate
                            else None
                        )
                        # The host dispatch itself independently re-derives the
                        # exact packet before the durable claim.
                        return stack.enter_context(
                            dispatch.open_managed_five_key_dispatch(
                                host,
                                packet=packet,
                                scope=scope,
                                offer_fingerprint=offer_fingerprint,
                                lifecycle_ref=lifecycle(),
                                read_current_dispatch=current_dispatch,
                                read_current_review=current_pair,
                                read_native_authority=native_authority,
                                read_lifecycle_ref=lifecycle,
                                clock=clock,
                                read_existing_custody_audit=read_custody_audit,
                                operation_lease=operation_lease,
                                expected_legacy_selection_ref=sha256(legacy_selection_wire).hexdigest()
                                if legacy_selection_wire is not None
                                else None,
                            )
                        )

                    def inspect_stock_peer():
                        # An allowlisted projection avoids reading operator environment or mounts.
                        return json.loads(subprocess.check_output(
                            [*cmd, 'inspect', '--type', 'container', '--format',
                             '{"Id":{{json .Id}},"Name":{{json .Name}},"Image":{{json .Image}},'
                             '"State":{"Pid":{{json .State.Pid}},"Running":{{json .State.Running}}},'
                             '"Config":{"Labels":{{json .Config.Labels}}},'
                             '"HostConfig":{"PidMode":{{json .HostConfig.PidMode}}}}', name],
                            text=True,
                            timeout=15,
                        ))

                    def qualify_peer():
                        if transport_mode(os.getenv('WSL_DISTRO_NAME', '')) == 'unix-peer':
                            qualify_stock_peer_namespace(inspect_stock_peer, _read_stock_cgroups,
                                                         name=name, image=image, nonce=nonce)
                        else:
                            def probe(cid, challenge):
                                # Fixed public challenge with no recovery data, no TTY, and no privileged exec.
                                code = (
                                    "import os,socket,struct,sys;"
                                    "a,b=socket.socketpair();"
                                    "p,u,g=struct.unpack('3i',a.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12));"
                                    "sys.exit(1) if not (p==os.getpid()>1 and u==os.getuid()==1000 and g==os.getgid()==1000) else None;"
                                    "v=sys.stdin.buffer.read(33);sys.exit(1) if len(v)!=32 else None;sys.stdout.buffer.write(v)"
                                )
                                return host.invoke(
                                    ['exec','--interactive','--user','1000:1000',cid,'python','-B','-c',code],
                                    challenge,
                                    timeout=15,
                                )
                            qualify_stock_daemon_exec(inspect_stock_peer, probe, name=name, image=image, nonce=nonce)

                    private, socket_nonce, channel = _open_private_dispatch(
                        private_ui_factory, stock_context, live=live, claim=claim, qualify_peer=qualify_peer,
                        require_budget=require_budget,
                    )
                    response = packet.hex()
                elif op == 'five-key-input-ready' and channel is not None and private is not None:
                    if arg != stock_context or socket_announced:
                        raise _deny()
                    socket_announced = True
                    response = socket_nonce
                elif op == 'five-key-native' and channel is not None and private is not None and socket_announced:
                    frame = wire.qualify_public_frame(arg)
                    if frame['op'] == 'credential-request':
                        request = native._read_request(bytes.fromhex(frame['argument']))
                        response = private.serve(request, host=host, peer=nested('native-peer'), clock=clock)
                    else:
                        response = channel.read_public_frame(frame)
                elif (
                    op == 'five-key-retired-result'
                    and channel is not None
                    and private is not None
                    and socket_announced
                    and retired_ref is None
                ):
                    decoded = protocol.qualify_dispatch_packet(
                        packet,
                        scope=scope,
                        owner_pin=pin,
                        offer_fingerprint=offer_fingerprint,
                        lifecycle_ref=lifecycle(),
                        now=clock(),
                    )
                    receipt = wire.qualify_retired_result(arg, decoded, now=clock())
                    private.finish()
                    retired_ref = sha256(canonical(receipt)).hexdigest()
                    response = retired_ref
                else:
                    raise _deny()
                frames.send({'value': response})
        except (Exception, KeyboardInterrupt) as exc:
            if process is not None and process.poll() is None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
                # Never force-kill the outer operator while its native child
                # might still hold a generated root. EOF lets it retire.
                try:
                    process.wait(timeout=360)
                except subprocess.TimeoutExpired:
                    raise _deny() from None
            if isinstance(exc, (NativePeerNamespaceUnavailable, dispatch.NativeCeremonyBudgetUnavailable)):
                raise exc from None
            raise _deny() from None
        finally:
            if private is not None:
                private.close()
            if process is not None:
                if process.stdin is not None and not process.stdin.closed:
                    process.stdin.close()
                if process.stdout is not None:
                    process.stdout.close()
