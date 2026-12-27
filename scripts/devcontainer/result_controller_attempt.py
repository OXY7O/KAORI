"""Deployment-owned pre-measurement result attempt orchestration (#5562).

This is an internal composition point, not a public route or registered live
launcher. The enclosing protected deployment owner must already have the
canonical lifecycle locks, exact admitted gate image/provider and installed
broker identity. This module cannot obtain or infer deployment admission.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from app.bootstrap.result_transaction_operator import LaunchIdentity, OwnerOutcome
from app.bootstrap.runtime_decision_operator import (
    DecisionProjection,
    decode_projection,
    encode_projection,
    valid_scope,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.result_controller_binding import ResultControllerBinding
from scripts.devcontainer.worker_authority_ledger_launcher import collect_current_ledger
from scripts.devcontainer.worker_result_connected import run_connected_attempt
from scripts.devcontainer.worker_result_key_client import PrewarmedResultKeys
from scripts.devcontainer.worker_result_launch import ResultWorkerLifecycle
from scripts.devcontainer.worker_result_network import ResultNetworkGate
from scripts.devcontainer.worker_result_role_client import PrewarmedLedger


def _deny() -> ValueError:
    return ValueError('Protected prepared result attempt refused')


class RefusalStage(StrEnum):
    CURRENT_BINDING = 'current-binding'
    FRESH_MEASUREMENT = 'fresh-measurement'
    PROJECTION_VALIDATION = 'projection-validation'
    PREDECESSOR_BIND = 'predecessor-bind'
    PRODUCER_POOL_PREPARE = 'producer-pool-prepare'
    PRODUCER_POOL_CREATE = 'producer-pool-create'
    PRODUCER_POOL_INSPECT = 'producer-pool-inspect'
    PRODUCER_POOL_READY = 'producer-pool-ready'
    PAIRED_OBSERVATION = 'paired-observation'
    OBSERVER_PROOF = 'observer-proof'
    LEDGER_REFRESH = 'ledger-refresh'
    MEASUREMENT_REVIEWER = 'measurement-reviewer'
    MEASUREMENT_CUSTODY = 'measurement-custody'
    MEASUREMENT_WRITER = 'measurement-writer'
    RUNTIME_DECISIONS = 'runtime-decisions'
    PROJECTION_READ = 'projection-read'
    PRODUCER_TEARDOWN = 'producer-teardown'
    CONNECTED_ACTIVATION = 'connected-activation'


def report_refusal(stage: RefusalStage) -> None:
    # Only a fixed source-owned label is emitted. Never report exception text,
    # argument values, wire bytes, credential material, or native stderr.
    try:
        print('REMOTE_PREFLIGHT_STAGE_REFUSED=' + stage.value, flush=True)
    except OSError:
        pass


@contextmanager
def refusal_stage(stage: RefusalStage, *, enabled: bool = True) -> Iterator[None]:
    try:
        yield
    except Exception:
        if enabled:
            report_refusal(stage)
        raise



def read_current_projection(
    controller: ResultControllerBinding,
    scope: dict,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    reader: Callable[[dict], dict] | None = None,
) -> DecisionProjection | None:
    """Fresh challenge-correlated DB-only projection, never select a newer scope."""
    try:
        if not valid_scope(scope) or not controller.current():
            return None
        p = controller.appointment
        response = (
            reader(scope) if reader is not None else collect_current_ledger(p.project, p.connection_id, decision=scope)
        )
        if response['state'] != 'current' or not controller.current():
            return None
        raw = bytes.fromhex(response['wire'])
        if raw.hex() != response['wire']:
            return None
        value = decode_projection(raw, p, scope, nonce=response['nonce'], now=clock())
        return value if value is not None and controller.current() else None
    except Exception:
        return None


def _close_role(role: PrewarmedLedger | PrewarmedResultKeys | None) -> bool:
    if role is None:
        return True
    try:
        # A prepare() failure may already have attempted exact closure; its
        # prior return value was not established here. Never retry or claim it.
        return not role.closed and role.close()
    except Exception:
        return False


@dataclass(slots=True, repr=False)
class PreparedResultAttempt:
    controller: ResultControllerBinding
    worker: ResultWorkerLifecycle
    launch: LaunchIdentity
    ledger: PrewarmedLedger
    keys: PrewarmedResultKeys
    ready_at: datetime
    clock: Callable[[], datetime]
    consumed: bool = False

    def _retire(self) -> bool:
        # All pre-measurement/pre-activation paths have no owner write.
        keys_closed = _close_role(self.keys)
        ledger_closed = _close_role(self.ledger)
        try:
            closure = self.worker.remove('denied')
            worker_closed = (
                closure is not None and closure.local_removed is True and closure.remote_cessation_verified is False
            )
        except Exception:
            worker_closed = False
        return keys_closed and ledger_closed and worker_closed

    def abandon(self) -> bool:
        if self.consumed:
            return False
        self.consumed = True
        return self._retire()

    def execute(self, obtain_fresh_projection: Callable[[], DecisionProjection | None]) -> OwnerOutcome:
        """Obtain the measurement/paired decision only *after* all launch roles are ready.

        The projector is the enclosing trusted protected controller operation,
        never chosen by an application request. Original measurement expiry is
        unchanged. Stale, absent, ambiguous or failed preparation has no retry.
        """
        if self.consumed:
            return OwnerOutcome('refused')
        self.consumed = True
        p = self.controller.appointment
        stage = RefusalStage.CURRENT_BINDING
        try:
            if (
                not self.controller.current()
                or self.worker.observe_created() != self.launch
                or self.ledger.closed
                or self.keys.closed
                or set(self.ledger.clients) != {'reviewer', 'owner'}
                or set(self.keys.clients) != {'custody', 'writer'}
            ):
                raise _deny()
            # Exactly one source-owned fresh-measurement/decision operation.
            stage = RefusalStage.FRESH_MEASUREMENT
            projection = obtain_fresh_projection()
            stage = RefusalStage.PROJECTION_VALIDATION
            now = self.clock()
            if (
                type(projection) is not DecisionProjection
                or projection.measured_at < self.ready_at
                or decode_projection(
                    encode_projection(projection), p, projection.scope, nonce=projection.nonce, now=now
                )
                != projection
                or not self.controller.current()
                or self.worker.observe_created() != self.launch
            ):
                raise _deny()
        except Exception:
            report_refusal(stage)
            return OwnerOutcome('refused' if self._retire() else 'teardown-unverified')
        # The fixed connected parent takes ownership of every outcome; it must
        # not choose a cold fallback after our four isolated roles exist.
        outcome = run_connected_attempt(
            p,
            self.controller.transport,
            projection,
            self.worker,
            current=self.controller.current,
            clock=self.clock,
            prewarmed=self.ledger,
            key_roles=self.keys,
        )
        if outcome.status == 'refused':
            report_refusal(RefusalStage.CONNECTED_ACTIVATION)
        return outcome


def prepare_result_attempt(
    controller: ResultControllerBinding,
    gate: ResultNetworkGate,
    *,
    task_id: str,
    broker_pin: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> PreparedResultAttempt:
    """Prepare exact closed worker and four roles before any fresh measurement.

    Gate is already entered by the separately admitted deployment owner. This
    source-only function does not select a fixture artifact, create a broker,
    authorize a deployment or read credentials. No new runtime grant/Apply.
    """
    p = controller.appointment
    b = controller.transport
    if (
        not controller.current()
        or (p.project, p.cluster, p.connection_id) != (b.project, b.cluster, b.connection_id)
        or gate.binding.project != p.project
        or not _digest(broker_pin)
    ):
        raise _deny()
    worker = None
    ledger = None
    keys = None
    try:
        gate.closed_namespace()
        worker = ResultWorkerLifecycle.prepare(
            p, gate, checkout=b.checkout, task_id=task_id, broker_pin=broker_pin, current=controller.current
        )
        launch = worker.observe_created()
        ledger = PrewarmedLedger(b, launch, current=controller.current)
        ledger.prepare()
        keys = PrewarmedResultKeys(b, launch, current=controller.current)
        keys.prepare()
        if not controller.current() or worker.observe_created() != launch:
            raise _deny()
        return PreparedResultAttempt(controller, worker, launch, ledger, keys, clock(), clock)
    except Exception:
        _close_role(keys)
        _close_role(ledger)
        if worker is not None:
            worker.remove('denied')
        # If a prepare operation failed before a worker was established, the
        # enclosing gate owner must retire its own gate. Never guess identity.
        raise _deny() from None
