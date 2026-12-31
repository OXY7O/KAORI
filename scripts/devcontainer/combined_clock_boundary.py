"""Bounded synchronous clock observation relay for one full-native attempt.

Only exact aliases and begin/end cross this private local socket. The action
blocks on independent owner acknowledgement before invoking the pinned remote
module, eliminating asynchronous Runner event timing assumptions.
"""

from __future__ import annotations

import json
import os
import re
import socket
import stat
import struct
from pathlib import Path
from threading import Event, Thread

from app.infrastructure_automation.source import AutomationPilotDenied


def _deny():
    return AutomationPilotDenied('Independent clock observation boundary refused')


class ClockBoundaryRelay:
    def __init__(self, root: Path, aliases: tuple[str, ...], acknowledge):
        if (
            not isinstance(root, Path)
            or root.resolve(strict=True) != root
            or root.stat().st_uid != os.geteuid()
            or stat.S_IMODE(root.stat().st_mode) != 0o700
            or type(aliases) is not tuple
            or len(aliases) != 3
            or any(
                type(alias) is not str or re.fullmatch(r'kaori-[1-9][0-9]{0,18}', alias) is None for alias in aliases
            )
            or len(set(aliases)) != 3
            or not callable(acknowledge)
        ):
            raise _deny()
        self.path = root / 'clock.sock'
        self.aliases = frozenset(aliases)
        self.acknowledge = acknowledge
        self._stop = Event()
        self._server = None
        self._thread = None
        self._active = None
        self._finished = set()
        self._failed = False

    def __enter__(self):
        if self._server is not None or self.path.exists():
            raise _deny()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server = server
        try:
            server.bind(str(self.path))
            self.path.chmod(0o600)
            server.listen(1)
            server.settimeout(0.1)
            self._thread = Thread(target=self._serve, daemon=True)
            self._thread.start()
            return self
        except Exception:
            server.close()
            self.path.unlink(missing_ok=True)
            raise _deny() from None

    def _serve(self):
        try:
            while not self._stop.is_set():
                try:
                    peer, _ = self._server.accept()
                except TimeoutError:
                    continue
                with peer:
                    peer.settimeout(4)
                    _, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != os.geteuid():
                        raise _deny()
                    with peer.makefile('rb') as reader:
                        raw = reader.readline(128)
                    frame = json.loads(raw)
                    if (
                        type(frame) is not dict
                        or set(frame) != {'alias', 'phase'}
                        or json.dumps(frame, sort_keys=True, separators=(',', ':')).encode('ascii') + b'\n' != raw
                        or frame['alias'] not in self.aliases
                    ):
                        raise _deny()
                    alias, phase = frame['alias'], frame['phase']
                    if phase == 'begin' and self._active is None and alias not in self._finished:
                        self._active = alias
                    elif phase == 'end' and self._active == alias:
                        self._active = None
                        self._finished.add(alias)
                    else:
                        raise _deny()
                    if self.acknowledge(alias, phase) is not True:
                        raise _deny()
                    peer.sendall(b'ok\n')
        except Exception:
            self._failed = True

    def __exit__(self, exc_type, exc, tb):
        self._stop.set()
        self._thread.join(timeout=5)
        self._server.close()
        self.path.unlink(missing_ok=True)
        if (
            self._thread.is_alive() or self._failed or self._active is not None or self._finished != self.aliases
        ) and exc_type is None:
            raise _deny()
        return False


def prepare_clock_action(root: Path) -> dict[str, str]:
    """Copy one fixed source-qualified Application action to caller private data."""
    if (
        not isinstance(root, Path)
        or root.resolve(strict=True) != root
        or root.stat().st_uid != os.geteuid()
        or stat.S_IMODE(root.stat().st_mode) != 0o700
    ):
        raise _deny()
    source = Path(__file__).parent / 'combined_clock_action' / 'kaori_technical_observations.py'
    if not source.is_file() or source.is_symlink():
        raise _deny()
    action = root / 'clock-action'
    action.mkdir(mode=0o700)
    target = action / source.name
    with target.open('xb') as output:
        target.chmod(0o600)
        output.write(source.read_bytes())
    return {
        'ANSIBLE_ACTION_PLUGINS': str(action),
        'KAORI_COMBINED_CLOCK_SOCKET': str(root / 'clock.sock'),
    }
