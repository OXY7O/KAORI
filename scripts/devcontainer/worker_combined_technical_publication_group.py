"""Source-only fixed writer/readback group on the same consumed v4 attempt.

Prewarm both isolated roles before consuming; exact root writer mount and
nonroot readonly reader are independently inspected. No live registration or
path choice; an uncertain write is always reconciliation, never retried.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import timedelta

from scripts.devcontainer.worker_authority_principals import parse_appointment
from scripts.devcontainer.worker_combined_technical_authority import MountedCombinedAuthority
from scripts.devcontainer.worker_combined_technical_prepared_group import (
    PreparedCombinedRoleGroup,
    _deny,
    _FramedKeyPipe,
)
from scripts.devcontainer.worker_combined_technical_publication_role import (
    NONCE_LABEL,
    ROLES,
    publication_role_args,
    qualify_publication_role,
    readback_ready,
    readback_request,
)
from scripts.devcontainer.worker_combined_technical_writer import CombinedPublicationOutcome
from scripts.devcontainer.worker_combined_technical_writer_transport import (
    MAX_FRAME,
    collect_publication_owner_reply,
    decode_publication,
    finished,
    ready,
    run_prepared_publication,
)
from scripts.devcontainer.worker_result_process import ResultPipe


class PreparedPublicationGroup(PreparedCombinedRoleGroup):
    roles = ROLES
    nonce_label = NONCE_LABEL

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pipes = {}
        self.used = False
        self.finished = False

    def _role_args(self, role):
        return publication_role_args(self.bound, self.reservation, role)

    def _qualified(self, role, row, phase):
        return qualify_publication_role(
            self.bound, self.reservation, role, self.ids[role], self.image_env, row, phase=phase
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
                expected = ready(self.reservation) if role == 'writer' else readback_ready(self.reservation)
                if self.pipes[role].receive(deadline) != json.loads(expected):
                    raise _deny()
            self._check('running')
            self._remaining(deadline)
            self.started = True
        except Exception:
            self.failed = True
            raise _deny() from None

    def run(self, owner_group, value, *, read_pins):
        if (
            self.used
            or not self.binding_current()
            or type(owner_group) is not PreparedCombinedRoleGroup
            or owner_group.bound is not self.bound
            or owner_group.reservation != self.reservation
            or owner_group.request_fingerprint != self.request_fingerprint
            or not owner_group.request_bound
            or owner_group.exchange_deadline is not None
            or type(value) is not MountedCombinedAuthority
            or value.reservation != self.reservation
        ):
            return CombinedPublicationOutcome('refused')
        self.used = True
        attempted = False
        try:
            p = parse_appointment(self.bound.appointment)
            pinset = read_pins()
            if pinset is None:
                raise _deny()
            pins, roots = pinset
            deadline = min(value.attempt.consumed.expires_at, self.clock() + timedelta(seconds=30))
            self._remaining(deadline)
            owner_group.exchange_deadline = deadline
            pipes = {role: _FramedKeyPipe(pipe, deadline) for role, pipe in self.pipes.items()}

            def current():
                return (
                    self.binding_current()
                    and owner_group.binding_current()
                    and read_pins() == pinset
                    and self.clock() < deadline
                )

            def review(raw):
                return owner_group.exchange('combined-publication-review', raw, 20, json.loads(raw)['nonce'])

            def read_owner():
                return collect_publication_owner_reply(
                    self.bound, value, read_pins=read_pins, clock=self.clock, exchange=owner_group.exchange
                )

            def readback():
                pipe = pipes['readback']
                pipe.write(readback_request(value) + b'\n')
                raw = pipe.readline(MAX_FRAME + 2)[:-1]
                return decode_publication(raw, p, pins, roots, reservation=self.reservation, now=self.clock())

            attempted = True
            result = run_prepared_publication(
                p,
                pins,
                roots,
                value,
                reviewer_exchange=review,
                writer_reader=pipes['writer'],
                writer_writer=pipes['writer'],
                read_owner=read_owner,
                readback=readback,
                binding_current=current,
                clock=self.clock,
            )
            if result.status != 'published' or not current():
                self.failed = True
                return result if result.status != 'published' else CombinedPublicationOutcome('reconciliation_required')
            self.finished = True
            return result
        except Exception:
            self.failed = True
            return CombinedPublicationOutcome('reconciliation_required' if attempted else 'refused')
        finally:
            owner_group.exchange_deadline = None

    def _finish_running(self, role, deadline):
        if (not self.used or self.finished) and not self.failed:
            pipe = self.pipes[role]
            pipe.send({'finish': asdict(self.reservation)}, deadline)
            if pipe.receive(deadline) != json.loads(finished(self.reservation, role)) or not pipe.finish(deadline):
                raise _deny()
