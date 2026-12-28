"""Host-only lifecycle of four fixed prepared combined operation roles.

Source adapter, not registered to an installed deployment or public API.
All container identities are independently inspected, no cold fallback or
retry; unknown names or drift remain for reconciliation. The prewarm and
transport deadlines do not provide or lengthen any attempt authority.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import asdict
from datetime import UTC, datetime

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_lifecycle import valid_reservation
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_combined_technical_key_delivery import (
    CombinedKeyContext,
    CombinedReceiptPreparationContext,
    _deadline,
    _receipt_deadline,
)
from scripts.devcontainer.worker_combined_technical_key_transport import (
    MAX_FRAME,
    collect_current_key_owner_reply,
    prewarmed_ready,
    role_finished,
    run_prepared_key_pair,
    run_prepared_split_key_pair,
)
from scripts.devcontainer.worker_combined_technical_owner_session_client import (
    CombinedOwnerRoleClient,
    PreparedCombinedOwnerExchange,
)
from scripts.devcontainer.worker_combined_technical_prepared_launch import prepared_role_args, qualify_prepared_role
from scripts.devcontainer.worker_result_process import ResultPipe

ORDER = ('owner', 'reviewer', 'key-reviewer', 'measurement-custody')


def _deny():
    return ValueError('Protected prepared combined role group refused; preserve unknown state')


def _docker(*args):
    return subprocess.check_output(['docker', *args], text=True, timeout=20, stderr=subprocess.DEVNULL).strip()


def _attach(identifier):
    return subprocess.Popen(
        ['docker', 'start', '--attach', '--interactive', identifier],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )


class _FramedKeyPipe:
    def __init__(self, pipe, deadline):
        self.pipe, self.deadline = pipe, deadline

    def readline(self, maximum):
        wire = canonical_statement(self.pipe.receive(self.deadline)) + b'\n'
        if len(wire) > maximum:
            raise _deny()
        return wire

    def write(self, value):
        raw = bytes(value)
        if not raw.endswith(b'\n') or canonical_statement(json.loads(raw)) + b'\n' != raw:
            raise _deny()
        self.pipe.send(json.loads(raw), self.deadline)
        return len(raw)

    def flush(self):
        pass


class PreparedCombinedRoleGroup:
    roles = ORDER
    nonce_label = 'kaori.combined.launch-nonce'

    def __init__(
        self,
        bound,
        reservation,
        request_fingerprint,
        *,
        docker=_docker,
        attach=_attach,
        clock=lambda: datetime.now(UTC),
        readback_factory=None,
        split_receipt=False,
    ):
        if type(bound) is not BoundLedger or not valid_reservation(reservation) or not _digest(request_fingerprint):
            raise _deny()
        if type(split_receipt) is not bool:
            raise _deny()
        self.split_receipt = split_receipt
        self.bound, self.reservation, self.request_fingerprint = bound, reservation, request_fingerprint
        self.docker, self.attach, self.clock = docker, attach, clock
        self.ids = {}
        self.processes = {}
        self.clients = {}
        self.key_pipes = {}
        self.image_env = None
        self.created = self.started = self.attempted = self.failed = self.closed = False
        self.key_used = self.key_finished = False
        self.owner_exchange = None
        self.exchange_deadline = None
        self.cleanup_refusals = {}
        self.request_attempted = False
        self.request_bound = False
        self.readback_factory = readback_factory
        self.native_readback = None

    def _remaining(self, deadline):
        seconds = (deadline - self.clock()).total_seconds()
        if not 0 < seconds <= 90:
            raise _deny()

    def _list(self):
        result = self.docker(
            'ps',
            '--all',
            '--quiet',
            '--no-trunc',
            '--filter',
            'label=' + self.nonce_label + '=' + self.reservation.nonce,
        )
        ids = result.splitlines() if result else []
        if any(not _digest(x) for x in ids) or len(set(ids)) != len(ids):
            raise _deny()
        return set(ids)

    def _rows(self, identifiers):
        if not identifiers:
            return {}
        rows = json.loads(self.docker('inspect', '--type', 'container', *identifiers))
        if type(rows) is not list or len(rows) != len(identifiers):
            raise _deny()
        by_id = {row['Id']: row for row in rows}
        if set(by_id) != set(identifiers):
            raise _deny()
        return by_id

    def _role_args(self, role):
        return prepared_role_args(
            self.bound, self.reservation, self.request_fingerprint, role, split_receipt=self.split_receipt
        )

    def _qualified(self, role, row, phase):
        return qualify_prepared_role(
            self.bound,
            self.reservation,
            self.request_fingerprint,
            role,
            self.ids[role],
            self.image_env,
            row,
            phase=phase,
            split_receipt=self.split_receipt,
        )

    def _check(self, phase):
        self.bound.require_current()
        if phase == 'running' and self.native_readback is not None:
            rows = self.native_readback.snapshot(tuple(self.ids.values()))
        else:
            if self._list() != set(self.ids.values()):
                raise _deny()
            rows = self._rows(tuple(self.ids.values()))
        if not all(self._qualified(role, rows[ident], phase) for role, ident in self.ids.items()):
            raise _deny()

    def create(self, deadline):
        if self.attempted or self.closed:
            raise _deny()
        self.attempted = True
        try:
            self._remaining(deadline)
            self.bound.require_current()
            if self._list():
                raise _deny()
            rows = json.loads(self.docker('image', 'inspect', self.bound.image))
            if len(rows) != 1 or rows[0]['Id'] != self.bound.image or type(rows[0]['Config']['Env']) is not list:
                raise _deny()
            self.image_env = tuple(rows[0]['Config']['Env'])
            for role in self.roles:
                self._remaining(deadline)
                self.bound.require_current()
                if self._list() != set(self.ids.values()):
                    raise _deny()
                args = self._role_args(role)
                identifier = self.docker(*args)
                if not _digest(identifier) or identifier in self.ids.values():
                    raise _deny()
                self.ids[role] = identifier
                self._check('created')
            self._remaining(deadline)
            self.created = True
        except Exception:
            self.failed = True
            raise _deny() from None

    def binding_current(self):
        if not self.started or self.failed or self.closed:
            return False
        try:
            self._check('running')
            return True
        except Exception:
            self.failed = True
            return False

    def start(self, deadline):
        if not self.created or self.started or self.failed or self.closed:
            raise _deny()
        try:
            self._check('created')
            for role in self.roles:
                self._remaining(deadline)
                self.bound.require_current()
                identifier = self.ids[role]
                row = self._rows((identifier,))[identifier]
                if not self._qualified(role, row, 'created'):
                    raise _deny()
                process = self.attach(identifier)
                self.processes[role] = process
                if role in ('owner', 'reviewer'):
                    self.clients[role] = CombinedOwnerRoleClient(
                        process, self.reservation, self.request_fingerprint, role, split_receipt=self.split_receipt
                    )
                else:
                    self.key_pipes[role] = ResultPipe(process, frame_max=MAX_FRAME)
            for role in self.roles:
                self._remaining(deadline)
                if role in self.clients:
                    self.clients[role].ready(deadline)
                else:
                    expected = prewarmed_ready(
                        self.reservation,
                        'reviewer' if role == 'key-reviewer' else role,
                        split_receipt=self.split_receipt,
                    )
                    if self.key_pipes[role].receive(deadline) != json.loads(expected):
                        raise _deny()
            self._check('running')
            if self.readback_factory is not None:
                # CLI launch/inspection remains the initial independent
                # qualification. Cross-check the direct readback on the
                # same exact generation before any fresh authority.
                if self.roles != ORDER or self.nonce_label != 'kaori.combined.launch-nonce':
                    raise _deny()
                self.native_readback = self.readback_factory(self.docker, self.reservation.nonce)
                self._check('running')
            self._remaining(deadline)
            self.started = True
            self.owner_exchange = PreparedCombinedOwnerExchange(
                self.clients['reviewer'],
                self.clients['owner'],
                binding_current=self.binding_current,
                clock=self.clock,
                deadline_limit=lambda: self.exchange_deadline,
            )
        except Exception:
            self.failed = True
            raise _deny() from None

    def bind_request(self, scope, deadline):
        if (
            not self.binding_current()
            or self.owner_exchange is None
            or self.request_attempted
            or scope != {'request_fingerprint': self.request_fingerprint}
        ):
            return None
        try:
            self.request_attempted = True
            self._remaining(deadline)
            self.exchange_deadline = deadline
            value = self.owner_exchange.bind_request(self.bound, scope, deadline)
            if value is None:
                raise _deny()
            self.request_bound = True
            return value
        except Exception:
            self.failed = True
            return None
        finally:
            self.exchange_deadline = None

    def exchange(self, operation, raw, timeout, nonce):
        if self.owner_exchange is None or self.failed or self.closed:
            raise _deny()
        try:
            return self.owner_exchange.exchange(operation, raw, timeout, nonce)
        except Exception:
            self.failed = True
            raise

    def result_key(self, p, pins, roots, context, *, read_pins):
        if self.split_receipt or type(context) is not CombinedKeyContext:
            return None
        return self._result_key(p, pins, roots, context, read_pins=read_pins)

    def result_receipt(self, p, pins, roots, context, *, read_pins):
        if not self.split_receipt or type(context) is not CombinedReceiptPreparationContext:
            return None
        return self._result_key(p, pins, roots, context, read_pins=read_pins)

    def _result_key(self, p, pins, roots, context, *, read_pins):
        if (
            self.key_used
            or not self.binding_current()
            or self.owner_exchange is None
            or context.mounted.reservation != self.reservation
        ):
            return None
        self.key_used = True
        try:
            deadline = _receipt_deadline(context) if self.split_receipt else _deadline(context)
            self._remaining(deadline)
            self.exchange_deadline = deadline
            reviewer = _FramedKeyPipe(self.key_pipes['key-reviewer'], deadline)
            custody = _FramedKeyPipe(self.key_pipes['measurement-custody'], deadline)

            def review(raw):
                reviewer.write(raw + b'\n')
                return reviewer.readline(MAX_FRAME + 2)[:-1]

            pair = run_prepared_split_key_pair if self.split_receipt else run_prepared_key_pair
            value = pair(
                p,
                pins,
                roots,
                context,
                reviewer_exchange=review,
                custody_reader=custody,
                custody_writer=custody,
                read_owner=lambda: collect_current_key_owner_reply(
                    self.bound, context, read_pins=read_pins, clock=self.clock, exchange=self.exchange
                ),
                binding_current=self.binding_current,
                clock=self.clock,
            )
            if value is None:
                raise _deny()
            self.key_finished = True
            return value
        except Exception:
            self.failed = True
            return None
        finally:
            self.exchange_deadline = None

    def _finish_running(self, role, deadline):
        if role in self.clients and not self.failed:
            self.clients[role].finish(deadline)
        elif role in self.key_pipes and (not self.key_used or self.key_finished) and not self.failed:
            pipe = self.key_pipes[role]
            pipe.send({'finish': asdict(self.reservation)}, deadline)
            expected = role_finished(
                self.reservation, 'reviewer' if role == 'key-reviewer' else role, split_receipt=self.split_receipt
            )
            if pipe.receive(deadline) != json.loads(expected) or not pipe.finish(deadline):
                raise _deny()

    def close(self, deadline):
        # Always reconcile exact known IDs independently. Do not stop a role
        # with drift; never delete by labels alone or retry a lost create.
        if self.closed:
            return False
        self.closed = True
        success = True
        for role in reversed(self.roles):
            identifier = self.ids.get(role)
            if identifier is None:
                continue
            stage = 'initial-inspect'
            try:
                self._remaining(deadline)
                row = self._rows((identifier,))[identifier]
                phase = row['State']['Status']
                if phase not in ('created', 'running', 'exited') or not self._qualified(role, row, phase):
                    raise _deny()
                if phase == 'running':
                    stage = 'terminal-handshake'
                    try:
                        self._finish_running(role, deadline)
                    except Exception:
                        # A failed terminal handshake never authorizes
                        # further calls. Reconcile the exact managed role.
                        self.cleanup_refusals[role] = stage
                    stage = 'post-handshake-inspect'
                    row = self._rows((identifier,))[identifier]
                    if row['State']['Status'] == 'running':
                        stage = 'stop'
                        if not self._qualified(role, row, 'running'):
                            raise _deny()
                        # Stop once. A transport error cannot establish
                        # absence; an exact daemon wait/readback may reconcile
                        # the known container without a second stop.
                        try:
                            self.docker('stop', '--time', '0', identifier)
                        except Exception:
                            pass
                        stage = 'stop-readback'
                        self._remaining(deadline)
                        exit_code = self.docker('wait', identifier)
                        row = self._rows((identifier,))[identifier]
                        if not exit_code.isdecimal() or int(exit_code) != row['State']['ExitCode']:
                            raise _deny()
                    phase = row['State']['Status']
                stage = 'removal-inspect'
                if phase not in ('created', 'exited') or not self._qualified(role, row, phase):
                    raise _deny()
                stage = 'remove'
                if self.docker('rm', identifier) != identifier:
                    raise _deny()
                stage = 'attach-reap'
                process = self.processes.get(role)
                if process is not None:
                    process.wait(timeout=max(0.1, min(2, (deadline - self.clock()).total_seconds())))
            except Exception:
                self.cleanup_refusals[role] = stage
                success = False
        try:
            return success and not self._list()
        except Exception:
            return False
