"""Fixed, dependency-free sanitized diagnostics for protected preflight refusal."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from time import monotonic as monotonic_clock


class RefusalStage(StrEnum):
    CURRENT_BINDING = 'current-binding'
    FRESH_MEASUREMENT = 'fresh-measurement'
    PROJECTION_VALIDATION = 'projection-validation'
    PREDECESSOR_BIND = 'predecessor-bind'
    PRODUCER_POOL_PREPARE = 'producer-pool-prepare'
    PRODUCER_POOL_CREATE = 'producer-pool-create'
    PRODUCER_POOL_INSPECT = 'producer-pool-inspect'
    PRODUCER_POOL_READY = 'producer-pool-ready'
    REGISTRY_PROOF_ISSUE = 'registry-proof-issue'
    PAIRED_OBSERVATION = 'paired-observation'
    OBSERVER_PROOF = 'observer-proof'
    LEDGER_REFRESH = 'ledger-refresh'
    MEASUREMENT_REVIEWER = 'measurement-reviewer'
    MEASUREMENT_CUSTODY = 'measurement-custody'
    MEASUREMENT_WRITER = 'measurement-writer'
    RUNTIME_DECISIONS = 'runtime-decisions'
    RUNTIME_DECISION_PROJECTION = 'runtime-decision-projection'
    RUNTIME_DECISION_REVIEWER = 'runtime-decision-reviewer'
    RUNTIME_DECISION_SIGNERS = 'runtime-decision-signers'
    RUNTIME_DECISION_WRITER = 'runtime-decision-writer'
    PROJECTION_READ = 'projection-read'
    PRODUCER_TEARDOWN = 'producer-teardown'
    CONNECTED_ACTIVATION = 'connected-activation'
    ACTIVATE_BIND = 'activate-bind'
    ACTIVATE_OBSERVER = 'activate-observer'
    ACTIVATE_OWNER = 'activate-owner'
    RESULT_PARENT = 'result-parent'
    RESULT_OPEN = 'result-open'
    RESULT_KEY = 'result-key'
    RESULT_START = 'result-start'
    RESULT_START_PROOF = 'result-start-proof'
    MATERIAL_STAGE = 'material-stage'
    MATERIAL_READ = 'material-read'
    MATERIAL_PLAN_VALIDATION = 'material-plan-validation'
    MATERIAL_GATE = 'material-gate'
    MATERIAL_PROOF = 'material-proof'
    FACTS_RECEIVE = 'facts-receive'
    RESULT_FINISH = 'result-finish'
    RESULT_REMOVE = 'result-remove'
    RESULT_COMMIT = 'result-commit'
    RESULT_FAILURE = 'result-failure'
    PROJECTION_ROLE_PROOF = 'projection-role-proof'
    PROJECTION_ROLE_OWNER = 'projection-role-owner'
    PROJECTION_ROLE_DECODE = 'projection-role-decode'


class ProjectionOwnerStage(StrEnum):
    """No arbitrary exception, receipt, identity or wire may cross this boundary."""

    PROOF = 'projection-owner-proof'
    TRANSACTION = 'projection-owner-transaction'
    REQUEST = 'projection-owner-request'
    PREPARATION = 'projection-owner-preparation'
    LEDGER = 'projection-owner-ledger'
    MEASUREMENT = 'projection-owner-measurement'
    FRESHNESS = 'projection-owner-freshness'
    PREDECESSOR = 'projection-owner-predecessor'
    REPLACEMENT = 'projection-owner-replacement'
    READBACK = 'projection-owner-readback'
    FINAL = 'projection-owner-final'
    UNEXPECTED = 'projection-owner-unexpected'


def report_refusal(stage: RefusalStage | ProjectionOwnerStage) -> None:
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


@contextmanager
def timing_stage(
    stage: RefusalStage,
    *,
    deadline: datetime | None = None,
    enabled: bool = True,
    monotonic: Callable[[], float] = monotonic_clock,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Iterator[None]:
    """Fixed label, duration and original deadline margin only; never authority."""
    if not enabled:
        yield
        return
    begin = monotonic()
    status = 'error'
    try:
        yield
        status = 'ok'
    finally:
        try:
            elapsed = round((monotonic() - begin) * 1000)
            remaining = 'not-set' if deadline is None else str(round((deadline - clock()).total_seconds() * 1000))
            print(
                f'REMOTE_PREFLIGHT_STAGE_TIMING={stage.value}; status={status}; elapsed_ms={elapsed}; remaining_ms={remaining}',
                flush=True,
            )
        except Exception:
            # Timing output cannot turn a refusal into an outcome or mask an
            # existing exception. It is not used by any security decision.
            pass
