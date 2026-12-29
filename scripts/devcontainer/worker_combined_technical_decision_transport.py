"""Fixed v4 native measurement and decision role protocol.

Only exact canonical protected owner projection, independently signed paired
observation, distinct purpose pins and nonce-bound currentness proofs. No
generic signature request, arbitrary scope, credential read, worker launch,
or live dispatch registration. All frames are bounded and fail closed.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_admission import combined_intent_role_statement
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    valid_reservation,
)
from app.infrastructure_automation.remote_combined_technical_transport import _binding, _bytes, _data, _fields, _obj
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer import worker_combined_technical_decisions as decisions
from scripts.devcontainer.worker_authority_observation import (
    ObservedDeploymentWorker,
    ObservedWorkerAndEE,
    VerifiedRegistryWorker,
    WorkerRelease,
)
from scripts.devcontainer.worker_authority_principals import (
    RoleProof,
    appointment_fingerprint,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_combined_technical_authority import qualify_combined_native_pins
from scripts.devcontainer.worker_combined_technical_request_transport import MAX_PACKET, decode_request_result
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_CONTEXT = 180000
MAX_FRAME = 400000
PURPOSES = ('measurement', 'admission', 'transition')


def _deny():
    return ValueError('Protected combined native decision transport refused; preserve attempt')


@dataclass(frozen=True, slots=True, repr=False)
class DecisionContext:
    reservation: CombinedLaunchReservation
    owner_nonce: str
    owner_reply: bytes
    request: decisions.CombinedNativeRequest
    observation: decisions.NativeCombinedObservation


@dataclass(frozen=True, slots=True, repr=False)
class ApprovedDecision:
    context: DecisionContext
    measured: decisions.CombinedMeasurementCandidate
    intent: decisions.CombinedNativeIntent
    purpose: str
    authorization: RoleProof


def _safe_fields(row, kind):
    fields = dict(_fields(row, kind))
    for k in ('execution_authorized', 'delivery_authorized'):
        if k in fields and fields.pop(k) is not False:
            raise _deny()
    return fields


def _release(row):
    return WorkerRelease(**_fields(row, WorkerRelease))


def _registry(row):
    values = _safe_fields(row, VerifiedRegistryWorker)
    return VerifiedRegistryWorker(
        **{
            **values,
            'release': _release(values['release']),
            'verified_at': _timestamp(values['verified_at']),
            'expires_at': _timestamp(values['expires_at']),
        }
    )


def _observation(row):
    values = _fields(row, decisions.NativeCombinedObservation)
    pair = _safe_fields(values['paired'], ObservedWorkerAndEE)
    worker = _safe_fields(pair['worker'], ObservedDeploymentWorker)
    worker = ObservedDeploymentWorker(
        **{**worker, 'release': _release(worker['release']), 'observed_at': _timestamp(worker['observed_at'])}
    )
    pair = ObservedWorkerAndEE(
        **{
            **pair,
            'worker': worker,
            'ee_release': _release(pair['ee_release']),
            'measured_at': _timestamp(pair['measured_at']),
        }
    )

    def proof(v):
        row = _fields(v, RoleProof)
        return RoleProof(_bytes(row['statement']), _bytes(row['signature'], length=64), row['nonce'])

    registry_proofs = values['registry_proofs']
    registry_nonces = values['registry_nonces']
    if (
        type(registry_proofs) is not list
        or len(registry_proofs) != 2
        or type(registry_nonces) is not list
        or len(registry_nonces) != 2
    ):
        raise _deny()
    return decisions.NativeCombinedObservation(
        pair,
        _registry(values['worker_registry']),
        _registry(values['ee_registry']),
        proof(values['observer_proof']),
        values['observer_nonce'],
        tuple(proof(v) for v in registry_proofs),
        tuple(registry_nonces),
    )


def context_wire(value):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_native_decision_context.v1',
            'reservation': asdict(value.reservation),
            'owner_nonce': value.owner_nonce,
            'owner_reply': value.owner_reply.hex(),
            'observation': _data(value.observation),
        }
    )


def _projection(p, scope, nonce, raw, now):
    result = decode_request_result(raw, p, scope, nonce=nonce, now=now)
    return decisions.CombinedNativeRequest(result.source, result.target, result.decision) if result else None


def _scope(value):
    return {'request_fingerprint': value.request.decision.request.request_fingerprint}


def _snapshot(value):
    return value.request.decision, value.request.target


def _fresh(p, pins, roots, value, now):
    native = qualify_combined_native_pins(p, pins, roots)
    if native is None or not valid_reservation(value.reservation):
        raise _deny()
    current = _projection(p, _scope(value), value.owner_nonce, value.owner_reply, now)
    if current != value.request:
        raise _deny()
    _, _, _, fresh = decisions._measurement_inputs(
        p, native, value.request, value.observation, now=now, read_current=lambda: _snapshot(value)
    )
    return fresh


def decode_context(raw, p, pins, roots, *, reservation, scope, now):
    try:
        row = _obj(
            raw,
            {'reservation', 'owner_nonce', 'owner_reply', 'observation'},
            limit=MAX_CONTEXT,
            schema='kaori.automation.combined_native_decision_context.v1',
        )
        if not valid_reservation(reservation) or row['reservation'] != asdict(reservation):
            return None
        reply = _bytes(row['owner_reply'], maximum=MAX_PACKET)
        request = _projection(p, scope, row['owner_nonce'], reply, now)
        if request is None:
            return None
        value = DecisionContext(reservation, row['owner_nonce'], reply, request, _observation(row['observation']))
        _fresh(p, pins, roots, value, now)
        return value if context_wire(value) == raw else None
    except Exception:
        return None


def _current_ref(p, value, purpose, owner_nonce, owner_reply):
    if purpose not in PURPOSES or not _digest(owner_nonce):
        raise _deny()
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_native_decision_current.v1',
                'appointment': appointment_fingerprint(p),
                'reservation': asdict(value.reservation),
                'context_sha256': sha256(context_wire(value)).hexdigest(),
                'purpose': purpose,
                'owner_nonce': owner_nonce,
                'owner_reply_sha256': sha256(owner_reply).hexdigest(),
            }
        )
    ).hexdigest()


def _current_wire(nonce, owner_nonce, owner_reply, proof):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_native_decision_current_proof.v1',
            'nonce': nonce,
            'owner_nonce': owner_nonce,
            'owner_reply': owner_reply.hex(),
            'proof': encode_read_proof(proof).hex(),
        }
    )


def confirm_current(p, pins, roots, value, reviewer, *, purpose, nonce, owner_nonce, owner_reply, now):
    try:
        fresh = _fresh(p, pins, roots, value, now)
        if (
            reviewer.public_key().public_bytes_raw() != p.reviewer_key
            or _projection(p, _scope(value), owner_nonce, owner_reply, now) != value.request
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='confirm-combined-decision-current',
            content_ref=_current_ref(p, value, purpose, owner_nonce, owner_reply),
            nonce=nonce,
            issued_at=now,
            expires_at=min(fresh, now + timedelta(seconds=15)),
        )
        return _current_wire(nonce, owner_nonce, owner_reply, RoleProof(statement, reviewer.sign(statement), nonce))
    except Exception:
        return None


def verify_current(raw, p, pins, roots, value, *, purpose, nonce, now):
    try:
        fresh = _fresh(p, pins, roots, value, now)
        row = _obj(
            raw,
            {'nonce', 'owner_nonce', 'owner_reply', 'proof'},
            limit=MAX_FRAME,
            schema='kaori.automation.combined_native_decision_current_proof.v1',
        )
        if row['nonce'] != nonce:
            return None
        reply = _bytes(row['owner_reply'], maximum=MAX_PACKET)
        proof = decode_read_proof(_bytes(row['proof']), expected_nonce=nonce)
        if (
            proof is None
            or _projection(p, _scope(value), row['owner_nonce'], reply, now) != value.request
            or not verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='confirm-combined-decision-current',
                content_ref=_current_ref(p, value, purpose, row['owner_nonce'], reply),
                nonce=nonce,
                now=now,
            )
            or _timestamp(json.loads(proof.statement)['expires_at']) > fresh
            or _current_wire(nonce, row['owner_nonce'], reply, proof) != raw
        ):
            return None
        return _snapshot(value)
    except Exception:
        return None


def _measurement(row):
    data = _fields(row, decisions.CombinedMeasurementCandidate)
    return decisions.CombinedMeasurementCandidate(_binding(data['binding']), _bytes(data['measurement_wire']))


def _intent(row):
    data = _fields(row, decisions.CombinedNativeIntent)
    return decisions.CombinedNativeIntent(
        _binding(data['binding']),
        _bytes(data['measurement_wire']),
        _bytes(data['intent_wire']),
        _timestamp(data['not_after']),
        _timestamp(data['freshness_expires_at']),
        data['checker_id'],
    )


def approved_wire(value):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_native_decision_approved.v1',
            'context': context_wire(value.context).hex(),
            'measurement': _data(value.measured),
            'intent': _data(value.intent),
            'purpose': value.purpose,
            'authorization': encode_read_proof(value.authorization).hex(),
        }
    )


def decode_approved(raw, p, pins, roots, *, reservation, scope, purpose, now):
    try:
        row = _obj(
            raw,
            {'context', 'measurement', 'intent', 'purpose', 'authorization'},
            limit=MAX_FRAME,
            schema='kaori.automation.combined_native_decision_approved.v1',
        )
        if purpose not in ('admission', 'transition') or row['purpose'] != purpose:
            return None
        value = decode_context(
            _bytes(row['context'], maximum=MAX_CONTEXT), p, pins, roots, reservation=reservation, scope=scope, now=now
        )
        if value is None:
            return None
        measured, intent = _measurement(row['measurement']), _intent(row['intent'])
        if (
            decisions.prepare_combined_native_intent(
                p,
                pins,
                roots,
                value.request,
                value.observation,
                measured,
                now=now,
                read_current=lambda: _snapshot(value),
            )
            != intent
        ):
            return None
        proof_raw = _bytes(row['authorization'])
        proof = decode_read_proof(proof_raw, expected_nonce=json.loads(proof_raw)['nonce'])
        if proof is None or not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation='authorize-statement',
            content_ref=decisions._decision_ref(p, intent, purpose),
            nonce=proof.nonce,
            now=now,
        ):
            return None
        approved = ApprovedDecision(value, measured, intent, purpose, proof)
        return approved if approved_wire(approved) == raw else None
    except Exception:
        return None


def ready(reservation, scope, role):
    if (
        not valid_reservation(reservation)
        or type(scope) is not dict
        or set(scope) != {'request_fingerprint'}
        or not _digest(scope['request_fingerprint'])
        or role not in (*PURPOSES, 'reviewer')
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_native_decision_role_ready.v1',
            'reservation': asdict(reservation),
            'scope': scope,
            'role': role,
        }
    )


def _line(reader):
    data = reader.readline(MAX_FRAME + 2)
    if type(data) is not bytes or not 1 < len(data) <= MAX_FRAME + 1 or not data.endswith(b'\n'):
        raise _deny()
    return data[:-1]


def _send(writer, raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_FRAME:
        raise _deny()
    data = memoryview(raw + b'\n')
    while data:
        n = writer.write(data)
        if type(n) is not int or not 0 < n <= len(data):
            raise _deny()
        data = data[n:]
    writer.flush()


def challenge_wire(value, purpose, nonce):
    if purpose not in PURPOSES or not _digest(nonce):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_native_decision_challenge.v1',
            'context_sha256': sha256(context_wire(value)).hexdigest(),
            'purpose': purpose,
            'nonce': nonce,
        }
    )


def _current_reader(p, pins, roots, value, purpose, reader, writer, binding_current, clock):
    used = set()

    def read():
        if not binding_current() or clock() >= _fresh(p, pins, roots, value, clock()):
            return None
        nonce = secrets.token_hex(32)
        if nonce in used or not _digest(nonce):
            return None
        used.add(nonce)
        _send(writer, challenge_wire(value, purpose, nonce))
        current = verify_current(_line(reader), p, pins, roots, value, purpose=purpose, nonce=nonce, now=clock())
        return current if binding_current() else None

    return read


def finished(reservation, scope, role):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_native_decision_role_finished.v1',
            'reservation': asdict(reservation),
            'scope': scope,
            'role': role,
        }
    )


def _finish(raw, reservation, scope, role, writer):
    if raw != canonical_statement({'finish': asdict(reservation)}):
        return False
    _send(writer, finished(reservation, scope, role))
    return True


def serve_measurement(
    p,
    pins,
    roots,
    reservation,
    scope,
    observer,
    reader,
    writer,
    *,
    binding_current,
    clock=lambda: datetime.now(UTC),
    hold_terminal=False,
    require_pair=False,
    release=None,
    selected=None,
):
    if not binding_current() or observer.public_key().public_bytes_raw() != p.observer_key:
        raise _deny()
    _send(writer, ready(reservation, scope, 'measurement'))
    raw = _line(reader)
    if _finish(raw, reservation, scope, 'measurement', writer):
        return
    paired = None
    if require_pair:
        from scripts.devcontainer.worker_combined_technical_observation_transport import approve_pair, observation_wire

        paired = approve_pair(raw, p, pins, roots, scope, observer, release=release, selected=selected, now=clock())
        if paired is None or not binding_current():
            raise _deny()
        _send(writer, observation_wire(paired[1]))
        raw = _line(reader)
    value = decode_context(raw, p, pins, roots, reservation=reservation, scope=scope, now=clock())
    if require_pair and (value is None or (value.request, value.observation) != paired):
        raise _deny()
    if value is None:
        raise _deny()
    current = _current_reader(p, pins, roots, value, 'measurement', reader, writer, binding_current, clock)
    measured = decisions.prepare_combined_native_measurement(
        p, pins, roots, value.request, value.observation, observer, now=clock(), read_current=current
    )
    if measured is None or not binding_current() or clock() >= _fresh(p, pins, roots, value, clock()):
        raise _deny()
    _send(
        writer,
        canonical_statement(
            {'schema': 'kaori.automation.combined_native_decision_measured.v1', 'measurement': _data(measured)}
        ),
    )
    if hold_terminal and not _finish(_line(reader), reservation, scope, 'measurement', writer):
        raise _deny()


def serve_signer(
    p,
    pins,
    roots,
    reservation,
    scope,
    purpose,
    reader,
    writer,
    *,
    binding_current,
    clock=lambda: datetime.now(UTC),
    hold_terminal=False,
):
    if purpose not in ('admission', 'transition') or not binding_current():
        raise _deny()
    _send(writer, ready(reservation, scope, purpose))
    raw = _line(reader)
    if _finish(raw, reservation, scope, purpose, writer):
        return
    approved = decode_approved(raw, p, pins, roots, reservation=reservation, scope=scope, purpose=purpose, now=clock())
    if approved is None or not binding_current():
        raise _deny()
    value = approved.context
    current = _current_reader(p, pins, roots, value, purpose, reader, writer, binding_current, clock)
    signature = decisions.sign_combined_native_decision(
        p,
        pins,
        roots,
        value.request,
        value.observation,
        approved.measured,
        approved.intent,
        approved.authorization,
        purpose=purpose,
        nonce=approved.authorization.nonce,
        clock=clock,
        read_current=current,
    )
    if not binding_current() or clock() >= approved.intent.freshness_expires_at:
        raise _deny()
    _send(
        writer,
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_native_decision_signed.v1',
                'purpose': purpose,
                'signature': signature.hex(),
            }
        ),
    )
    if hold_terminal and not _finish(_line(reader), reservation, scope, purpose, writer):
        raise _deny()


def reviewer_frame(operation, purpose, owner_nonce, owner_reply, *, nonce, measured=None, intent=None):
    if (
        operation not in ('current', 'authorize')
        or purpose not in PURPOSES
        or not _digest(owner_nonce)
        or not _digest(nonce)
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_native_decision_reviewer_request.v1',
            'operation': operation,
            'purpose': purpose,
            'owner_nonce': owner_nonce,
            'owner_reply': owner_reply.hex(),
            'nonce': nonce,
            'measurement': _data(measured) if measured is not None else None,
            'intent': _data(intent) if intent is not None else None,
        }
    )


class DecisionReviewerSession:
    """One fixed context, two measurement checks and one authorization per purpose.

    The owner reply is obtained through the protected DB-only reader, not a web
    packet. Every live challenge has a distinct owner read and reviewer nonce.
    Neither this reviewer nor the observer receives the custody workload key.
    """

    _PHASES = (
        ('current', 'measurement'),
        ('current', 'measurement'),
        ('authorize', 'admission'),
        ('current', 'admission'),
        ('current', 'admission'),
        ('current', 'admission'),
        ('authorize', 'transition'),
        ('current', 'transition'),
        ('current', 'transition'),
        ('current', 'transition'),
    )

    def __init__(self, p, pins, roots, reservation, scope, value, reviewer, *, binding_current, clock):
        if (
            reviewer.public_key().public_bytes_raw() != p.reviewer_key
            or decode_context(context_wire(value), p, pins, roots, reservation=reservation, scope=scope, now=clock())
            != value
        ):
            raise _deny()
        self.p, self.pins, self.roots, self.value, self.key = p, pins, roots, value, reviewer
        self.binding_current, self.clock = binding_current, clock
        self.phase = 0
        self.closed = False
        self.owner_nonces = {value.owner_nonce}
        self.challenges = set()
        self.candidate = None

    def accept(self, raw):
        if self.closed:
            raise _deny()
        try:
            if not self.binding_current() or self.phase >= len(self._PHASES):
                raise _deny()
            row = _obj(
                raw,
                {'operation', 'purpose', 'owner_nonce', 'owner_reply', 'nonce', 'measurement', 'intent'},
                limit=MAX_FRAME,
                schema='kaori.automation.combined_native_decision_reviewer_request.v1',
            )
            operation, purpose = self._PHASES[self.phase]
            owner_nonce, nonce = row['owner_nonce'], row['nonce']
            if (
                (row['operation'], row['purpose']) != (operation, purpose)
                or not _digest(nonce)
                or not _digest(owner_nonce)
                or nonce in self.challenges
                or owner_nonce in self.owner_nonces
            ):
                raise _deny()
            owner_reply = _bytes(row['owner_reply'], maximum=MAX_PACKET)
            now = self.clock()
            if _projection(self.p, _scope(self.value), owner_nonce, owner_reply, now) != self.value.request:
                raise _deny()
            if operation == 'current':
                if row['measurement'] is not None or row['intent'] is not None:
                    raise _deny()
                measured = intent = None
                response = confirm_current(
                    self.p,
                    self.pins,
                    self.roots,
                    self.value,
                    self.key,
                    purpose=purpose,
                    nonce=nonce,
                    owner_nonce=owner_nonce,
                    owner_reply=owner_reply,
                    now=now,
                )
            else:
                measured, intent = _measurement(row['measurement']), _intent(row['intent'])
                if self.candidate is not None and self.candidate != (measured, intent):
                    raise _deny()
                proof = decisions.authorize_combined_native_decision(
                    self.p,
                    self.pins,
                    self.roots,
                    self.value.request,
                    self.value.observation,
                    measured,
                    intent,
                    self.key,
                    purpose=purpose,
                    nonce=nonce,
                    now=now,
                    read_current=lambda: _snapshot(self.value),
                )
                if proof is None:
                    raise _deny()
                self.candidate = measured, intent
                response = approved_wire(ApprovedDecision(self.value, measured, intent, purpose, proof))
            if (
                response is None
                or reviewer_frame(
                    operation, purpose, owner_nonce, owner_reply, nonce=nonce, measured=measured, intent=intent
                )
                != raw
                or not self.binding_current()
                or self.clock() >= _fresh(self.p, self.pins, self.roots, self.value, self.clock())
            ):
                raise _deny()
            self.owner_nonces.add(owner_nonce)
            self.challenges.add(nonce)
            self.phase += 1
            if self.phase == len(self._PHASES):
                self.closed = True
            return response
        except Exception:
            self.closed = True
            raise _deny() from None


def serve_reviewer(
    p,
    pins,
    roots,
    reservation,
    scope,
    reviewer,
    reader,
    writer,
    *,
    binding_current,
    clock=lambda: datetime.now(UTC),
    hold_terminal=False,
):
    if not binding_current():
        raise _deny()
    _send(writer, ready(reservation, scope, 'reviewer'))
    raw = _line(reader)
    if _finish(raw, reservation, scope, 'reviewer', writer):
        return
    value = decode_context(raw, p, pins, roots, reservation=reservation, scope=scope, now=clock())
    if value is None:
        raise _deny()
    session = DecisionReviewerSession(
        p, pins, roots, reservation, scope, value, reviewer, binding_current=binding_current, clock=clock
    )
    _send(
        writer,
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_native_decision_reviewer_bound.v1',
                'context_sha256': sha256(raw).hexdigest(),
            }
        ),
    )
    while not session.closed:
        _send(writer, session.accept(_line(reader)))
    if hold_terminal and not _finish(_line(reader), reservation, scope, 'reviewer', writer):
        raise _deny()


def run_prepared_native_decisions(
    p,
    pins,
    roots,
    value,
    *,
    reviewer_exchange,
    measurement_reader,
    measurement_writer,
    signers,
    read_owner,
    binding_current,
    clock,
    capture_source_archive=False,
):
    """One fixed source-only bridge. All supplied ports are protected role pipes.

    Current readbacks are independently verified before forwarding, retained
    only for that frame, and never substituted for authenticated role proofs.
    A refusal, missing frame, timeout, role drift or duplicate nonce ends
    this attempt; no fallback or second custody signature.
    """
    try:
        if (
            type(capture_source_archive) is not bool
            or type(signers) is not dict
            or set(signers) != {'admission', 'transition'}
            or not binding_current()
        ):
            raise _deny()
        context = context_wire(value)
        fresh = _fresh(p, pins, roots, value, clock())
        seen_owner = {value.owner_nonce}
        seen_challenge = set()

        def current():
            if not binding_current() or clock() >= fresh:
                raise _deny()
            reply = read_owner()
            if reply is None:
                raise _deny()
            nonce, raw = reply
            if nonce in seen_owner or _projection(p, _scope(value), nonce, raw, clock()) != value.request:
                raise _deny()
            seen_owner.add(nonce)
            return nonce, raw

        def review(operation, purpose, nonce, measured=None, intent=None):
            if not _digest(nonce) or nonce in seen_challenge:
                raise _deny()
            seen_challenge.add(nonce)
            owner_nonce, owner_reply = current()
            response = reviewer_exchange(
                reviewer_frame(
                    operation, purpose, owner_nonce, owner_reply, nonce=nonce, measured=measured, intent=intent
                )
            )
            if type(response) is not bytes or not binding_current() or clock() >= fresh:
                raise _deny()
            return response

        def challenges(reader, writer, purpose, count):
            for _ in range(count):
                raw = _line(reader)
                row = _obj(
                    raw,
                    {'context_sha256', 'purpose', 'nonce'},
                    limit=4096,
                    schema='kaori.automation.combined_native_decision_challenge.v1',
                )
                nonce = row['nonce']
                if challenge_wire(value, purpose, nonce) != raw:
                    raise _deny()
                proof = review('current', purpose, nonce)
                if verify_current(proof, p, pins, roots, value, purpose=purpose, nonce=nonce, now=clock()) != _snapshot(
                    value
                ):
                    raise _deny()
                _send(writer, proof)

        if reviewer_exchange(context) != canonical_statement(
            {
                'schema': 'kaori.automation.combined_native_decision_reviewer_bound.v1',
                'context_sha256': sha256(context).hexdigest(),
            }
        ):
            raise _deny()
        _send(measurement_writer, context)
        challenges(measurement_reader, measurement_writer, 'measurement', 2)
        measured = _measurement(
            _obj(
                _line(measurement_reader),
                {'measurement'},
                limit=65536,
                schema='kaori.automation.combined_native_decision_measured.v1',
            )['measurement']
        )

        def read_current():
            current()
            return _snapshot(value)

        intent = decisions.prepare_combined_native_intent(
            p, pins, roots, value.request, value.observation, measured, now=clock(), read_current=read_current
        )
        if intent is None:
            raise _deny()
        signatures = {}
        for purpose in ('admission', 'transition'):
            nonce = secrets.token_hex(32)
            raw = review('authorize', purpose, nonce, measured, intent)
            approved = decode_approved(
                raw, p, pins, roots, reservation=value.reservation, scope=_scope(value), purpose=purpose, now=clock()
            )
            if (
                approved is None
                or approved.context != value
                or approved.measured != measured
                or approved.intent != intent
                or approved.authorization.nonce != nonce
            ):
                raise _deny()
            reader, writer = signers[purpose]
            _send(writer, raw)
            challenges(reader, writer, purpose, 3)
            result = _obj(
                _line(reader),
                {'purpose', 'signature'},
                limit=4096,
                schema='kaori.automation.combined_native_decision_signed.v1',
            )
            if result['purpose'] != purpose:
                raise _deny()
            signature = _bytes(result['signature'], length=64)
            key = pins.admission_root if purpose == 'admission' else pins.transition_root
            Ed25519PublicKey.from_public_bytes(key).verify(
                signature,
                combined_intent_role_statement(
                    json.loads(intent.intent_wire), 'maker' if purpose == 'admission' else 'checker'
                ),
            )
            signatures[purpose] = signature
        authority = decisions.assemble_combined_native_authority(
            p,
            pins,
            roots,
            value.request,
            value.observation,
            measured,
            intent,
            maker_signature=signatures['admission'],
            checker_signature=signatures['transition'],
            now=clock(),
            read_current=read_current,
        )
        if authority is None or not binding_current() or clock() >= fresh:
            raise _deny()
        if capture_source_archive:
            from scripts.devcontainer.combined_source_review_archive import _encode_source_review_archive

            archive = _encode_source_review_archive(p, value.request, value.observation, intent.binding)
            if not binding_current() or clock() >= fresh:
                raise _deny()
            return intent, authority, archive
        return intent, authority
    except Exception:
        return None
