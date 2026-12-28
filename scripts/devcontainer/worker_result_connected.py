"""Protected fixed result transport: fresh exact reviewer/DB-only reads.

This is not a user route or live deployment registration. The enclosing
controller must supply a verified deployment binding and lifecycle locks.
"""

from __future__ import annotations

import json
import secrets
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime

from app.bootstrap.remote_ssh_material_operator import MaterialHost
from app.bootstrap.result_failure_operator import ResultClosure
from app.bootstrap.result_key_operator import (
    ResultKeyContext,
    decode_result_context,
    result_read_ref,
    valid_result_context,
)
from app.bootstrap.result_transaction_operator import (
    LaunchIdentity,
    OwnerOutcome,
    OwnerRequest,
    failure_wire,
    request_wire,
)
from app.bootstrap.runtime_decision_operator import (
    DecisionProjection,
    attempt_matches_projection,
    decode_projection,
    encode_projection,
)
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_attempt_authority import MAX_READ_ONLY_ATTEMPT_SECONDS
from scripts.devcontainer.preflight_refusal_stage import RefusalStage, timing_stage
from scripts.devcontainer.worker_authority_ledger_launcher import ledger_job
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, RoleProof, verify_role_proof
from scripts.devcontainer.worker_ledger_transport import decode_read_proof
from scripts.devcontainer.worker_result_key_client import PrewarmedResultKeys
from scripts.devcontainer.worker_result_key_delivery import ResultKeyOffer
from scripts.devcontainer.worker_result_key_transport import (
    _role_call,
    deliver_result_key,
    result_key_job,
    reviewer_context_wire,
)
from scripts.devcontainer.worker_result_launch import ResultWorkerLifecycle
from scripts.devcontainer.worker_result_observer import capture_created, capture_removed
from scripts.devcontainer.worker_result_observer_client import PrewarmedResultObservers
from scripts.devcontainer.worker_result_parent import run_committed_attempt
from scripts.devcontainer.worker_result_role_client import PrewarmedLedger
from scripts.devcontainer.worker_result_transaction_transport import (
    OwnerTransportBinding,
    RoleExchange,
    call_failure_transport,
    call_owner_transport,
)


def read_current_result(
    p: PrincipalAppointment,
    binding: OwnerTransportBinding,
    expected: ResultKeyContext,
    *,
    current: Callable[[], bool],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    exchange: RoleExchange | None = None,
) -> ResultKeyContext | None:
    """Every challenge independently reads the committed context under its original deadline."""
    try:
        if (
            (binding.project, binding.cluster, binding.connection_id) != (p.project, p.cluster, p.connection_id)
            or not valid_result_context(p, expected, now=clock())
            or not current()
        ):
            return None
        nonce = secrets.token_hex(32)
        scope = expected.scope
        ref = result_read_ref(p, scope)

        def remaining() -> float:
            seconds = (expected.expires_at - clock()).total_seconds()
            if not 0 < seconds <= (MAX_READ_ONLY_ATTEMPT_SECONDS if expected.attempt_authority is not None else 60):
                raise ValueError('Protected result read deadline refused')
            return seconds

        def args(operation: str, *, database: bool) -> list[str]:
            return ledger_job(
                project=binding.project,
                cluster=binding.cluster,
                source=binding.source,
                native_source=binding.native_source,
                image=binding.image,
                checkout=binding.checkout,
                connection_id=binding.connection_id,
                nonce=nonce,
                operation=operation,
                db_version=binding.db_version if database else None,
                review_scope=binding.review_scope if database else None,
            )

        def invoke(operation: str, payload: bytes, *, database: bool) -> bytes:
            timeout = remaining()
            if exchange is not None:
                return exchange(operation, nonce, payload, expected.expires_at)
            response = subprocess.run(
                ['docker', *args(operation, database=database)],
                input=payload,
                capture_output=True,
                check=False,
                timeout=timeout,
            )
            if response.returncode != 0:
                raise ValueError('Protected result read role refused')
            return response.stdout

        proof_raw = invoke('result-prove', canonical_statement({'scope': scope}), database=False)
        reviewer = decode_read_proof(proof_raw, expected_nonce=nonce)
        if (
            reviewer is None
            or not verify_role_proof(
                p,
                reviewer.statement,
                reviewer.signature,
                role='reviewer',
                operation='read-result-key',
                content_ref=ref,
                nonce=nonce,
                now=clock(),
            )
            or not current()
        ):
            return None
        response_raw = invoke(
            'result-read', canonical_statement({'scope': scope, 'proof': proof_raw.hex()}), database=True
        )
        if not 0 < len(response_raw) <= 65536 or not current():
            return None
        obj = json.loads(response_raw)
        if (
            set(obj) != {'schema', 'nonce', 'state', 'wire'}
            or obj['schema'] != 'kaori.automation.result_key_transport_result.v1'
            or obj['nonce'] != nonce
            or obj['state'] != 'current'
            or canonical_statement(obj) != response_raw
        ):
            return None
        raw = bytes.fromhex(obj['wire'])
        value = decode_result_context(raw, p, scope, now=clock())
        return value if value == expected and raw.hex() == obj['wire'] else None
    except Exception:
        return None


def observe_transport(
    p: PrincipalAppointment,
    binding: OwnerTransportBinding,
    raw: bytes,
    capture: dict,
    *,
    broker_pin: str,
    gate_image: str,
    removed: dict | None = None,
    observers: PrewarmedResultObservers | None = None,
    current: Callable[[], bool],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> RoleProof | None:
    """Invoke only the appointed isolated observer, with one exact request/capture."""
    from datetime import timedelta

    from app.bootstrap.result_failure_operator import closure_ref
    from app.bootstrap.result_transaction_operator import _evidence, decode_failure_wire, decode_request, request_ref
    from scripts.devcontainer.worker_result_observer import observer_job, observer_packet

    try:
        now = clock()
        if (binding.project, binding.cluster, binding.connection_id) != (p.project, p.cluster, p.connection_id):
            return None
        if removed is None:
            req = decode_request(raw, p, now=now)
            if req is None or req.operation != 'activate':
                return None
            evidence = _evidence(req, p, now)
            if evidence is None:
                return None
            deadline = evidence.expires_at
            ref, operation = request_ref(p, req), 'observe-result-launch'
            launch = req.launch
            purpose = 'activation'
        else:
            decoded = decode_failure_wire(raw, p, now=now)
            if decoded is None:
                return None
            context, launch, closure = decoded
            deadline = closure.observed_at + timedelta(seconds=60)
            ref, operation = closure_ref(context, closure), 'observe-result-cessation'
            purpose = 'cessation'
        if observers is not None:
            if (
                observers.binding != binding
                or observers.launch != launch
                or observers.broker_pin != broker_pin
                or observers.gate_image != gate_image
                or observers.closed
            ):
                return None
            nonce = observers.nonces[purpose]
        else:
            nonce = secrets.token_hex(32)
        packet = observer_packet(raw, capture, removed)
        if not current() or not 0 < len(packet) <= 262144:
            return None
        timeout = (deadline - clock()).total_seconds()
        if not 0 < timeout <= 60:
            return None
        if observers is not None:
            response_raw = observers.call(purpose, packet, deadline)
        else:
            command = observer_job(
                project=binding.project,
                cluster=binding.cluster,
                source=binding.source,
                image=binding.image,
                checkout=binding.checkout,
                connection_id=binding.connection_id,
                broker_pin=broker_pin,
                gate_image=gate_image,
                nonce=nonce,
            )
            response = subprocess.run(
                ['docker', *command], input=packet, capture_output=True, check=False, timeout=timeout
            )
            response_raw = response.stdout if response.returncode == 0 else b''
        proof = decode_read_proof(response_raw, expected_nonce=nonce)
        if (
            proof is None
            or clock() >= deadline
            or not current()
            or not verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='observer',
                operation=operation,
                content_ref=ref,
                nonce=nonce,
                now=clock(),
            )
        ):
            return None
        return proof
    except Exception:
        return None


class ConnectedParentPorts:
    """Fixed adapter from the parent sequence to separated protected roles."""

    def __init__(
        self,
        p: PrincipalAppointment,
        binding: OwnerTransportBinding,
        worker: ResultWorkerLifecycle,
        launch: LaunchIdentity,
        capture: dict,
        *,
        current: Callable[[], bool],
        clock: Callable[[], datetime],
        exchange: RoleExchange | None = None,
        key_roles: PrewarmedResultKeys | None = None,
        observers: PrewarmedResultObservers | None = None,
    ):
        self.key_roles = key_roles
        self.observers = observers
        self.p, self.binding, self.worker, self.launch = p, binding, worker, launch
        self.capture, self.current, self.clock = capture, current, clock
        self.exchange = exchange

    def open(self, context: ResultKeyContext, deadline: datetime) -> None:
        self.worker.open(context, deadline)

    def receive(self, deadline: datetime) -> dict:
        return self.worker.receive(deadline)

    def send(self, frame: dict, deadline: datetime) -> None:
        self.worker.send(frame, deadline)

    def deliver(self, context: ResultKeyContext, observed_offer: ResultKeyOffer) -> bool:
        return deliver_result_key(
            self.p,
            context,
            observed_offer,
            source=self.binding.source,
            image=self.binding.image,
            checkout=self.binding.checkout,
            reviewer_exchange=self.exchange,
            guarded_exchange=self.key_roles.call if self.key_roles is not None else None,
            current_context=lambda: read_current_result(
                self.p,
                self.binding,
                context,
                current=self.current,
                clock=self.clock,
                exchange=self.exchange,
            ),
        )

    def owner(self, request: OwnerRequest) -> OwnerOutcome:
        if request.launch != self.launch or request.operation == 'activate':
            return OwnerOutcome('refused')
        return call_owner_transport(
            self.p, self.binding, request, current=self.current, clock=self.clock, exchange=self.exchange
        )

    def _review(
        self,
        context: ResultKeyContext,
        role: str,
        nonce: str,
        *,
        material: bytes | None = None,
    ) -> RoleProof | None:
        try:
            if not self.current() or not valid_result_context(self.p, context, now=self.clock()):
                return None
            args = result_key_job(
                project=self.binding.project,
                cluster=self.binding.cluster,
                source=self.binding.source,
                image=self.binding.image,
                checkout=self.binding.checkout,
                connection_id=self.binding.connection_id,
                role=role,
            )
            raw = reviewer_context_wire(context, nonce, material=material)
            evidence = (
                self.exchange(role, nonce, raw, context.expires_at)
                if self.exchange is not None
                else _role_call(args, raw, context)
            )
            return decode_read_proof(evidence, expected_nonce=nonce) if self.current() else None
        except Exception:
            return None

    def start_proof(self, context: ResultKeyContext) -> RoleProof | None:
        if (
            read_current_result(
                self.p, self.binding, context, current=self.current, clock=self.clock, exchange=self.exchange
            )
            != context
        ):
            return None
        return self._review(context, 'reviewer-start', self.launch.launch_nonce)

    def material_proof(self, context: ResultKeyContext, wire: bytes, challenge_nonce: str) -> RoleProof | None:
        # The parent just performed a separate committed material-use DB read
        # for this exact challenge; reviewer sees only its authenticated wire.
        return self._review(context, 'reviewer-material', challenge_nonce, material=wire)

    def activate(self, hosts: tuple[MaterialHost, ...], *, deadline: datetime) -> bool:
        if not self.current():
            return False
        self.worker.gate.activate(hosts, deadline=deadline)
        return self.current() and self.worker.gate.verify_active(hosts)

    def verify_active(self, hosts: tuple[MaterialHost, ...]) -> bool:
        return self.current() and self.worker.gate.verify_active(hosts)

    def finish(self, deadline: datetime) -> bool:
        return self.worker.finish(deadline)

    def remove(self, reason: str) -> ResultClosure | None:
        return self.worker.remove(reason)

    def failure(self, context: ResultKeyContext, closure: ResultClosure) -> OwnerOutcome:
        proof = observe_transport(
            self.p,
            self.binding,
            failure_wire(context, self.launch, closure),
            self.capture,
            broker_pin=self.worker.spec.broker_pin,
            gate_image=self.worker.gate.binding.image,
            removed=capture_removed(self.worker, closure),
            observers=self.observers,
            current=self.current,
            clock=self.clock,
        )
        if proof is None:
            return OwnerOutcome('refused')
        return call_failure_transport(
            self.p,
            self.binding,
            context,
            self.launch,
            closure,
            proof,
            current=self.current,
            clock=self.clock,
        )


def _run_connected_attempt(
    p: PrincipalAppointment,
    binding: OwnerTransportBinding,
    projection: DecisionProjection,
    worker: ResultWorkerLifecycle,
    *,
    current: Callable[[], bool],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    prewarmed: PrewarmedLedger | None = None,
    key_roles: PrewarmedResultKeys | None = None,
    observers: PrewarmedResultObservers | None = None,
) -> OwnerOutcome:
    """Observe a closed launch, activate once, then use only its committed exact context.

    Any missing or uncertain activation readback requires local removal without
    another write. No retry, no reactivation, no remote cessation assertion.
    """
    outcome = OwnerOutcome('refused')
    attempted = False
    try:
        if (
            worker.p != p
            or binding.checkout != worker.spec.checkout
            or not current()
            or decode_projection(
                encode_projection(projection), p, projection.scope, nonce=projection.nonce, now=clock()
            )
            != projection
        ):
            raise ValueError('Protected activation refused')
        launch = worker.observe_created()
        if prewarmed is not None and observers is None:
            raise ValueError('Protected prewarmed observer missing')
        if observers is not None and (
            observers.binding != binding
            or observers.launch != launch
            or observers.closed
            or set(observers.clients) != {'activation', 'cessation'}
        ):
            raise ValueError('Protected prewarmed observer binding mismatch')
        capture = capture_created(worker)
        if key_roles is not None and (
            key_roles.binding != binding
            or key_roles.launch != launch
            or key_roles.closed
            or set(key_roles.clients) != {'custody', 'writer'}
        ):
            raise ValueError('Protected prewarmed key binding mismatch')
        request = OwnerRequest('activate', launch, projection.scope, encode_projection(projection))
        if prewarmed is not None:
            if prewarmed.binding != binding or prewarmed.launch != launch:
                raise ValueError('Protected prewarmed binding mismatch')
            with timing_stage(RefusalStage.ACTIVATE_BIND, deadline=projection.expires_at):
                prewarmed.bind(request_wire(request), projection.expires_at)
        exchange = prewarmed.call if prewarmed is not None else None
        with timing_stage(
            RefusalStage.ACTIVATE_OBSERVER, deadline=projection.expires_at, enabled=prewarmed is not None
        ):
            proof = observe_transport(
                p,
                binding,
                request_wire(request),
                capture,
                broker_pin=worker.spec.broker_pin,
                gate_image=worker.gate.binding.image,
                observers=observers,
                current=current,
                clock=clock,
            )
        if proof is None or worker.observe_created() != launch or not current():
            raise ValueError('Protected activation refused')
        attempted = True
        outcome = OwnerOutcome('commit-unknown')
        with timing_stage(RefusalStage.ACTIVATE_OWNER, deadline=projection.expires_at, enabled=prewarmed is not None):
            outcome = call_owner_transport(
                p, binding, request, current=current, observer=proof, clock=clock, exchange=exchange
            )
        if outcome.status != 'committed':
            if outcome.status not in ('refused', 'commit-unknown', 'committed-unverified'):
                outcome = OwnerOutcome('commit-unknown')
            raise ValueError('Protected activation not confirmed')
        raw = outcome.private_wire or b''
        queued = decode_result_context(raw, p, json.loads(raw)['scope'], now=clock())
        if (
            queued is None
            or queued.started_at is not None
            or queued.checkpoint_fingerprint != outcome.fingerprint
            or (queued.scope['task_id'], queued.scope['launch_nonce']) != (launch.task_id, launch.launch_nonce)
            or any(
                queued.scope[k] != projection.scope[k]
                for k in ('request_fingerprint', 'worker_identity', 'runtime_identity')
            )
            or queued.measurement.fingerprint != projection.scope['measurement_fingerprint']
            or queued.measurement.measured_at != projection.measured_at
            or not attempt_matches_projection(
                projection, queued.attempt_authority, expires_at=queued.expires_at, now=clock()
            )
            or not current()
        ):
            raise ValueError('Protected activation readback refused')
    except Exception:
        if attempted and outcome.status == 'committed':
            outcome = OwnerOutcome('committed-unverified', outcome.fingerprint)
        elif attempted and outcome.status == 'refused':
            # A returned explicit refusal is known; an exception before response is not.
            # call_owner_transport itself converts all transport uncertainty to commit-unknown.
            pass
        try:
            if worker.remove('denied') is None:
                return OwnerOutcome('teardown-unverified', outcome.fingerprint)
        except Exception:
            return OwnerOutcome('teardown-unverified', outcome.fingerprint)
        return outcome

    ports = ConnectedParentPorts(
        p,
        binding,
        worker,
        launch,
        capture,
        current=current,
        clock=clock,
        exchange=exchange,
        key_roles=key_roles,
        observers=observers,
    )
    try:
        with timing_stage(RefusalStage.RESULT_PARENT, deadline=queued.expires_at, enabled=prewarmed is not None):
            outcome = run_committed_attempt(p, queued, launch, ports, clock=clock, trace=prewarmed is not None)
    except Exception:
        # Unexpected parent exception: a write may have been attempted.
        try:
            if worker.remove('abnormal_exit') is not None:
                return OwnerOutcome('commit-unknown')
        except Exception:
            pass
        return OwnerOutcome('teardown-unverified')
    if outcome.status == 'refused':  # known queued commit, no parent write
        try:
            closure = worker.remove('timeout' if clock() >= queued.expires_at else 'denied')
            if closure is None:
                return OwnerOutcome('teardown-unverified')
            failed = ports.failure(queued, closure)
            if failed.status == 'committed' and failed.fingerprint:
                return OwnerOutcome('failed-closed', failed.fingerprint)
            if failed.status in ('commit-unknown', 'committed-unverified'):
                return failed
            return OwnerOutcome('failure-unverified', queued.checkpoint_fingerprint)
        except Exception:
            return OwnerOutcome('commit-unknown')
    return outcome


def run_connected_attempt(
    p: PrincipalAppointment,
    binding: OwnerTransportBinding,
    projection: DecisionProjection,
    worker: ResultWorkerLifecycle,
    *,
    current: Callable[[], bool],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    prewarmed: PrewarmedLedger | None = None,
    key_roles: PrewarmedResultKeys | None = None,
    observers: PrewarmedResultObservers | None = None,
) -> OwnerOutcome:
    """When supplied, the one-attempt prewarmed role pair must be retired on every outcome."""
    try:
        outcome = _run_connected_attempt(
            p,
            binding,
            projection,
            worker,
            current=current,
            clock=clock,
            prewarmed=prewarmed,
            key_roles=key_roles,
            observers=observers,
        )
    except Exception:
        outcome = OwnerOutcome('commit-unknown')
    try:
        key_closed = key_roles is None or key_roles.close()
    except Exception:
        key_closed = False
    try:
        ledger_closed = prewarmed is None or prewarmed.close()
    except Exception:
        ledger_closed = False
    try:
        observer_closed = observers is None or observers.close()
    except Exception:
        observer_closed = False
    if not (key_closed and ledger_closed and observer_closed):
        return OwnerOutcome('teardown-unverified', outcome.fingerprint)
    return outcome
