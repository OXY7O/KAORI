"""Prewarm exactly the existing fixed measurement and paired receipt producers.

One launch, eight fixed isolated processes, no general dispatch. Public
registry verification remains separate and finishes before prewarm. No role
gets a new mount/capability or a signing/publishing input before readiness.
The original signed observation/measurement deadline remains authoritative.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict

from app.bootstrap.result_transaction_operator import LaunchIdentity, _valid_launch
from scripts.devcontainer.worker_result_identity import (
    RELEASE_FILES,
    identity_volume_name,
    public_release_hashes,
    read_identity_volume,
)
from scripts.devcontainer.worker_result_key_client import _PRODUCER_ROLES, qualify_guarded_role
from scripts.devcontainer.worker_result_process import ResultPipe
from scripts.devcontainer.worker_result_role_client import _docker
from scripts.devcontainer.worker_result_transaction_transport import OwnerTransportBinding

_MEASURE = ('measurement-observer', 'measurement-reviewer', 'measurement-custody', 'measurement-writer')
_DECISION = ('decision-reviewer', 'decision-admission', 'decision-transition', 'decision-writer')
_MAX_INPUT = 8 * 1024 * 1024
_MAX_OUTPUT = 2 * 1024 * 1024


def _deny() -> ValueError:
    return ValueError('Protected one-shot evidence producer refused')


class ProducerScope(TypedDict):
    project: str
    cluster: str
    source: str
    image: str
    checkout: str
    connection_id: int


def producer_commands(
    binding: OwnerTransportBinding,
    launch: LaunchIdentity,
    observer_nonce: str,
    statement_nonce: str,
    delivery_nonce: str,
) -> dict[str, list[str]]:
    from scripts.devcontainer.runtime_decision_launcher import decision_job
    from scripts.devcontainer.worker_evidence_launcher import producer_job

    if (
        not _valid_launch(launch)
        or len({observer_nonce, statement_nonce, delivery_nonce, launch.launch_nonce}) != 4
        or any(re.fullmatch(r'[a-f0-9]{64}', n) is None for n in (observer_nonce, statement_nonce, delivery_nonce))
    ):
        raise _deny()
    base = ProducerScope(
        project=binding.project,
        cluster=binding.cluster,
        source=binding.source,
        image=binding.image,
        checkout=binding.checkout,
        connection_id=binding.connection_id,
    )
    commands = {}
    for role in (*_MEASURE, *_DECISION):
        if role in _MEASURE:
            nonce = (
                observer_nonce
                if role == 'measurement-observer'
                else delivery_nonce
                if role == 'measurement-writer'
                else statement_nonce
            )
            args = producer_job(**base, role=role, nonce=nonce, tools=None)
            # The two public pin files were independently staged and hashed in
            # the attempt-owned public volume before worker creation. Never
            # accept a Desktop-generated opaque file-bind alias.
            replace_volume = identity_volume_name(binding.project, launch.launch_nonce)
            for file in RELEASE_FILES:
                target = '/workspace/kaori/.devcontainer/' + file
                indices = [
                    i
                    for i, value in enumerate(args)
                    if value.startswith('type=bind,') and 'target=' + target + ',' in value
                ]
                if len(indices) != 1:
                    raise _deny()
                args[indices[0]] = (
                    f'type=volume,source={replace_volume},target={target},volume-subpath={file},volume-nocopy,readonly'
                )

        else:
            args = decision_job(**base, role=role.removeprefix('decision-'))
        index = args.index(binding.image)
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
            'kaori.result.producer-role=' + role,
            '--label',
            'kaori.result.launch-nonce=' + launch.launch_nonce,
        ]
        commands[role] = [*args, *tail, '--prewarm', launch.launch_nonce]
    return commands


class FixedProducerPool:
    """No new authority, no second input, no cold fallback after readiness."""

    def __init__(
        self,
        binding: OwnerTransportBinding,
        launch: LaunchIdentity,
        observer_nonce: str,
        statement_nonce: str,
        delivery_nonce: str,
        *,
        current: Callable[[], bool],
    ):
        self.binding, self.launch, self.current = binding, launch, current
        self.nonces = {
            'measurement-observer': observer_nonce,
            'measurement-reviewer': statement_nonce,
            'measurement-custody': statement_nonce,
            'measurement-writer': delivery_nonce,
        }
        self.commands = producer_commands(binding, launch, observer_nonce, statement_nonce, delivery_nonce)
        self.ids: dict[str, str] = {}
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.ready: set[str] = set()
        self.used: set[str] = set()
        self.closed = False

    def prepare(self) -> None:
        from scripts.devcontainer.preflight_refusal_stage import RefusalStage, report_refusal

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
                'label=kaori.result.producer-role',
            )
        ):
            raise _deny()
        rows = json.loads(_docker('image', 'inspect', self.binding.image))
        if len(rows) != 1 or rows[0]['Id'] != self.binding.image:
            raise _deny()
        env = tuple(rows[0]['Config']['Env'])
        read_identity_volume(self.binding.project, self.launch.launch_nonce)
        release_hashes = public_release_hashes(Path('/workspace/kaori'))
        stage = RefusalStage.PRODUCER_POOL_CREATE
        try:
            for role, args in self.commands.items():
                stage = RefusalStage.PRODUCER_POOL_CREATE
                cid = _docker(*args)
                if re.fullmatch(r'[a-f0-9]{64}', cid) is None:
                    raise _deny()
                self.ids[role] = cid
                stage = RefusalStage.PRODUCER_POOL_INSPECT
                rows = json.loads(_docker('inspect', '--type', 'container', cid))
                if len(rows) != 1 or not qualify_guarded_role(
                    cid, args, self.launch, role, self.binding.image, env, rows[0], producer=True
                ):
                    raise _deny()
            stage = RefusalStage.PRODUCER_POOL_READY
            deadline = datetime.now(UTC) + timedelta(seconds=45)
            for role, cid in self.ids.items():
                self.processes[role] = subprocess.Popen(
                    ['docker', 'start', '-ai', cid],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
            for role, process in self.processes.items():
                pipe = ResultPipe(process)
                expected = {
                    'schema': 'kaori.automation.producer_ready.v1',
                    'role': role,
                    'project': self.binding.project,
                    'connection': self.binding.connection_id,
                    'nonce': self.nonces.get(role),
                    'launch': self.launch.launch_nonce,
                }
                if role in _MEASURE:
                    expected['release_hashes'] = release_hashes
                if pipe.receive(deadline) != expected:
                    raise _deny()
                # The one readiness frame precedes every input. Subsequent
                # raw receipt payload/guarded pipe remains the existing protocol.
                assert process.stdin is not None and process.stdout is not None
                os.set_blocking(process.stdin.fileno(), True)
                os.set_blocking(process.stdout.fileno(), True)
                self.ready.add(role)
            if not self.current():
                raise _deny()
        except Exception:
            report_refusal(stage)
            self.close()
            raise

    def _once(self, role: str, body: bytes, deadline: datetime) -> tuple[subprocess.Popen[bytes], float]:
        if (
            self.closed
            or set(self.ready) != _PRODUCER_ROLES
            or role not in self.ready
            or role in self.used
            or not self.current()
            or not 0 < len(body) <= _MAX_INPUT
        ):
            raise _deny()
        remaining = (deadline - datetime.now(UTC)).total_seconds()
        if not 0 < remaining <= 60:
            raise _deny()
        self.used.add(role)
        return self.processes[role], remaining

    def run(self, role: str, body: bytes, deadline: datetime) -> bytes:
        if role.endswith('-writer'):
            raise _deny()
        proc, remaining = self._once(role, body, deadline)
        out, _ = proc.communicate(body, timeout=remaining)
        if (
            proc.returncode != 0
            or not 0 < len(out) <= _MAX_OUTPUT
            or datetime.now(UTC) >= deadline
            or not self.current()
        ):
            raise _deny()
        return out

    def writer(self, role: str, body: bytes, refresh, deadline: datetime, *, success: bytes) -> None:
        from scripts.devcontainer.worker_evidence_launcher import guarded_writer_process

        if role not in ('measurement-writer', 'decision-writer'):
            raise _deny()
        proc, remaining = self._once(role, body, deadline)
        guarded_writer_process(proc, body, refresh, success=success, seconds=remaining)
        if datetime.now(UTC) >= deadline or not self.current():
            raise _deny()

    def close(self) -> bool:
        if self.closed:
            return False
        self.closed = True
        valid = True
        # EOF to all unused or failed roles before removal; exact writer owns
        # any withdrawal. Do not send another input to a failed producer.
        for process in self.processes.values():
            if process.poll() is None and process.stdin is not None and not process.stdin.closed:
                try:
                    process.stdin.close()
                except OSError:
                    valid = False

        def wait_eof(process):
            try:
                if process.poll() is None:
                    process.wait(timeout=5)
                return True
            except subprocess.TimeoutExpired:
                # Exact role removal still follows, including a refused child.
                return True
            except OSError:
                return False

        def qualified_ids():
            # A single daemon snapshot avoids contending independent read
            # requests against the same Docker Desktop daemon. Qualify every
            # full immutable ID and role before any removal.
            expected = {cid: role for role, cid in self.ids.items()}
            if (
                len(expected) != len(self.ids)
                or any(re.fullmatch(r'[a-f0-9]{64}', cid) is None for cid in expected)
                or not set(expected.values()) <= _PRODUCER_ROLES
            ):
                return (), False
            if not expected:
                return (), True
            try:
                rows = json.loads(_docker('inspect', '--type', 'container', *expected))
                if type(rows) is not list:
                    return (), False
                by_id = {}
                duplicate = set()
                for row in rows:
                    cid = row['Id']
                    if cid in by_id:
                        duplicate.add(cid)
                    by_id[cid] = row
                qualified = []
                for cid, role in expected.items():
                    if cid not in by_id or cid in duplicate:
                        continue
                    labels = by_id[cid]['Config']['Labels']
                    if (labels.get('kaori.result.launch-nonce'), labels.get('kaori.result.producer-role')) == (
                        self.launch.launch_nonce,
                        role,
                    ):
                        qualified.append(cid)
                return tuple(qualified), set(by_id) == set(expected) and len(qualified) == len(expected)
            except Exception:
                return (), False

        def remove_exact(cid):
            try:
                return _docker('rm', '-f', cid) == cid
            except Exception:
                return False

        def verify_absence():
            if not self.ids:
                return True
            try:
                # Check full IDs, not names or mutable labels.
                observed = _docker('ps', '-aq', '--no-trunc').splitlines()
                return all(re.fullmatch(r'[a-f0-9]{64}', cid) for cid in observed) and not (
                    set(self.ids.values()) & set(observed)
                )
            except Exception:
                return False

        def retire_attach(process):
            try:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                return True
            except (OSError, subprocess.SubprocessError):
                return False

        # Wait for EOF concurrently; qualify the exact set in one snapshot,
        # remove independently and verify every ID is absent in one final read.
        # All guards remain mandatory and a partial or uncertain result refuses.
        with ThreadPoolExecutor(max_workers=8) as pool:
            waited = tuple(pool.map(wait_eof, self.processes.values()))
        qualified, identity_valid = qualified_ids()
        with ThreadPoolExecutor(max_workers=4) as pool:
            removed = tuple(pool.map(remove_exact, qualified))
        absent = verify_absence()
        with ThreadPoolExecutor(max_workers=8) as pool:
            retired = tuple(pool.map(retire_attach, self.processes.values()))
        valid = valid and all(waited) and identity_valid and all(removed) and absent and all(retired)
        return valid
