"""Serve the reviewer browser on WSL loopback without forwarding to the editor."""

from __future__ import annotations

import json
import re
import socket
import subprocess
from collections.abc import Callable
from time import monotonic

from scripts.devcontainer.inventory_editor_browser_pipe import REVIEW_PORT, copy_tls

_SERVICE = 'editor-inventory-reviewer'
_AUTH_MOUNTS = {
    '/run/kaori/inventory-publication-authority', '/run/kaori/postgres-ca.crt',
    '/run/kaori/editor-inventory-review', '/run/kaori/editor-inventory-decision',
    '/run/kaori/inventory-authentication/postgresql-runtime.json',
    '/run/kaori/inventory-authentication/startup',
}


def qualify_reviewer_endpoint(metadata: object, *, project: str, image: str, pending_authentication: bool = False) -> str:
    """Identify only the separately launched, immutable reviewer container."""
    if not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) or not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
        raise ValueError('Unqualified reviewer bridge deployment.')
    if type(metadata) is not list or len(metadata) != 1 or type(metadata[0]) is not dict:
        raise ValueError('Unqualified reviewer container inspection.')
    record = metadata[0]
    config, state, runtime = (record.get(name) for name in ('Config', 'State', 'HostConfig'))
    if not all(type(part) is dict for part in (config, state, runtime)):
        raise ValueError('Unqualified reviewer container inspection.')
    if type(pending_authentication) is not bool:
        raise ValueError('Unqualified reviewer bridge target.')
    service, uid, role = (
        ('editor-inventory-pending-authentication', '1203:1203', 'pending-authentication')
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
        or state.get('Running') is not True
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
            pending_authentication=pending_authentication,
        )
        if qualified != container_id:
            raise ValueError('Reviewer container changed.')

    verify()
    uid = '1203:1203' if pending_authentication else '1202:1202'
    deadline = monotonic() + 300
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as browser:
        browser.bind(('127.0.0.1', REVIEW_PORT))
        browser.listen(3)
        browser.settimeout(0.5)
        while not stop_requested() and monotonic() < deadline:
            try:
                incoming, _ = browser.accept()
            except TimeoutError:
                continue
            with incoming:
                verify()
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
                            close_local_input=pipe.stdin.close,
                        )
                    except (OSError, ValueError):
                        pass
                    finally:
                        if pipe.poll() is None:
                            pipe.kill()



def main() -> None:
    """Operator entrypoint for the already-qualified isolated Authentication service only."""
    import argparse

    parser = argparse.ArgumentParser(description='Protected pending Authentication browser bridge.')
    parser.add_argument('--context', required=True)
    parser.add_argument('--container', required=True)
    parser.add_argument('--project', required=True)
    parser.add_argument('--image', required=True)
    args = parser.parse_args()
    try:
        bridge_reviewer(
            context=args.context, container_id=args.container, project=args.project, image=args.image,
            stop_requested=lambda: False, pending_authentication=True,
        )
    except KeyboardInterrupt:
        return
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit('Protected Authentication bridge refused; no fallback was used.') from None


if __name__ == '__main__':
    main()
