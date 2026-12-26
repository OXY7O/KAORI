"""Serve the reviewer browser on WSL loopback without forwarding to the editor."""

from __future__ import annotations

import json
import platform
import re
import secrets
import socket
import subprocess
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import Event
from time import monotonic, sleep, time

from scripts.devcontainer.inventory_editor_browser_pipe import REVIEW_PORT, copy_tls

CANONICAL_BROWSER_PORT = 5443
_SERVICE = 'editor-inventory-reviewer'
_AUTH_MOUNTS = {
    '/run/kaori/inventory-publication-authority', '/run/kaori/postgres-ca.crt',
    '/run/kaori/editor-inventory-review', '/run/kaori/editor-inventory-decision',
    '/run/kaori/inventory-authentication/postgresql-runtime.json',
    '/run/kaori/inventory-authentication/startup',
}


def qualify_reviewer_endpoint(
    metadata: object, *, project: str, image: str, pending_authentication: bool = False, exclusive: bool = False,
) -> str:
    """Identify only the separately launched, immutable reviewer container."""
    if not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) or not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
        raise ValueError('Unqualified reviewer bridge deployment.')
    if type(metadata) is not list or len(metadata) != 1 or type(metadata[0]) is not dict:
        raise ValueError('Unqualified reviewer container inspection.')
    record = metadata[0]
    config, state, runtime = (record.get(name) for name in ('Config', 'State', 'HostConfig'))
    if type(config) is not dict or type(state) is not dict or type(runtime) is not dict:
        raise ValueError('Unqualified reviewer container inspection.')
    if type(pending_authentication) is not bool or type(exclusive) is not bool or (exclusive and not pending_authentication):
        raise ValueError('Unqualified reviewer bridge target.')
    service, uid, role = (
        ('editor-inventory-pending-authentication', '1203:1203',
         'pending-authentication-exclusive' if exclusive else 'pending-authentication')
        if pending_authentication else (_SERVICE, '1202:1202', 'reviewer')
    )
    labels = config.get('Labels')
    cid = record.get('Id')
    if (
        type(labels) is not dict
        or labels.get('com.docker.compose.project') != project
        or labels.get('com.docker.compose.service') != service
        or type(cid) is not str or re.fullmatch(r'[a-f0-9]{64}', cid) is None
        or record.get('Image') != image
        or state.get('Running') is not True or state.get('Paused', False) is not False
        or config.get('User') != uid
        or config.get('Entrypoint')
        != ['python', '-B', '-m', 'scripts.devcontainer.inventory_editor_launch', role]
        or runtime.get('Privileged') is not False
        or runtime.get('ReadonlyRootfs') is not True
        or runtime.get('PortBindings')
        or type(record.get('Mounts')) is not list
        or any(
            type(m) is not dict
            or not (
                (m.get('Type') == 'volume' and m.get('RW') is False)
                or (m.get('Type') == 'tmpfs' and m.get('Destination') == '/tmp')
            )
            for m in record['Mounts']
        )
    ):
        raise ValueError('Reviewer bridge will not connect to an unqualified runtime.')
    if pending_authentication:
        volumes = [m.get('Destination') for m in record['Mounts'] if m['Type'] == 'volume']
        if (
            len(volumes) != len(_AUTH_MOUNTS) or set(volumes) != _AUTH_MOUNTS
            or runtime.get('NetworkMode') != f'{project}_default'
            or runtime.get('PublishAllPorts') is not False
            or runtime.get('CapAdd')
            or set(runtime.get('CapDrop') or ()) != {'ALL'}
            or not set(runtime.get('SecurityOpt') or ()).intersection(
                {'no-new-privileges', 'no-new-privileges:true'}
            )
        ):
            raise ValueError('Pending Authentication bridge runtime is not qualified.')
    return cid


@contextmanager
def reserve_canonical_browser_listener() -> Iterator[socket.socket]:
    """Reserve the existing KAORI address before any exclusive operator starts.

    A WSL bind alone does not prove Windows localhost reaches that socket. A
    one-use random challenge proves the actual Windows loopback route. Never
    kill a listener, change portproxy, or select an alternate browser origin.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            listener.setsockopt(socket.SOL_SOCKET, getattr(socket, 'SO_EXCLUSIVEADDRUSE'), 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', CANONICAL_BROWSER_PORT))
        listener.listen(3)
        if 'microsoft' in platform.release().lower():
            challenge = secrets.token_hex(16)
            # Nonsecret challenge; no HTTPS bypass, credentials or trust changes.
            command = (
                "$ErrorActionPreference='Stop'; "
                "$c=[Net.Sockets.TcpClient]::new(); "
                "try { $c.Connect('127.0.0.1',5443); $s=$c.GetStream(); "
                "$s.ReadTimeout=3000; $r=[IO.StreamReader]::new($s); "
                "[Console]::WriteLine($r.ReadLine()) } finally { $c.Dispose() }"
            )
            with subprocess.Popen(
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            ) as probe:
                try:
                    listener.settimeout(5)
                    with listener.accept()[0] as observed:
                        observed.settimeout(2)
                        observed.sendall((challenge + '\n').encode('ascii'))
                    output, _ = probe.communicate(timeout=5)
                    if probe.returncode != 0 or output.strip() != challenge:
                        raise ValueError('Windows canonical KAORI loopback route is not qualified.')
                except (OSError, subprocess.SubprocessError) as exc:
                    raise ValueError('Windows canonical KAORI loopback route is not qualified.') from exc
                finally:
                    if probe.poll() is None:
                        probe.kill()
        yield listener


def bridge_reviewer(
    *,
    context: str | None,
    container_id: str,
    project: str,
    image: str,
    stop_requested: Callable[[], bool],
    pending_authentication: bool = False,
    exclusive: bool = False,
    canonical_listener: socket.socket | None = None,
) -> None:
    """Serve a short private window; use an exact container ID and no Docker-published port."""
    if (
        (context is not None and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', context) is None)
        or re.fullmatch(r'[a-f0-9]{64}', container_id) is None
    ):
        raise ValueError('Exact Docker context and reviewer ID required.')
    if exclusive != (canonical_listener is not None):
        raise ValueError('Exclusive browser requires the reserved canonical listener.')
    if canonical_listener is not None and canonical_listener.getsockname() != ('127.0.0.1', CANONICAL_BROWSER_PORT):
        raise ValueError('Canonical listener identity differs.')
    docker = ['docker', *(['--context', context] if context is not None else [])]

    def verify() -> None:
        observation = subprocess.run(
            [*docker, 'inspect', '--type', 'container', container_id],
            capture_output=True, text=True, timeout=5, check=True,
        )
        qualified = qualify_reviewer_endpoint(
            json.loads(observation.stdout), project=project, image=image,
            pending_authentication=pending_authentication, exclusive=exclusive,
        )
        if qualified != container_id:
            raise ValueError('Reviewer container changed.')

    verify()
    guard: Callable[[], None] | None = None
    if exclusive:
        from scripts.devcontainer.inventory_editor_overlap_observation import qualify_exclusive_editor_guard

        # Read only the installer-owned public observation in the exact
        # independent service. No credentials or mutable editor files are used.
        read_proof = (
            "import sys; from pathlib import Path; from app.security.authority_files import read_authority_file; "
            "raw=read_authority_file(Path('/run/kaori/inventory-authentication/startup'), "
            "'exclusive-observation.json', max_bytes=4096); assert raw; sys.stdout.buffer.write(raw)"
        )
        raw = subprocess.check_output(
            [*docker, 'exec', '--user', '1203:1203', container_id, 'python', '-B', '-c', read_proof], timeout=5,
        )
        if not 0 < len(raw) <= 4096:
            raise ValueError('Exclusive editor observation unavailable.')
        proof = json.loads(raw)

        def exclusive_guard():
            try:
                ids = subprocess.check_output([*docker, 'ps', '--no-trunc', '-q'], text=True, timeout=4).splitlines()
                if not 0 < len(ids) <= 64 or any(re.fullmatch(r'[a-f0-9]{64}', item) is None for item in ids):
                    raise ValueError('Unqualified Docker observation.')
                records = json.loads(subprocess.check_output(
                    [*docker, 'inspect', '--type', 'container', *ids], timeout=4,
                ))
                if sorted(row.get('Id') for row in records) != sorted(ids):
                    raise ValueError('Docker observation changed.')
                qualify_exclusive_editor_guard(observation=proof, records=records, project=project, now=int(time()))
                service = [row for row in records if row.get('Id') == container_id]
                if qualify_reviewer_endpoint(service, project=project, image=image, pending_authentication=True,
                                              exclusive=True) != container_id:
                    raise ValueError('Exclusive Authentication service changed.')
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                # A guard failure terminates this whole bridge, not only one
                # client connection. No fallback to the immutable endpoint.
                raise RuntimeError('Exclusive Authentication browser window closed.') from exc

        guard = exclusive_guard
        guard()
    uid = '1203:1203' if pending_authentication else '1202:1202'
    deadline = monotonic() + 300
    with (nullcontext(canonical_listener) if canonical_listener is not None else
          socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as browser:
        if canonical_listener is None:
            browser.bind(('127.0.0.1', REVIEW_PORT))
            browser.listen(3)
        else:
            # The exact request is read from the qualified protected container,
            # never from the mutable editor or a user-entered URL.
            code = (
                'from scripts.devcontainer.inventory_editor_launch import read_pending_decision; '
                'p=read_pending_decision(); print(p.intent.connection_id,p.request_event_id)'
            )
            raw = subprocess.check_output(
                [*docker, 'exec', '--user', uid, container_id, 'python', '-B', '-c', code],
                text=True, timeout=5,
            ).strip()
            if re.fullmatch(r'[1-9][0-9]* [1-9][0-9]*', raw) is None:
                raise ValueError('Qualified pending browser route unavailable.')
            connection, event_id = raw.split()
            assert guard is not None
            guard()
            print(f'Protected checker: https://localhost:{CANONICAL_BROWSER_PORT}/platform-operations/'
                  f'infrastructure-automation/{connection}/inventory-preview?request_event={event_id}', flush=True)
        # Browsers reuse idle TLS connections and open parallel asset streams.
        # One idle stream must not occupy the only accept loop. Keep the same
        # exact endpoint, per-stream qualification, byte/time limits and guard;
        # a protected guard failure closes every stream and the entire bridge.
        closing, failed = Event(), Event()
        max_streams = 8
        browser.listen(max_streams)
        browser.settimeout(0.2)

        def check_stream():
            if closing.is_set() or failed.is_set() or stop_requested() or monotonic() >= deadline:
                raise ValueError('Protected browser window closed.')
            if guard is not None:
                try:
                    guard()
                except RuntimeError:
                    failed.set()
                    raise

        def serve_stream(incoming):
            with incoming:
                try:
                    check_stream()
                except ValueError:
                    return
                try:
                    verify()
                except (OSError, ValueError, subprocess.SubprocessError):
                    # Qualification failures are not client disconnects.
                    failed.set()
                    raise
                try:
                    check_stream()
                    with subprocess.Popen(
                        [*docker, 'exec', '-i', '--user', uid, container_id, 'python', '-B', '-m',
                         'scripts.devcontainer.inventory_editor_browser_pipe',
                         *(['pending-authentication'] if pending_authentication else [])],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    ) as pipe:
                        assert pipe.stdin is not None and pipe.stdout is not None
                        try:
                            copy_tls(
                                pipe.stdout.fileno(), pipe.stdin.fileno(), incoming,
                                lifetime=max(0.0, min(25, deadline - monotonic())),
                                close_local_input=pipe.stdin.close, guard=check_stream,
                            )
                        finally:
                            if pipe.poll() is None:
                                pipe.kill()
                except RuntimeError:
                    failed.set()
                    raise
                except (OSError, ValueError):
                    # Client disconnect, bounds or normal shutdown are local.
                    pass
                except subprocess.SubprocessError:
                    failed.set()
                    raise

        with ThreadPoolExecutor(max_workers=max_streams) as pool:
            tasks = set()
            try:
                while not stop_requested() and monotonic() < deadline:
                    for done in {task for task in tasks if task.done()}:
                        tasks.remove(done)
                        done.result()
                    if failed.is_set():
                        raise RuntimeError('Exclusive Authentication browser window closed.')
                    if guard is not None:
                        guard()
                    try:
                        incoming, _ = browser.accept()
                    except TimeoutError:
                        continue
                    if len(tasks) >= max_streams:
                        incoming.close()
                        continue
                    tasks.add(pool.submit(serve_stream, incoming))
            finally:
                closing.set()




def run_private_exclusive_checker(
    *, context: str, project: str, image: str, operator_command: list[str], ingress_state: Path | None = None,
) -> int:
    """Keep the host loopback browser entrypoint coupled to the protected operator."""
    if (re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', context) is None
            or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is None
            or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None):
        raise ValueError('Exact protected checker identity required.')
    docker = ['docker', '--context', context]
    selector = ['--filter', f'label=com.docker.compose.project={project}',
                '--filter', 'label=com.docker.compose.service=editor-inventory-pending-authentication']

    def list_ids(*, all_containers: bool) -> list[str]:
        return subprocess.check_output(
            [*docker, 'ps', *(['--all'] if all_containers else []), '--no-trunc', '-q', *selector],
            text=True, timeout=5,
        ).splitlines()

    if list_ids(all_containers=True):
        raise ValueError('Existing protected Authentication service requires reconciliation.')
    # Do not start a timed request or pause the editor if its normal browser
    # forward still owns the canonical address. Retain the reservation until
    # the protected controller has finished cleanup.
    from scripts.devcontainer.inventory_editor_ingress_owner import exclusive_ingress_lease

    lease = exclusive_ingress_lease(ingress_state) if ingress_state is not None else nullcontext()
    with lease, reserve_canonical_browser_listener() as listener, subprocess.Popen(operator_command) as operator:
        # The protected operator independently bounds the actual paused window.
        # Do not kill the Docker client or unpause on a bridge error: its
        # controller must first stop the exact checker processes.
        while operator.poll() is None:
            ids = list_ids(all_containers=False)
            if len(ids) > 1:
                raise ValueError('Ambiguous protected Authentication service.')
            if ids:
                if re.fullmatch(r'[a-f0-9]{64}', ids[0]) is None:
                    raise ValueError('Unqualified protected Authentication identity.')
                try:
                    bridge_reviewer(context=context, container_id=ids[0], project=project, image=image,
                                    pending_authentication=True, exclusive=True,
                                    stop_requested=lambda: operator.poll() is not None, canonical_listener=listener)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    print('Protected browser window closed; wait for installer reconciliation.', flush=True)
                break
            sleep(0.5)
        return operator.wait()


def main() -> None:
    """Operator entrypoint for the already-qualified isolated Authentication service only."""
    import argparse

    parser = argparse.ArgumentParser(description='Protected pending Authentication browser bridge.')
    parser.add_argument('--context', required=True)
    parser.add_argument('--container', required=True)
    parser.add_argument('--project', required=True)
    parser.add_argument('--image', required=True)
    parser.add_argument('--exclusive-editor', action='store_true')
    args = parser.parse_args()
    if args.exclusive_editor:
        parser.error('Use the private installer to reserve the canonical KAORI browser listener.')
    try:
        bridge_reviewer(
            context=args.context, container_id=args.container, project=args.project, image=args.image,
            stop_requested=lambda: False, pending_authentication=True, exclusive=args.exclusive_editor,
        )
    except KeyboardInterrupt:
        return
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        raise SystemExit('Protected Authentication bridge refused; no fallback was used.') from None


if __name__ == '__main__':
    main()
