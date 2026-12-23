"""Serve the reviewer browser on WSL loopback without forwarding to the editor."""

from __future__ import annotations

import json
import re
import socket
import subprocess
from collections.abc import Callable
from time import monotonic, sleep, time

from scripts.devcontainer.inventory_editor_browser_pipe import REVIEW_PORT, copy_tls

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
    if not all(type(part) is dict for part in (config, state, runtime)):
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


def bridge_reviewer(
    *,
    context: str | None,
    container_id: str,
    project: str,
    image: str,
    stop_requested: Callable[[], bool],
    pending_authentication: bool = False,
    exclusive: bool = False,
) -> None:
    """Serve a short private window; use an exact container ID and no Docker-published port."""
    if (
        (context is not None and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', context) is None)
        or re.fullmatch(r'[a-f0-9]{64}', container_id) is None
    ):
        raise ValueError('Exact Docker context and reviewer ID required.')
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
    guard = None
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

        def guard():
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

        guard()
    uid = '1203:1203' if pending_authentication else '1202:1202'
    deadline = monotonic() + 300
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as browser:
        browser.bind(('127.0.0.1', REVIEW_PORT))
        browser.listen(3)
        browser.settimeout(0.5)
        while not stop_requested() and monotonic() < deadline:
            if guard is not None:
                guard()
            try:
                incoming, _ = browser.accept()
            except TimeoutError:
                continue
            with incoming:
                verify()
                if guard is not None:
                    guard()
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
                            close_local_input=pipe.stdin.close, guard=guard,
                        )
                    except (OSError, ValueError):
                        pass
                    finally:
                        if pipe.poll() is None:
                            pipe.kill()




def run_private_exclusive_checker(*, context: str, project: str, image: str, operator_command: list[str]) -> int:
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
    with subprocess.Popen(operator_command) as operator:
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
                print('Protected checker: https://reviewer.localhost:5444', flush=True)
                try:
                    bridge_reviewer(context=context, container_id=ids[0], project=project, image=image,
                                    pending_authentication=True, exclusive=True,
                                    stop_requested=lambda: operator.poll() is not None)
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
