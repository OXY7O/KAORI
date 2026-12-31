"""Stock host-only fresh installer exchange; no root, provider or App access.

The caller must supply a current, independently qualified exact installer
context, a native fixed inspection child, and explicit owner UI approval.
All signing uses the existing host key; only public artifacts cross the mount.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import time
import webbrowser
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_native_custody_exchange as exchange
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import managed_issuer_host_controller as signer


@dataclass(frozen=True, slots=True)
class Session:
    identity: str
    source: str
    nonce: str
    directory: Path
    custody: Path
    pin: bytes
    selection: bytes
    stage_directory: Path | None = None


def _deny():
    return ValueError('Fresh installer owner response unqualified; preserve target without retry')


def _directory(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    if path.resolve(strict=True) != path:
        raise _deny()
    fd = signer._directory_fd(path)
    try:
        observed, actual = os.fstat(fd), path.lstat()
        if not stat.S_ISDIR(actual.st_mode) or (observed.st_dev, observed.st_ino) != (actual.st_dev, actual.st_ino):
            raise _deny()
    except Exception:
        os.close(fd)
        raise
    return fd


def _create(fd, name, raw, limit=4096):
    if not 0 < len(raw) <= limit:
        raise _deny()
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(handle, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)
    if signer._read(fd, name, limit) != raw:
        raise _deny()


def _signed(custody, payload, pin):
    raw = public.canonical(payload)
    signature = signer.sign_with_existing_host_key(custody, raw, pin)
    return public.canonical({'payload': payload, 'signature': signature.hex()})


def start_selection(identity, source, nonce, *, check, now):
    """Called solely after an explicit local installer prepare selection."""
    payload = exchange.selection_payload(identity, source, nonce, now)
    if os.name != 'posix' or check() != (identity, source):
        raise _deny()
    home = Path.home().resolve(strict=True)
    custody = home / '.kaori-deployment-signers' / identity
    with_fd = _directory(custody.parent)
    os.close(with_fd)
    fd = _directory(custody)
    try:
        pin = signer._pin(fd)
        wire = _signed(custody, payload, pin)
        exchange.verify_selection(wire, pin, identity=identity, source=source, nonce=nonce, now=now)
        if check() != (identity, source) or signer._pin(fd) != pin:
            raise _deny()
    finally:
        os.close(fd)
    parent = home / '.kaori-fresh-owner-exchanges'
    fd = _directory(parent, create=True)
    try:
        name = 'kaori-fresh-owner-' + nonce
        os.mkdir(name, mode=0o700, dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)
    folder = parent / name
    fd = _directory(folder)
    try:
        _create(fd, exchange.SELECTION, wire)
    finally:
        os.close(fd)
    return Session(identity, source, nonce, folder, custody, pin, wire)


def respond(session, *, check, inspect, approve, clock):
    """Inspect, display exact owner choice, and sign one immutable cohort once."""
    if type(session) is not Session:
        raise _deny()
    home = Path.home().resolve(strict=True)
    if (
        session.custody != home / '.kaori-deployment-signers' / session.identity
        or session.directory != home / '.kaori-fresh-owner-exchanges' / ('kaori-fresh-owner-' + session.nonce)
    ):
        raise _deny()
    fd = _directory(session.directory)
    custody_fd = None
    try:
        custody_fd = _directory(session.custody)
        raw = signer._read(fd, exchange.REQUEST, exchange.REQUEST_LIMIT)
        value = exchange.read_request(raw, session.nonce, clock())

        def current():
            expected = (session.identity, session.source)
            observed, actual = os.fstat(fd), session.directory.lstat()
            cinfo, cactual = os.fstat(custody_fd), session.custody.lstat()
            if (
                check() != expected
                or value.binding.project != 'kaori-dev-fresh-vscode-' + session.identity[:16]
                or value.binding.source != session.source
                or (observed.st_dev, observed.st_ino) != (actual.st_dev, actual.st_ino)
                or (cinfo.st_dev, cinfo.st_ino) != (cactual.st_dev, cactual.st_ino)
                or signer._pin(custody_fd) != session.pin
                or set(os.listdir(fd)) != {exchange.SELECTION, exchange.REQUEST}
                or signer._read(fd, exchange.SELECTION, 4096) != session.selection
                or signer._read(fd, exchange.REQUEST, exchange.REQUEST_LIMIT) != raw
                or exchange.read_request(raw, session.nonce, clock()) != value
            ):
                raise _deny()
            exchange.verify_selection(session.selection, session.pin, identity=session.identity,
                                      source=session.source, nonce=session.nonce, now=clock())

        def native_readback():
            current()
            result = inspect(value)
            current()
            exchange.verify_inspection(result, value, session.pin, clock())

        native_readback()
        if approve(value) != value.fingerprint:
            raise _deny()
        native_readback()
        prefix = 'fresh-custody-approval-' + value.fingerprint
        pending, receipt, verified = prefix + '.pending', prefix + '.json', prefix + '.verified'
        if any(name in os.listdir(custody_fd) for name in (pending, receipt, verified)):
            raise _deny()
        claim = public.canonical({
            'schema': 'kaori.native_fresh_custody.owner_signing_attempt.v1',
            'binding': asdict(value.binding),
            'cohort_fingerprint': value.fingerprint,
            'owner_pin_sha256': sha256(session.pin).hexdigest(),
        })
        _create(custody_fd, pending, claim)
        current()
        payload = exchange.approval_payload(value, clock())
        wire = _signed(session.custody, payload, session.pin)
        native_readback()
        exchange.verify_approval(wire, value, session.pin, clock())
        if signer._read(custody_fd, pending, 4096) != claim:
            raise _deny()
        _create(custody_fd, receipt, wire)
        _create(custody_fd, verified, sha256(wire).hexdigest().encode('ascii'))
        current()
        exchange.verify_approval(wire, value, session.pin, clock())
        _create(fd, exchange.RESPONSE, wire)
        return wire
    except Exception:
        raise _deny() from None
    finally:
        if custody_fd is not None:
            os.close(custody_fd)
        os.close(fd)


def _open_browser(url):
    """Use the local default browser; never print or send the capability URL."""
    if os.environ.get('WSL_DISTRO_NAME'):
        opener = shutil.which('wslview') or shutil.which('explorer.exe')
        if opener is None:
            raise _deny()
        subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif not webbrowser.open(url, new=1):
        raise _deny()


def _capture(docker, context, args, limit=65536):
    result = docker(context, args, capture_output=True, timeout=30)
    if result.returncode or len(result.stdout) > limit or type(result.stdout) is not bytes:
        raise _deny()
    return result.stdout


def _stage_mounts(session, readonly=False):
    if session.stage_directory is None:
        return []
    from scripts.devcontainer.fresh_lifecycle_stage_native import STAGES

    path = session.stage_directory
    if (path != session.directory.parent / ('kaori-fresh-lifecycle-' + session.nonce)
            or path.resolve(strict=True) != path or not path.is_dir()
            or any(c in str(path) for c in (',', '$', '\n', '\r', '\x00', '"'))):
        raise _deny()
    return ['--mount', f'type=bind,source={path},target={STAGES}' + (',readonly' if readonly else '')]


def _open_stage_session(session):
    parent = session.directory.parent
    path = parent / ('kaori-fresh-lifecycle-' + session.nonce)
    fd = _directory(parent)
    try:
        os.mkdir(path.name, mode=0o700, dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)
    fd = _directory(path)
    os.close(fd)
    return replace(session, stage_directory=path)


def _mounts_for_session(args, image, session):
    """Add the scoped public exchanges and installed read-only pin only."""
    folder = str(session.directory)
    if (
        not session.directory.is_absolute()
        or any(c in folder for c in (',', '$', '\n', '\r', '\x00'))
        or args[-4:] != [image, 'kaori-dev-fresh-vscode-' + session.identity[:16], session.identity, 'install']
    ):
        raise _deny()
    from scripts.devcontainer.fresh_native_custody_exchange import EXCHANGE, PIN
    project = 'kaori-dev-fresh-vscode-' + session.identity[:16]
    return [
        *args[:-4], '--pull', 'never',
        '--mount', f'type=bind,source={folder},target={EXCHANGE}',
        '--mount', f'type=volume,source={project}-issuer-authority,volume-subpath=root.pub,volume-nocopy,target={PIN},readonly',
        *_stage_mounts(session),
        *args[-4:],
    ]


def _qualify_daemon_binds(docker, context, checkout, session, operator_image):
    """Independently resolve Docker's canonical host->daemon bind names.

    The probe is created but never started, has no socket, provider, private
    key, or network. Only the exact recorded owned probe ID is removed.
    """
    from scripts.devcontainer.fresh_native_custody_exchange import EXCHANGE
    from scripts.devcontainer.portable_docker import source_path

    if (
        re.fullmatch(r'[a-f0-9]{32}', session.nonce) is None
        or re.fullmatch(r'sha256:[a-f0-9]{64}', operator_image) is None
        or any(not p.is_absolute() or p.resolve(strict=True) != p or not p.is_dir()
               or any(c in str(p) for c in (',', '$', '\n', '\r', '\x00', '"'))
               for p in (checkout, session.directory))
    ):
        raise _deny()
    name = 'kaori-fresh-owner-bind-' + session.nonce
    label = 'org.kaori.fresh-owner-bind'
    cid = _capture(docker, context, [
        'create', '--pull', 'never', '--name', name, '--label', label + '=' + session.nonce,
        '--network', 'none', '--read-only', '--user', '1000:1000', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges:true', '--entrypoint', '/bin/false',
        '--mount', f'type=bind,source={checkout},target=/workspace/kaori,readonly',
        '--mount', f'type=bind,source={session.directory},target={EXCHANGE},readonly',
        *_stage_mounts(session, readonly=True),
        operator_image,
    ], 1024).decode('ascii').strip()
    if re.fullmatch(r'[a-f0-9]{64}', cid) is None:
        raise _deny()
    raw = _capture(docker, context, ['inspect', '--type', 'container', '--format',
        '{{.Id}}|{{.Image}}|{{.Name}}|{{.State.Status}}|{{index .Config.Labels "' + label + '"}}|{{json .Mounts}}',
        cid]).decode('ascii').strip().split('|', 5)
    if len(raw) != 6 or raw[:5] != [cid, operator_image, '/' + name, 'created', session.nonce]:
        raise _deny()
    try:
        mounts = json.loads(raw[5])
        results = []
        targets = ['/workspace/kaori', str(EXCHANGE)]
        if session.stage_directory is not None:
            from scripts.devcontainer.fresh_lifecycle_stage_native import STAGES
            targets.append(str(STAGES))
        if type(mounts) is not list or len(mounts) != len(targets):
            raise _deny()
        for target in targets:
            matches = [m for m in mounts if m.get('Destination') == target]
            if len(matches) != 1 or matches[0].get('Type') != 'bind' or matches[0].get('RW') is not False:
                raise _deny()
            results.append(source_path(matches[0]['Source'], '.'))
        if len(set(results)) != len(results):
            raise _deny()
        return tuple(results)
    finally:
        if _capture(docker, context, ['rm', cid], 1024).decode('ascii').strip() != cid:
            raise _deny()


def _inspect_live(docker, context, session, value, operator_image, seen, expected_binds):
    from scripts.devcontainer import fresh_native_custody_portable_launch as launch
    from scripts.devcontainer.portable_docker import source_path

    project = 'kaori-dev-fresh-vscode-' + session.identity[:16]
    name = 'kaori-portable-operator-' + session.identity[:16]
    raw = _capture(docker, context, ['inspect', '--type', 'container', '--format',
                                   '{{.Id}}|{{.Image}}|{{.State.Running}}|{{json .Mounts}}', name])
    cid, image, running, mounts = raw.decode('ascii').strip().split('|', 3)
    if (
        re.fullmatch(r'[a-f0-9]{64}', cid) is None
        or image != operator_image or running != 'true'
        or seen not in ([], [cid])
        or value.binding.project != project or value.binding.source != session.source
    ):
        raise _deny()
    if not seen:
        seen.append(cid)
    mounts = json.loads(mounts)
    def exactly(target):
        found = [m for m in mounts if m.get('Destination') == target]
        if len(found) != 1:
            raise _deny()
        return found[0]
    from scripts.devcontainer.fresh_native_custody_exchange import EXCHANGE, PIN
    checkout, folder, pin = exactly('/workspace/kaori'), exactly(str(EXCHANGE)), exactly(str(PIN))
    if (
        checkout.get('Type') != 'bind' or checkout.get('RW') is not True
        or folder.get('Type') != 'bind' or folder.get('RW') is not True
        or not folder.get('Source', '').endswith('/kaori-fresh-owner-' + session.nonce)
        or pin.get('Type') != 'volume' or pin.get('RW') is not False
        or pin.get('Name') != project + '-issuer-authority'
    ):
        raise _deny()
    source = source_path(checkout['Source'], '.')
    if (source, source_path(folder['Source'], '.')) != expected_binds[:2]:
        raise _deny()
    if session.stage_directory is not None:
        from scripts.devcontainer.fresh_lifecycle_stage_native import STAGES
        stage_mount = exactly(str(STAGES))
        if (len(expected_binds) != 3 or stage_mount.get('Type') != 'bind'
                or stage_mount.get('RW') is not True
                or source_path(stage_mount['Source'], '.') != expected_binds[2]):
            raise _deny()
    workspace = _capture(docker, context, ['ps', '--no-trunc', '-q', '--filter',
        'label=com.docker.compose.project=' + project, '--filter', 'label=com.docker.compose.service=workspace'], 1024).decode('ascii').strip()
    if re.fullmatch(r'[a-f0-9]{64}', workspace) is None:
        raise _deny()
    observed = _capture(docker, context, ['inspect', '--type', 'container', '--format',
        '{{.Image}}|{{.State.Running}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}', workspace], 1024).decode('ascii').strip()
    network = _capture(docker, context, ['network', 'inspect', '--format',
        '{{index .Labels "com.docker.compose.project"}}', project + '_default'], 1024).decode('ascii').strip()
    if observed != value.binding.image + '|true|' + project + '|workspace' or network != project:
        raise _deny()
    return _capture(docker, context, launch.job_command(value, checkout=source, phase='inspect'), 4096)


def _bound_stage_operator(docker, context, session, operator_image, seen, expected_binds):
    from scripts.devcontainer.fresh_lifecycle_stage_native import STAGES
    from scripts.devcontainer.portable_docker import source_path

    project = 'kaori-dev-fresh-vscode-' + session.identity[:16]
    name = 'kaori-portable-operator-' + session.identity[:16]
    raw = _capture(docker, context, ['inspect', '--type', 'container', '--format',
        '{{.Id}}|{{.Image}}|{{.State.Running}}|{{json .Mounts}}', name])
    cid, image, running, mounts = raw.decode('ascii').strip().split('|', 3)
    if (re.fullmatch(r'[a-f0-9]{64}', cid) is None or image != operator_image
            or running != 'true' or seen not in ([], [cid]) or len(expected_binds) != 3):
        raise _deny()
    if not seen:
        seen.append(cid)
    mounts = json.loads(mounts)
    for target, expected in zip(('/workspace/kaori', str(exchange.EXCHANGE), str(STAGES)), expected_binds, strict=True):
        matched = [m for m in mounts if m.get('Destination') == target]
        if (len(matched) != 1 or matched[0].get('Type') != 'bind'
                or matched[0].get('RW') is not True or source_path(matched[0]['Source'], '.') != expected):
            raise _deny()
    for target, volume, rw in ((str(exchange.PIN), project+'-issuer-authority', False),
                               ('/home/vscode/.kaori-dev/fresh', 'kaori-dev-native-portable-state-v1', True)):
        matched = [m for m in mounts if m.get('Destination') == target]
        if len(matched) != 1 or matched[0].get('Type') != 'volume' or matched[0].get('Name') != volume or matched[0].get('RW') is not rw:
            raise _deny()
    return project,cid


def _inspect_stage_live(docker, context, session, value, operator_image, seen, expected_binds):
    project,cid=_bound_stage_operator(docker,context,session,operator_image,seen,expected_binds)
    if (value.binding.project,value.binding.source,value.binding.image)!=(project,session.source,operator_image):
        raise _deny()
    # Reproduce the fixed portable operator UID/GID transition. Docker exec
    # --user 1000:1000 alone loses its socket supplemental group. The exact
    # inspected operator has only the existing setuid/setgid capabilities;
    # the Python inspector runs nonroot and only reads public state.
    inspector = (
        'set +x; set -eu; socket_gid=$(stat -c %g /var/run/docker.sock); groups=1000; '
        '[[ "$socket_gid" = 1000 ]] || groups="1000,$socket_gid"; '
        'exec setpriv --reuid=1000 --regid=1000 --groups "$groups" --no-new-privs '
        'python3 -B -m scripts.devcontainer.fresh_lifecycle_stage_native inspect "$@"'
    )
    return _capture(docker, context, ['exec', '--user', '0:0', '--workdir', '/workspace/kaori', cid,
        'bash', '-ec', inspector, 'kaori-stage-inspector', project, value.binding.cluster,
        value.stage], 1024).decode('ascii').strip()



def _inspect_preinit_live(docker,context,session,value,operator_image,seen,expected_binds,*,request):
    """Native binding-only readback never takes the public request directory lock."""
    from scripts.devcontainer import fresh_preinit_decision as decision

    project,cid=_bound_stage_operator(docker,context,session,operator_image,seen,expected_binds)
    binding=value.binding
    if (
        type(binding) is not decision.PreInitBinding
        or (binding.project,binding.identity,binding.source,binding.operator_image,binding.operator_container)
            != (project,session.identity,session.source,operator_image,cid)
        or value.session_nonce!=session.nonce
    ):
        raise _deny()
    inspector=(
        'set +x; set -eu; socket_gid=$(stat -c %g /var/run/docker.sock); groups=1000; '
        '[[ "$socket_gid" = 1000 ]] || groups="1000,$socket_gid"; '
        'exec setpriv --reuid=1000 --regid=1000 --groups "$groups" --no-new-privs '
        'python3 -B -m scripts.devcontainer.fresh_preinit_bridge "$@"'
    )
    mode='inspect-request' if request else 'inspect-binding'
    raw=_capture(docker,context,['exec','--user','0:0','--workdir','/workspace/kaori',cid,
        'bash','-ec',inspector,'kaori-preinit-inspector',mode,project],4096).strip()
    result=json.loads(raw)
    expected={'binding':asdict(binding),'session_nonce':session.nonce}
    if request:
        expected['request_sha256']=value.fingerprint
    if result!=expected or raw!=public.canonical(expected):
        raise _deny()
    return value.fingerprint if request else binding


def bind_selected_native_enrollment(ui,secure,session,*,clock,check):
    """Exact owner-admitted public enrollment before any selected provider dispatch.

    The independently approved authentication provider deposits public
    enrollment records in the session-bound directory. No private signer or
    GPG key is opened; missing authority is a HOLD, not the legacy CLI.
    This adapter is invoked by the selected lifecycle coordinator, never by
    the unselected installation path.
    """
    from scripts.devcontainer.fresh_installer_https import ProtectedInstallerUI
    from scripts.devcontainer.fresh_local_authenticator import NativeAuthenticator
    from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI

    if (type(session) is not Session or type(ui) is not InstallerUI
            or type(secure) is not ProtectedInstallerUI or secure.public_origin!=ui.origin):
        raise _deny()
    def qualify_authority():
        home=Path.home().resolve(strict=True)
        if (session.custody!=home/'.kaori-deployment-signers'/session.identity
                or session.directory!=home/'.kaori-fresh-owner-exchanges'/('kaori-fresh-owner-'+session.nonce)
                or check()!=(session.identity,session.source)):
            raise _deny()
        fd=_directory(session.directory)
        custody_fd=None
        try:
            custody_fd=_directory(session.custody)
            if (signer._pin(custody_fd)!=session.pin
                    or signer._read(fd,exchange.SELECTION,4096)!=session.selection):
                raise _deny()
            exchange.verify_selection(session.selection,session.pin,identity=session.identity,
                source=session.source,nonce=session.nonce,now=clock())
            return session.pin
        finally:
            os.close(fd)
            if custody_fd is not None:
                os.close(custody_fd)
    qualify_authority()
    directory=session.custody/('fresh-native-enrollment-'+session.nonce)
    adapter=NativeAuthenticator(directory,session.pin,project='kaori-dev-fresh-vscode-'+session.identity[:16],
        source=session.source,session_nonce=session.nonce,clock=clock,qualify_authority=qualify_authority)
    if adapter.status()!={'principals':7,'recipients':6,'quorum':3,'state':'enrolled'}:
        raise _deny()
    ui.bind_native_enrollment(adapter)
    secure.bind_native_authenticator(adapter)
    return adapter


def _service_preinit(ui,child,session,deadline,*,check,inspect,qualify,clock,operator_image):
    """Dormant host-side pre-init review; selected launcher wiring is separate."""
    from scripts.devcontainer import fresh_preinit_bridge as bridge
    from scripts.devcontainer import fresh_preinit_decision as decision

    folder=session.stage_directory
    if folder is None:
        raise _deny()
    try:
        if not ui.wait(lambda:child.poll() is not None or os.path.lexists(folder/decision.REQUEST),deadline) or child.poll() is not None:
            raise _deny()
        value=bridge.read_host_request(folder,identity=session.identity,source=session.source,operator_image=operator_image,
                                      session_nonce=session.nonce,now=clock())
        def live():
            if child.poll() is not None:
                raise _deny()
            check()
            return qualify(value)
        def review(request):
            ui.await_preinit(request,clock())
            remaining=max(0,(request.issued+decision.WINDOW-clock()).total_seconds())
            if (not ui.wait(lambda:ui.preinit_approval is not None or child.poll() is not None,
                            min(deadline,time.monotonic()+remaining)) or child.poll() is not None):
                return None
            return ui.preinit_approval
        result=bridge.respond_host(folder,claim_dir=session.custody,request=value,pin=session.pin,clock=clock,
                                   qualify=live,inspect=inspect,approve=review,
                                   sign=lambda payload:_signed(session.custody,payload,session.pin))
        if result!=value.fingerprint:
            raise _deny()
        ui.finish_preinit(value,clock())
    except Exception:
        decision.refuse(folder)
        raise _deny() from None


def _service_stage(ui, child, session, stage, deadline, *, check, inspect, clock, operator_image):
    from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery

    try:
        _service_stage_review(ui,child,session,stage,deadline,check=check,inspect=inspect,
                              clock=clock,operator_image=operator_image)
    except Exception:
        if session.stage_directory is not None:
            # Refusal is independent of the earlier custody response. If an
            # approval was already delivered, preserve its uncertain outcome.
            delivery.refuse_stage(session.stage_directory,stage)
        raise


def _service_stage_review(ui, child, session, stage, deadline, *, check, inspect, clock, operator_image):
    from scripts.devcontainer import fresh_lifecycle_stage_host as stage_host
    from scripts.devcontainer.fresh_lifecycle_decision import WINDOW

    if session.stage_directory is None:
        raise _deny()
    path = session.stage_directory / (stage + '.request.json')
    if not ui.wait(lambda: child.poll() is not None or os.path.lexists(path), deadline) or child.poll() is not None:
        raise _deny()
    reviewed = []
    def live():
        if child.poll() is not None:
            raise _deny()
        check()
    def approve(value):
        ui.await_stage(value, clock())
        remaining = max(0, (value.issued + WINDOW - clock()).total_seconds())
        if not ui.wait(lambda: ui.stage_approval is not None or child.poll() is not None,
                       min(deadline, time.monotonic() + remaining)) or child.poll() is not None:
            return None
        reviewed.append(value)
        return ui.stage_approval
    result = stage_host.respond_stage(session.stage_directory, claim_dir=session.custody,
        project='kaori-dev-fresh-vscode-' + session.identity[:16], source=session.source,
        image=operator_image, session_nonce=session.nonce, stage=stage, pin=session.pin,
        clock=clock, check=live, inspect=inspect, approve=approve,
        sign=lambda payload: _signed(session.custody, payload, session.pin))
    if len(reviewed) != 1 or reviewed[0].fingerprint != result:
        raise _deny()
    ui.finish_stage(reviewed[0], clock())


def _refuse(session):
    fd = _directory(session.directory)
    try:
        if exchange.RESPONSE not in os.listdir(fd) and exchange.REFUSED not in os.listdir(fd):
            _create(fd, exchange.REFUSED, b'refused')
    finally:
        os.close(fd)


def run_fresh_owner_installer(*, context, socket_source, identity, source, image, checkout,
                              preflight, docker, operator_args):
    """Actual fresh POSIX installer entry point, using one local browser session.

    Existing private bootstrap remains separate. No new root or secret is
    passed to this host supervisor. Decline leaves the legacy path unselected.
    """
    from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI

    if not (os.name == 'posix' and os.getuid() == 1000 and os.getgid() == 1000):
        raise _deny()

    def check():
        if preflight() != (context, socket_source, identity, source):
            raise _deny()
        clean = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=checkout,
                               capture_output=True, check=False, timeout=15)
        if clean.returncode or clean.stdout:
            raise _deny()
        return identity, source

    def fresh():
        if check() != (identity, source) or docker(context, operator_args(socket_source, identity, image, 'observe')).returncode != 42:
            raise _deny()

    fresh()
    with InstallerUI() as ui:
        _open_browser(ui.url)
        if not ui.wait(lambda: ui.decision is not None, time.monotonic() + 300):
            raise _deny()
        fresh()
        if ui.decision == 'skip':
            return docker(context, operator_args(socket_source, identity, image, 'install')).returncode
        if ui.decision != 'prepare':
            raise _deny()
        exact_image = _capture(docker, context, ['image', 'inspect', '--format',
            '{{.Id}}|{{index .Config.Labels "org.opencontainers.image.revision"}}', image], 1024).decode('ascii').strip()
        operator_image, revision = exact_image.split('|')
        if re.fullmatch(r'sha256:[a-f0-9]{64}', operator_image) is None or revision != source:
            raise _deny()
        session = _open_stage_session(start_selection(identity, source, secrets.token_hex(16), check=check, now=datetime.now(UTC)))
        expected_binds = _qualify_daemon_binds(docker, context, checkout, session, operator_image)
        if check() != (identity, source):
            raise _deny()
        args = _mounts_for_session(operator_args(socket_source, identity, operator_image, 'install'), operator_image, session)
        child = subprocess.Popen(['docker', '--context', context, *args], cwd=checkout)
        deadline = time.monotonic() + 3500
        try:
            seen = []
            def inspect_stage(value):
                if child.poll() is not None:
                    raise _deny()
                return _inspect_stage_live(docker, context, session, value, operator_image, seen, expected_binds)
            _service_stage(ui, child, session, 'virgin-schema', deadline, check=check,
                           inspect=inspect_stage, clock=lambda: datetime.now(UTC), operator_image=operator_image)
            def ready():
                return child.poll() is not None or os.path.lexists(session.directory / exchange.REQUEST)
            if not ui.wait(ready, deadline) or child.poll() is not None:
                raise _deny()
            def inspect(value):
                if child.poll() is not None:
                    raise _deny()
                return _inspect_live(docker, context, session, value, operator_image, seen, expected_binds)
            def approve(value):
                ui.await_exact(value.fingerprint)
                left = min((exchange._time(json.loads(raw)['expires_at']) - datetime.now(UTC)).total_seconds()
                           for raw in value.raw_intakes)
                if not ui.wait(lambda: ui.approved is not None or child.poll() is not None,
                               min(deadline, time.monotonic() + max(0, left))) or child.poll() is not None:
                    return None
                return ui.approved
            respond(session, check=check, inspect=inspect, approve=approve, clock=lambda: datetime.now(UTC))
            _service_stage(ui, child, session, 'internal-workers', deadline, check=check,
                           inspect=inspect_stage, clock=lambda: datetime.now(UTC), operator_image=operator_image)
            if not ui.wait(lambda: child.poll() is not None, deadline):
                raise _deny()
            code = child.returncode
            ui.phase = 'complete' if code == 0 else 'failed'
            ui.wait(lambda: ui.final_seen, time.monotonic() + 30)
            return code
        except Exception:
            _refuse(session)
            ui.phase = 'failed'
            # Do not stop or remove an uncertain partially-installed target.
            # The existing protected child observes refusal and fails closed.
            ui.wait(lambda: child.poll() is not None and ui.final_seen, time.monotonic() + 30)
            raise _deny() from None
