"""Source-only host supervisor for four prewarmed native decision roles.

Exact role containers have a distinct reservation label namespace. The
protected owner group is independently bound to the same current request;
each reviewer challenge obtains a new typed owner readback. Nothing here is
registered with a live operator, creates approval or grants host access.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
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

    def __init__(self, *args, public_release, **kwargs):
        from scripts.devcontainer.worker_combined_technical_public_release import CombinedPublicRelease

        super().__init__(*args, **kwargs)
        if (
            type(public_release) is not CombinedPublicRelease
            or public_release.bound is not self.bound
            or public_release.reservation != self.reservation
        ):
            raise _deny()
        self.public_release = public_release
        self.scope = {'request_fingerprint': self.request_fingerprint}
        self.pipes = {}
        self.used = False
        self.finished = False
        self.captured_observation = None
        self.capture_attempted = False
        self.source_review_archive = None

    def _role_args(self, role):
        return decision_role_args(
            self.bound,
            self.reservation,
            self.request_fingerprint,
            role,
            release_digest=self.public_release.digest if role == 'measurement' else None,
        )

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
            release_digest=self.public_release.digest if role == 'measurement' else None,
        )

    def create(self, deadline):
        if not self.public_release.current():
            raise _deny()
        return super().create(deadline)

    def binding_current(self):
        return self.public_release.prepared and not self.public_release.closed and super().binding_current()

    def start(self, deadline):
        if not self.public_release.current() or not self.created or self.started or self.failed or self.closed:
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

    def capture_observation(self, owner_group, registry, worker_nonce, ee_nonce, *, read_pins):
        from scripts.devcontainer import worker_authority_observation as obs
        from scripts.devcontainer.worker_combined_technical_decision_transport import DecisionContext, _fresh
        from scripts.devcontainer.worker_combined_technical_observation_transport import (
            decode_observation,
            pair_scope,
            paired_request,
            registry_pair,
        )

        if (
            self.capture_attempted
            or not self.binding_current()
            or type(owner_group) is not PreparedCombinedRoleGroup
            or owner_group.bound is not self.bound
            or owner_group.reservation != self.reservation
            or not owner_group.request_bound
            or owner_group.exchange_deadline is not None
        ):
            return None
        self.capture_attempted = True
        try:
            p = parse_appointment(self.bound.appointment)
            pinset = read_pins()
            if pinset is None:
                raise _deny()
            release = obs.read_worker_release(Path('/workspace/kaori'))
            selected = obs.selected_ee_release()
            reg = registry_pair(
                registry, p, release, selected, worker_nonce=worker_nonce, ee_nonce=ee_nonce, now=self.clock()
            )
            if reg is None:
                raise _deny()
            wp, worker, ep, ee = reg
            deadline = min(
                worker.expires_at,
                ee.expires_at,
                *(_timestamp(json.loads(proof.statement)['expires_at']) for proof in (wp, ep)),
            )
            self._remaining(deadline)
            owner_group.exchange_deadline = deadline
            captured = []
            projection = collect_current_combined_request(
                self.bound,
                self.scope,
                clock=self.clock,
                exchange=owner_group.exchange,
                capture_current=lambda n, w: captured.append((n, w)),
            )
            if projection is None or len(captured) != 1:
                raise _deny()
            request = CombinedNativeRequest(projection.source, projection.target, projection.decision)
            nonce, raw = captured[0]
            challenge = secrets.token_hex(32)
            capture = obs.capture_paired_observer(p.project, release, ee, scope=pair_scope(request), clock=self.clock)
            deadline = min(deadline, request.decision.expires_at, request.target.expires_at)
            self._remaining(deadline)
            if not self.binding_current() or not owner_group.binding_current() or read_pins() != pinset:
                raise _deny()
            pipe = self.pipes['measurement']
            pipe.send(
                json.loads(paired_request(nonce, raw, registry, worker_nonce, ee_nonce, challenge, capture)), deadline
            )
            value = decode_observation(canonical_statement(pipe.receive(deadline)))
            if value is None or (
                value.worker_registry,
                value.ee_registry,
                value.registry_proofs,
                value.registry_nonces,
                value.observer_nonce,
            ) != (worker, ee, (wp, ep), (worker_nonce, ee_nonce), challenge):
                raise _deny()
            _fresh(p, *pinset, DecisionContext(self.reservation, nonce, raw, request, value), self.clock())
            if not self.binding_current() or read_pins() != pinset:
                raise _deny()
            self.captured_observation = value
            return value
        except Exception:
            self.failed = True
            return None
        finally:
            owner_group.exchange_deadline = None

    def run(self, owner_group, observation, *, read_pins):
        if (
            self.used
            or self.captured_observation is None
            or self.captured_observation != observation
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

            capture = self.bound.full_native_preparation is not None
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
                capture_source_archive=capture,
            )
            if result is None or not current():
                raise _deny()
            if capture:
                intent, authority, source_archive = result
                if type(source_archive) is not bytes:
                    raise _deny()
                self.source_review_archive = source_archive
                self.captured_observation = None
                result = intent, authority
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
