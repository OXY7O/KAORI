"""Bounded fresh Debug scope observations over the owner's private exec pipe.

No login, role proof, token or authority. The canonical workspace remains the
only source of nonsecret Debug selectors. Every challenge runs the complete
scope reader anew. A broken or stale pipe is retired, never retried.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
from datetime import UTC, datetime, timedelta
from threading import Lock

from scripts.devcontainer.worker_result_process import ResultPipe


def scope_probe_script(source: str) -> str:
    # Only the deployment-owned fixed source is embedded by the caller.
    return r"""
import contextlib,io,json,re,signal,sys
signal.alarm(420)
compiled=compile(SOURCE,"<debug-scope>","exec")
while True:
 raw=sys.stdin.buffer.readline(1025)
 if not raw: break
 if len(raw)>1024 or not raw.endswith(b"\n"): raise SystemExit(1)
 frame=json.loads(raw)
 if set(frame)!={"nonce"} or type(frame["nonce"]) is not str or re.fullmatch(r"[a-f0-9]{64}",frame["nonce"]) is None: raise SystemExit(1)
 if json.dumps(frame,sort_keys=True,separators=(",",":")).encode("ascii")+b"\n"!=raw: raise SystemExit(1)
 with contextlib.redirect_stdout(io.StringIO()) as output:
  exec(compiled,{})
 result=json.loads(output.getvalue())
 if type(result) is not dict or len(output.getvalue())>1024: raise SystemExit(1)
 print(json.dumps({"nonce":frame["nonce"],"scope":result},sort_keys=True,separators=(",",":")),flush=True)
""".replace('SOURCE', repr(source), 1)


def _deny() -> ValueError:
    return ValueError('Protected Debug scope probe refused')


class DebugScopeProbe:
    """Single fresh challenge per read; serialized and fail closed."""

    def __init__(self, process: subprocess.Popen[bytes]):
        self._process = process
        self._pipe = ResultPipe(process)
        self._lock = Lock()
        self._failed = False
        self._closed = False

    def read(self) -> dict[str, str]:
        with self._lock:
            if self._closed or self._failed or self._process.poll() is not None:
                self._failed = True
                raise _deny()
            nonce = secrets.token_hex(32)
            deadline = datetime.now(UTC) + timedelta(seconds=12)
            try:
                self._pipe.send({'nonce': nonce}, deadline)
                result = self._pipe.receive(deadline)
                if (
                    set(result) != {'nonce', 'scope'}
                    or result['nonce'] != nonce
                    or type(result['scope']) is not dict
                    or any(type(k) is not str or type(v) is not str for k, v in result['scope'].items())
                    or len(json.dumps(result['scope'], sort_keys=True, separators=(',', ':')).encode('ascii')) + 1
                    > 1024
                ):
                    raise _deny()
                return result['scope']
            except Exception:
                self._failed = True
                raise _deny() from None

    def close(self) -> bool:
        with self._lock:
            if self._closed:
                return False
            self._closed = True
            try:
                clean = self._pipe.finish(datetime.now(UTC) + timedelta(seconds=5))
            except Exception:
                clean = False
            if not clean and self._process.poll() is None:
                if self._process.stdin is not None and not self._process.stdin.closed:
                    self._process.stdin.close()
                try:
                    self._process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=5)
            if self._process.stdin is not None and not self._process.stdin.closed:
                self._process.stdin.close()
            if self._process.stdout is not None:
                self._process.stdout.close()
            return clean and not self._failed


def open_debug_scope_probe(workspace: str, source: str) -> DebugScopeProbe:
    if re.fullmatch(r'[a-f0-9]{64}', workspace) is None:
        raise _deny()
    process = subprocess.Popen(
        ['docker', 'exec', '-i', '-u', 'vscode', workspace, 'python', '-B', '-c', scope_probe_script(source)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    try:
        return DebugScopeProbe(process)
    except BaseException:
        if process.stdin is not None:
            process.stdin.close()
        if process.stdout is not None:
            process.stdout.close()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        raise
