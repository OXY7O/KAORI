"""One-launch prewarmed observers; no evidence or signing before activation."""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.bootstrap.result_transaction_operator import LaunchIdentity, _valid_launch
from scripts.devcontainer.worker_result_key_client import qualify_guarded_role
from scripts.devcontainer.worker_result_observer import observer_job, observer_ready
from scripts.devcontainer.worker_result_process import ResultPipe
from scripts.devcontainer.worker_result_role_client import _docker
from scripts.devcontainer.worker_result_transaction_transport import OwnerTransportBinding


def _deny() -> ValueError:
    return ValueError('Protected one-shot result observer refused')


_PURPOSES = ('activation', 'cessation')


class PrewarmedResultObservers:
    """Two fixed, independent one-shot observer processes; never cold fallback."""

    def __init__(
        self,
        binding: OwnerTransportBinding,
        launch: LaunchIdentity,
        *,
        broker_pin: str,
        gate_image: str,
        current: Callable[[], bool],
    ):
        if not _valid_launch(launch):
            raise _deny()
        self.binding, self.launch, self.current = binding, launch, current
        self.broker_pin, self.gate_image = broker_pin, gate_image
        self.nonces = {purpose: secrets.token_hex(32) for purpose in _PURPOSES}
        if len(set(self.nonces.values()) | {launch.launch_nonce}) != 3:
            raise _deny()
        self.ids: dict[str, str] = {}
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.clients: dict[str, subprocess.Popen[bytes]] = {}
        self.used: set[str] = set()
        self.closed = False

    def command(self, purpose: str) -> list[str]:
        if purpose not in _PURPOSES:
            raise _deny()
        b = self.binding
        args = observer_job(
            project=b.project,
            cluster=b.cluster,
            source=b.source,
            image=b.image,
            checkout=b.checkout,
            connection_id=b.connection_id,
            broker_pin=self.broker_pin,
            gate_image=self.gate_image,
            nonce=self.nonces[purpose],
        )
        index = args.index(b.image)
        tail = args[index:]
        args = args[:index]
        args[0] = 'create'
        args.remove('--rm')
        args += [
            '--no-healthcheck',
            '--pids-limit',
            '64',
            '--ipc',
            'none',
            '--label',
            'kaori.result.observer-role=' + purpose,
            '--label',
            'kaori.result.launch-nonce=' + self.launch.launch_nonce,
        ]
        return [
            *args,
            *tail,
            '--prewarm',
            purpose,
            self.launch.task_id,
            self.launch.launch_nonce,
            self.launch.container_id,
        ]

    def prepare(self) -> None:
        if (
            self.closed
            or self.ids
            or not self.current()
            or _docker(
                'ps',
                '-aq',
                '--no-trunc',
                '--filter',
                'label=kaori.result.launch-nonce=' + self.launch.launch_nonce,
                '--filter',
                'label=kaori.result.observer-role',
            )
        ):
            raise _deny()
        try:
            image = self.binding.image
            images = json.loads(_docker('image', 'inspect', image))
            if len(images) != 1 or images[0]['Id'] != image:
                raise _deny()
            env = tuple(images[0]['Config']['Env'])
            for purpose in _PURPOSES:
                args = self.command(purpose)
                cid = _docker(*args)
                if re.fullmatch(r'[a-f0-9]{64}', cid) is None:
                    raise _deny()
                self.ids[purpose] = cid
                rows = json.loads(_docker('inspect', '--type', 'container', cid))
                if len(rows) != 1 or not qualify_guarded_role(
                    cid, args, self.launch, purpose, image, env, rows[0], observer=True
                ):
                    raise _deny()
            deadline = datetime.now(UTC) + timedelta(seconds=60)
            for purpose, cid in self.ids.items():
                self.processes[purpose] = subprocess.Popen(
                    ['docker', 'start', '-ai', cid],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
            for purpose, proc in self.processes.items():
                pipe = ResultPipe(proc)
                if pipe.receive(deadline) != observer_ready(purpose, self.launch, self.nonces[purpose]):
                    raise _deny()
                assert proc.stdin is not None and proc.stdout is not None
                os.set_blocking(proc.stdin.fileno(), True)
                os.set_blocking(proc.stdout.fileno(), True)
                self.clients[purpose] = proc
            if not self.current():
                raise _deny()
        except Exception:
            self.close()
            raise

    def call(self, purpose: str, packet: bytes, deadline: datetime) -> bytes:
        remaining = (deadline - datetime.now(UTC)).total_seconds()
        if (
            self.closed
            or set(self.clients) != set(_PURPOSES)
            or purpose not in self.clients
            or purpose in self.used
            or not self.current()
            or not 0 < remaining <= 60
            or not 0 < len(packet) <= 262144
        ):
            raise _deny()
        self.used.add(purpose)
        proc = self.clients[purpose]
        output, _ = proc.communicate(packet, timeout=remaining)
        if proc.returncode != 0 or not 0 < len(output) <= 65536 or datetime.now(UTC) >= deadline or not self.current():
            raise _deny()
        return output

    def close(self) -> bool:
        if self.closed:
            return False
        self.closed = True
        verified = True
        for purpose, cid in self.ids.items():
            try:
                rows = json.loads(_docker('inspect', '--type', 'container', cid))
                if len(rows) != 1 or rows[0]['Id'] != cid:
                    raise _deny()
                labels = rows[0]['Config']['Labels']
                if (labels.get('kaori.result.launch-nonce'), labels.get('kaori.result.observer-role')) != (
                    self.launch.launch_nonce,
                    purpose,
                ):
                    raise _deny()
                if _docker('rm', '-f', cid) != cid or _docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + cid):
                    raise _deny()
            except Exception:
                verified = False
        for proc in self.processes.values():
            try:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
            except (OSError, subprocess.SubprocessError):
                verified = False
        return verified
