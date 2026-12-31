"""Native-side consumer for the protected fresh wizard, not an activation entrypoint.

The caller must supply independent live phase admission, authenticated host
proof validation and the exact public request announcement. The native caller
retains initialization and root retirement authority; this module issues neither.
No retry or terminal fallback is available once this consumer is selected.
"""
from __future__ import annotations

import base64
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer.fresh_installer_credential_sequence import CredentialSequence

_ROOT = Path(__file__).resolve().parents[2]


def _deny():
    return ValueError('Protected native installer consumer refused; preserve target and independent custody.')


def _wipe(value):
    if type(value) is bytearray:
        value[:] = b'\0' * len(value)


class NativeCredentialConsumer:
    def __init__(self, folder, project, source, session_nonce, cluster, *, verify_server, qualify, announce):
        if (
            not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project)
            or not re.fullmatch(r'[a-f0-9]{40}', source)
            or not re.fullmatch(r'[a-f0-9]{32}', session_nonce)
            or str(UUID(cluster)) != cluster
            or not all(callable(callback) for callback in (verify_server, qualify, announce))
        ):
            raise _deny()
        self._folder = Path(folder)
        self._sequence = CredentialSequence(project, source, session_nonce)
        self._cluster = cluster
        self._verify_server = verify_server
        self._qualify = qualify
        self._announce = announce
        self._failed = False

    @property
    def complete_all(self):
        return not self._failed and self._sequence.complete_all

    @contextmanager
    def _phase(self, phase):
        try:
            index = self._sequence.index
            if self._failed or index >= len(native.STEPS) or native.STEPS[index][0] != phase:
                raise _deny()
            self._qualify(phase)
            yield
        except BaseException:
            self._failed = True
            raise _deny() from None

    def _request(self, phase):
        self._qualify(phase)
        request = self._sequence.begin(phase)
        self._announce(request)
        return request

    def _get(self, phase):
        request = self._request(phase)
        value = native.native_input(self._folder, request, verify_server=self._verify_server)
        try:
            self._qualify(phase)
            if type(value) is not bytearray or not value or b'\n' in value or b'\r' in value or b'\0' in value:
                raise _deny()
            self._sequence.complete(request)
            return value
        except BaseException:
            _wipe(value)
            raise

    def _run(self, phase, arguments, frame):
        self._qualify(phase)
        command = ['bash', str(_ROOT / 'scripts/devcontainer/fresh-compose.sh'),
                   self._sequence.project, *arguments, self._cluster]
        result = subprocess.run(
            command, input=frame, pass_fds=(8, 9), shell=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=False,
        )
        if result.returncode != 0:
            raise _deny()

    def deliver_initial_shares(self, shares):
        phase = 'initial-custody'
        with self._phase(phase):
            if type(shares) is not tuple or len(shares) != 5:
                raise _deny()
            if any(type(share) is not bytearray for share in shares):
                raise _deny()
            decoded = {base64.b64decode(share, validate=True) for share in shares}
            if len(decoded) != 5 or any(not 16 <= len(share) <= 33 for share in decoded):
                raise _deny()
            for share in shares:
                request = self._request(phase)
                if native.native_deliver(self._folder, request, share, verify_server=self._verify_server) is not True:
                    raise _deny()
                self._qualify(phase)
                self._sequence.complete(request)

    def administrator(self):
        phase = 'administrator'
        with self._phase(phase):
            value = self._get(phase)
            try:
                value.extend(b'\n')
                self._run(phase, ['native-admin-bootstrap'], value)
            finally:
                _wipe(value)

    def enroll_recovery(self, root):
        phase = 'recovery-enrollment'
        with self._phase(phase):
            if type(root) is not bytearray or re.fullmatch(rb'[!-~]{1,4096}', root) is None:
                raise _deny()
            password = self._get(phase)
            frame = bytearray()
            try:
                if re.fullmatch(rb'[!-~]{32,64}', password) is None or password == root:
                    raise _deny()
                for value in (self._sequence.project.encode(), root, password, password):
                    frame.extend(value)
                    frame.extend(b'\n')
                self._run(phase, ['local-recovery-bootstrap', 'enroll-installer-stdin'], frame)
            finally:
                _wipe(password)
                _wipe(frame)

    def prove_recovery(self, phase):
        if phase not in {'pre-retirement-proof', 'post-retirement-proof'}:
            self._failed = True
            raise _deny()
        with self._phase(phase):
            frame = bytearray()
            try:
                for value in (self._sequence.project, self._cluster):
                    frame.extend(value.encode() + b'\n')
                for _ in range(4):
                    value = self._get(phase)
                    try:
                        frame.extend(value)
                        frame.extend(b'\n')
                    finally:
                        _wipe(value)
                self._run(phase, ['local-recovery-bootstrap', 'verify-install-recovery-stdin'], frame)
            finally:
                _wipe(frame)
