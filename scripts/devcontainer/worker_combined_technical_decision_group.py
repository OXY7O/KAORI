"""Source-only host supervisor for four prewarmed native decision roles.

Exact role containers have a distinct reservation label namespace. The
protected owner group is independently bound to the same current request;
each reviewer challenge obtains a new typed owner readback. Nothing here is
registered with a live operator, creates approval or grants host access.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import timedelta

from app.infrastructure_automation.remote_result_handoff import _timestamp
from scripts.devcontainer.worker_authority_principals import parse_appointment
from scripts.devcontainer.worker_combined_technical_decision_role import (
    NONCE_LABEL,
    ROLES,
    decision_role_args,
    qualify_decision_role,
)
from scripts.devcontainer.worker_combined_technical_decision_transport import (
    MAX_FRAME,
    DecisionContext,
    _fresh,
    finished,
    ready,
    run_prepared_native_decisions,
)
from scripts.devcontainer.worker_combined_technical_decisions import CombinedNativeRequest
from scripts.devcontainer.worker_combined_technical_prepared_group import (
    PreparedCombinedRoleGroup,
    _deny,
    _FramedKeyPipe,
)
from scripts.devcontainer.worker_combined_technical_request_transport import collect_current_combined_request
from scripts.devcontainer.worker_result_process import ResultPipe


class PreparedNativeDecisionGroup(PreparedCombinedRoleGroup):
    roles = ROLES
    nonce_label = NONCE_LABEL

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.scope = {'request_fingerprint': self.request_fingerprint}
        self.pipes = {}
        self.used = False
        self.finished = False

    def _role_args(self, role):
        return decision_role_args(self.bound, self.reservation, self.request_fingerprint, role)

    def _qualified(self, role, row, phase):
        return qualify_decision_role(
            self.bound,
            self.reservation,
            self.request_fingerprint,
            role,
            self.ids[role],
            self.image_env,
            row,
            phase=phase,
        )

    def start(self, deadline):
        if not self.created or self.started or self.failed or self.closed:
            raise _deny()
        try:
            self._check('created')
            for role in self.roles:
                self._remaining(deadline)
                self.bound.require_current()
                identifier = self.ids[role]
                if not self._qualified(role, self._rows((identifier,))[identifier], 'created'):
                    raise _deny()
                process = self.attach(identifier)
                self.processes[role] = process
                self.pipes[role] = ResultPipe(process, frame_max=MAX_FRAME + 1)
            for role in self.roles:
                self._remaining(deadline)
                if self.pipes[role].receive(deadline) != json.loads(ready(self.reservation, self.scope, role)):
                    raise _deny()
            self._check('running')
            self._remaining(deadline)
            self.started = True
        except Exception:
            self.failed = True
            raise _deny() from None

    def run(self, owner_group, observation, *, read_pins):
        if (
            self.used
            or not self.binding_current()
            or type(owner_group) is not PreparedCombinedRoleGroup
            or owner_group.bound is not self.bound
            or owner_group.reservation != self.reservation
            or owner_group.request_fingerprint != self.request_fingerprint
            or not owner_group.request_bound
            or owner_group.exchange_deadline is not None
        ):
            return None
        self.used = True
        try:
            p = parse_appointment(self.bound.appointment)
            pinset = read_pins()
            if pinset is None:
                raise _deny()
            pins, roots = pinset
            deadline = min(
                observation.paired.measured_at + timedelta(seconds=60),
                observation.worker_registry.expires_at,
                observation.ee_registry.expires_at,
                *(
                    _timestamp(json.loads(proof.statement)['expires_at'])
                    for proof in (observation.observer_proof, *observation.registry_proofs)
                ),
            )
            self._remaining(deadline)
            owner_group.exchange_deadline = deadline

            def current():
                return (
                    self.binding_current()
                    and owner_group.binding_current()
                    and read_pins() == pinset
                    and self.clock() < deadline
                )

            def read_owner():
                if not current():
                    return None
                captured = []
                projection = collect_current_combined_request(
                    self.bound,
                    self.scope,
                    clock=self.clock,
                    exchange=owner_group.exchange,
                    capture_current=lambda nonce, raw: captured.append((nonce, raw)),
                )
                if projection is None or len(captured) != 1 or not current():
                    return None
                return captured[0], projection

            initial = read_owner()
            if initial is None:
                raise _deny()
            (nonce, raw), projection = initial
            request = CombinedNativeRequest(projection.source, projection.target, projection.decision)
            value = DecisionContext(self.reservation, nonce, raw, request, observation)
            deadline = min(deadline, _fresh(p, pins, roots, value, self.clock()))
            owner_group.exchange_deadline = deadline
            pipes = {role: _FramedKeyPipe(pipe, deadline) for role, pipe in self.pipes.items()}

            def review(raw):
                pipe = pipes['reviewer']
                pipe.write(raw + b'\n')
                return pipe.readline(MAX_FRAME + 2)[:-1]

            def owner():
                value = read_owner()
                return value[0] if value else None

            result = run_prepared_native_decisions(
                p,
                pins,
                roots,
                value,
                reviewer_exchange=review,
                measurement_reader=pipes['measurement'],
                measurement_writer=pipes['measurement'],
                signers={role: (pipes[role], pipes[role]) for role in ('admission', 'transition')},
                read_owner=owner,
                binding_current=current,
                clock=self.clock,
            )
            if result is None or not current():
                raise _deny()
            self.finished = True
            return result
        except Exception:
            self.failed = True
            return None
        finally:
            owner_group.exchange_deadline = None

    def _finish_running(self, role, deadline):
        if (not self.used or self.finished) and not self.failed:
            pipe = self.pipes[role]
            pipe.send({'finish': asdict(self.reservation)}, deadline)
            if pipe.receive(deadline) != json.loads(finished(self.reservation, self.scope, role)) or not pipe.finish(
                deadline
            ):
                raise _deny()
