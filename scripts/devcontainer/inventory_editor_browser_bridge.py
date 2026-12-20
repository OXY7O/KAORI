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


def qualify_reviewer_endpoint(metadata: object, *, project: str, image: str) -> str:
    """Identify only the separately launched, immutable reviewer container."""
    if not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) or not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
        raise ValueError('Unqualified reviewer bridge deployment.')
    if type(metadata) is not list or len(metadata) != 1 or type(metadata[0]) is not dict:
        raise ValueError('Unqualified reviewer container inspection.')
    record = metadata[0]
    config, state, runtime = (record.get(name) for name in ('Config', 'State', 'HostConfig'))
    if not all(type(part) is dict for part in (config, state, runtime)):
        raise ValueError('Unqualified reviewer container inspection.')
    labels = config.get('Labels')
    cid = record.get('Id')
    if (
        type(labels) is not dict
        or labels.get('com.docker.compose.project') != project
        or labels.get('com.docker.compose.service') != _SERVICE
        or type(cid) is not str or re.fullmatch(r'[a-f0-9]{64}', cid) is None
        or record.get('Image') != image
        or state.get('Running') is not True
        or config.get('User') != '1202:1202'
        or config.get('Entrypoint')
        != ['python', '-B', '-m', 'scripts.devcontainer.inventory_editor_launch', 'reviewer']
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
    return cid


def bridge_reviewer(
    *,
    context: str,
    container_id: str,
    project: str,
    image: str,
    stop_requested: Callable[[], bool],
) -> None:
    """Serve a short private window; use an exact container ID and no Docker-published port."""
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', context) or not re.fullmatch(r'[a-f0-9]{64}', container_id):
        raise ValueError('Exact Docker context and reviewer ID required.')
    docker = ['docker', '--context', context]

    def verify() -> None:
        observation = subprocess.run(
            [*docker, 'inspect', '--type', 'container', container_id],
            capture_output=True, text=True, timeout=5, check=True,
        )
        if qualify_reviewer_endpoint(json.loads(observation.stdout), project=project, image=image) != container_id:
            raise ValueError('Reviewer container changed.')

    verify()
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
                    [*docker, 'exec', '-i', '--user', '1202:1202', container_id, 'python', '-B', '-m',
                     'scripts.devcontainer.inventory_editor_browser_pipe'],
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
