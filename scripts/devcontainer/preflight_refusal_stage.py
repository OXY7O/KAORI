"""Fixed, dependency-free sanitized diagnostics for protected preflight refusal."""

from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum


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
