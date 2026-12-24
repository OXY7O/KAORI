"""Lifecycle-owned normal / protected HTTPS listener coordination for Development.

The host relay moves opaque TLS to the exact ordinary workspace only. The
existing protected bridge still owns exclusive Authentication and its guards.
The lease drains normal connections before the private operator can start.
No Docker socket or protected startup material is mounted into the editor.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep

from scripts.devcontainer.inventory_editor_browser_bridge import reserve_canonical_browser_listener

_PROJECT = r'kaori-dev-fresh-vscode-[a-f0-9]{16}'
_ID = r'[a-f0-9]{64}'


def ingress_state_directory(project: str) -> Path:
    if re.fullmatch(_PROJECT, project) is None:
        raise ValueError('Unqualified canonical ingress project.')
    root = Path.home() / '.kaori-ingress'
    directory = root / project
    for path in (root, directory):
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink() or not path.is_dir():
            raise ValueError('Unsafe canonical ingress state directory.')
        if os.name != 'nt' and (path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077):
            raise ValueError('Canonical ingress state must be private.')
    return directory


@contextmanager
def _lock(path: Path) -> Iterator[bool]:
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    if path.is_symlink():
        raise ValueError('Unsafe canonical ingress lock.')
    with os.fdopen(os.open(path, flags, 0o600), 'r+b') as stream:
        if os.name == 'nt':
            import msvcrt

            if not stream.read(1):
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _busy(path: Path) -> bool:
    with _lock(path) as acquired:
        return not acquired


def _read_ready(directory: Path) -> dict | None:
    path = directory / 'ready.json'
    if not path.exists():
        return None
    if path.is_symlink() or path.stat().st_size > 2048:
        raise ValueError('Unsafe canonical ingress ready record.')
    result = json.loads(path.read_text(encoding='ascii'))
    if type(result) is not dict:
        raise ValueError('Invalid canonical ingress ready record.')
    return result


def _write_ready(directory: Path, record: dict) -> None:
    with tempfile.NamedTemporaryFile(dir=directory, mode='w', encoding='ascii', delete=False) as temporary:
        json.dump(record, temporary, sort_keys=True)
        name = temporary.name
    os.replace(name, directory / 'ready.json')


def _source_digest() -> str:
    root = Path(__file__).resolve().parent
    return hashlib.sha256(b''.join(
        (root / name).read_bytes() for name in (
            'inventory_editor_ingress_owner.py', 'inventory_editor_browser_bridge.py',
            'inventory_editor_browser_pipe.py',
        )
    )).hexdigest()


def _docker(context: str, *args: str) -> str:
    return subprocess.check_output(['docker', '--context', context, *args], timeout=5, text=True).strip()


def _workspace(context: str, project: str, expected: str | None = None) -> str:
    if re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', context) is None or re.fullmatch(_PROJECT, project) is None:
        raise ValueError('Unqualified canonical ingress target.')
    ids = _docker(context, 'ps', '--no-trunc', '-q',
                  '--filter', f'label=com.docker.compose.project={project}',
                  '--filter', 'label=com.docker.compose.service=workspace').splitlines()
    if len(ids) != 1 or re.fullmatch(_ID, ids[0]) is None or (expected is not None and expected != ids[0]):
        raise ValueError('Exact normal workspace unavailable.')
    records = json.loads(_docker(context, 'inspect', '--type', 'container', ids[0]))
    if len(records) != 1:
        raise ValueError('Exact normal workspace unavailable.')
    row = records[0]
    if (
        row['Id'] != ids[0] or row['State']['Running'] is not True or row['State']['Paused'] is not False
        or row['Config']['Labels'].get('com.docker.compose.project') != project
        or row['Config']['Labels'].get('com.docker.compose.service') != 'workspace'
    ):
        raise ValueError('Normal workspace identity or lifecycle changed.')
    return ids[0]


def _normal_connection(context: str, workspace: str, browser: socket.socket, stop: Event) -> None:
    """Only the ordinary editor pipe is selected here; never a protected role."""
    with browser:
        if stop.is_set():
            return
        browser.settimeout(1)
        # Execute this candidate's ordinary transport bytes, not a module from
        # the independently live-reloading editor checkout. The selected UID
        # and loopback target remain ordinary Development only.
        source = Path(__file__).with_name('inventory_editor_browser_pipe.py').read_text(encoding='utf-8')
        with subprocess.Popen(
            ['docker', '--context', context, 'exec', '-i', '--user', '1000:1000',
             workspace, 'python', '-B', '-c', source, 'editor'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        ) as pipe:
            assert pipe.stdin is not None and pipe.stdout is not None
            downstream_done = Event()

            def upstream() -> None:
                try:
                    while not stop.is_set():
                        try:
                            part = browser.recv(65536)
                        except TimeoutError:
                            continue
                        if not part:
                            return
                        remaining = memoryview(part)
                        while remaining and not stop.is_set():
                            written = pipe.stdin.write(remaining)
                            if not written:
                                return
                            remaining = remaining[written:]
                except OSError:
                    pass
                finally:
                    try:
                        pipe.stdin.close()
                    except OSError:
                        pass

            def downstream() -> None:
                try:
                    while not stop.is_set():
                        part = pipe.stdout.read(65536)
                        if not part:
                            return
                        browser.sendall(part)
                except OSError:
                    pass
                finally:
                    downstream_done.set()

            threads = [Thread(target=upstream), Thread(target=downstream)]
            for thread in threads:
                thread.start()
            try:
                while not stop.is_set() and not downstream_done.wait(0.1):
                    pass
            finally:
                try:
                    browser.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                if pipe.poll() is None:
                    pipe.kill()
                for thread in threads:
                    thread.join()


def serve_editor_ingress(context: str, project: str, workspace: str, directory: Path) -> None:
    record = {'context': context, 'project': project, 'workspace': workspace, 'source': _source_digest()}
    with _lock(directory / 'instance.lock') as instance:
        if not instance:
            raise ValueError('Canonical ingress owner already exists.')
        while True:
            if _busy(directory / 'review.lock'):
                sleep(0.2)
                continue
            if _source_digest() != record['source']:
                return
            _workspace(context, project, workspace)
            with _lock(directory / 'normal.lock') as drain:
                if not drain:
                    sleep(0.2)
                    continue
                if _busy(directory / 'review.lock'):
                    continue
                stop = Event()
                with reserve_canonical_browser_listener() as browser, ThreadPoolExecutor(max_workers=32) as pool:
                    browser.settimeout(0.2)
                    tasks = set()
                    next_observation = monotonic() + 1
                    _write_ready(directory, record)
                    try:
                        while not _busy(directory / 'review.lock'):
                            if monotonic() >= next_observation:
                                if _source_digest() != record['source']:
                                    return
                                if _busy(directory / 'review.lock'):
                                    break
                                _workspace(context, project, workspace)
                                next_observation = monotonic() + 1
                            tasks = {task for task in tasks if not task.done()}
                            try:
                                incoming, _ = browser.accept()
                            except TimeoutError:
                                continue
                            if _busy(directory / 'review.lock') or len(tasks) >= 32:
                                incoming.close()
                                continue
                            try:
                                _workspace(context, project, workspace)
                            except (OSError, ValueError, subprocess.SubprocessError):
                                incoming.close()
                                raise
                            tasks.add(pool.submit(_normal_connection, context, workspace, incoming, stop))
                    finally:
                        # Stop admitting connections and drain every normal pipe
                        # before the normal lease is released to the checker.
                        stop.set()
                        (directory / 'ready.json').unlink(missing_ok=True)


@contextmanager
def exclusive_ingress_lease(
    directory: Path, *, workspace_switch_committed: Callable[[], bool] | None = None,
) -> Iterator[None]:
    original = _read_ready(directory)
    if original is None or not _busy(directory / 'instance.lock'):
        raise ValueError('Canonical Development ingress owner is not ready; reopen the DevContainer.')
    owns_review = False
    try:
        with _lock(directory / 'review.lock') as review:
            if not review:
                raise ValueError('Another canonical review ingress lease exists.')
            owns_review = True
            deadline = monotonic() + 15
            while monotonic() < deadline:
                with _lock(directory / 'normal.lock') as drained:
                    if drained:
                        if _read_ready(directory) is not None or not _busy(directory / 'instance.lock'):
                            raise ValueError('Normal ingress drain was not confirmed.')
                        yield
                        break
                sleep(0.1)
            else:
                raise ValueError('Normal ingress did not drain before private checker startup.')
    finally:
        # The protected controller has finished (or refused). Wait for the
        # original normal relay to regain 5443; never start a replacement editor.
        if owns_review:
            deadline = monotonic() + 15
            retired = workspace_switch_committed is not None and workspace_switch_committed()
            while monotonic() < deadline:
                ready = _read_ready(directory)
                running = _busy(directory / 'instance.lock')
                if retired:
                    if ready is None and not running:
                        break
                elif ready == original or not running:
                    break
                sleep(0.2)
            if retired:
                if _read_ready(directory) is not None or _busy(directory / 'instance.lock'):
                    raise ValueError('Committed workspace switch did not retire the original ingress owner.')
            elif _read_ready(directory) != original or not _busy(directory / 'instance.lock'):
                raise ValueError('Canonical normal ingress restoration was not verified.')


def _direct_publisher_workspace(context: str, project: str) -> tuple[str, str]:
    """Verify exactly one immutable workspace owns the canonical loopback port."""
    workspace = _workspace(context, project)
    ids = _docker(context, 'ps', '--no-trunc', '-q').splitlines()
    if not 0 < len(ids) <= 64 or not all(re.fullmatch(_ID, value) for value in ids):
        raise ValueError('Unqualified direct ingress inventory.')
    rows = json.loads(_docker(context, 'inspect', '--type', 'container', *ids))
    if sorted(row['Id'] for row in rows) != sorted(ids):
        raise ValueError('Direct ingress inventory changed.')
    owners = [row for row in rows if any(
        item.get('HostPort') == '5443' for entries in (row['HostConfig'].get('PortBindings') or {}).values()
        for item in entries or []
    )]
    if len(owners) != 1:
        raise ValueError('Exact canonical direct ingress owner unavailable.')
    owner = owners[0]
    if (owner['Id'] != workspace or owner['State']['Running'] is not True or owner['State']['Paused'] is not False
            or owner['HostConfig']['ReadonlyRootfs'] is not True or owner['HostConfig']['Privileged'] is not False
            or owner['HostConfig']['PortBindings'] != {'5000/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '5443'}]}
            or owner['Config']['User'] != '1000:1000' or not re.fullmatch(r'sha256:[a-f0-9]{64}', owner['Image'])):
        raise ValueError('Canonical immutable workspace ingress differs.')
    return workspace, owner['Image']


@contextmanager
def publisher_switch_ingress_lease(directory: Path, *, context: str, project: str, candidate: str,
                                   workspace_switch_committed: Callable[[], bool]) -> Iterator[None]:
    """Retire the normal relay once; a signed successor retains the same direct port."""
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', candidate):
        raise ValueError('Exact publisher successor image required.')
    if _read_ready(directory) is not None or _busy(directory / 'instance.lock'):
        with exclusive_ingress_lease(directory, workspace_switch_committed=workspace_switch_committed):
            yield
        return
    with ExitStack() as locks:
        for name in ('review.lock', 'normal.lock', 'instance.lock'):
            if not locks.enter_context(_lock(directory / name)):
                raise ValueError('Canonical publisher ingress lock is busy.')
        if os.path.lexists(directory / 'ready.json'):
            raise ValueError('Original relay has not retired.')
        predecessor = _direct_publisher_workspace(context, project)
        if predecessor[1] == candidate:
            raise ValueError('Publisher successor is already active.')
        try:
            # The private installer still validates the signed transition receipt,
            # exact candidate, preserved predecessor and native lifecycle locks.
            yield
        finally:
            observed = _direct_publisher_workspace(context, project)
            if os.path.lexists(directory / 'ready.json') or (
                workspace_switch_committed() and (observed[0] == predecessor[0] or observed[1] != candidate)
            ) or (not workspace_switch_committed() and observed != predecessor):
                raise ValueError('Signed publisher successor ingress outcome is unconfirmed.')


def ensure_editor_ingress(*, context: str, project: str, root: Path) -> None:
    workspace = _workspace(context, project)
    directory = ingress_state_directory(project)
    expected = {'context': context, 'project': project, 'workspace': workspace, 'source': _source_digest()}
    deadline = monotonic() + 15
    child = None
    while monotonic() < deadline:
        if _busy(directory / 'review.lock'):
            raise ValueError('Protected review owns canonical ingress; wait for its cleanup.')
        if _busy(directory / 'instance.lock'):
            if _read_ready(directory) == expected and _busy(directory / 'normal.lock'):
                return
        elif child is None:
            (directory / 'ready.json').unlink(missing_ok=True)
            flags = (
                {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
                if os.name == 'nt' else {'start_new_session': True}
            )
            child = subprocess.Popen(
                [sys.executable, '-B', '-m', 'scripts.devcontainer.inventory_editor_ingress_owner',
                 context, project, workspace], cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, **flags,
            )
        elif child.poll() is not None:
            break
        sleep(0.2)
    raise RuntimeError('Canonical ingress unavailable; release any old VS Code 5443 forward once and reopen.')


if __name__ == '__main__':
    if len(sys.argv) != 4:
        raise SystemExit(2)
    context, project, workspace = sys.argv[1:]
    try:
        serve_editor_ingress(context, project, workspace, ingress_state_directory(project))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise SystemExit(2) from None
