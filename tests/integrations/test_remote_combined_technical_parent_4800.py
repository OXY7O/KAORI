"""One combined parent: actual disposable owners, synthetic protected transport."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_remote_combined_technical_controller_4800 import _start_fixture
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_material_4800 import _plan
from test_remote_combined_technical_replacement_owner_4800 import prepare_replacement_fixture
from test_remote_combined_technical_stream_4800 import _combined, _feed

from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation import remote_combined_technical_material as material
from app.infrastructure_automation import remote_combined_technical_replacement as replacement
from app.infrastructure_automation import remote_combined_technical_stage as stage
from app.infrastructure_automation.remote_combined_technical_session import combined_start_statement
from app.models.job import JobExecution
from app.models.notification import Notification
from scripts.devcontainer import worker_combined_technical_parent as parent

_IMAGE = 'sha256:' + 'a' * 64


def clock():
    return datetime.now(UTC)


class FixturePorts:
    def __init__(self, fixture, monkeypatch, failure):
        self.db, self.values, self.state, self.now = fixture
        self.binding = self.values['binding']
        self.targets = self.values['targets']
        self.monkeypatch = monkeypatch
        self.failure = failure
        self.calls = []

    def read_authority(self):
        return self.state[0]

    def admit(self):
        self.calls.append('admit')
        with self.db.begin():
            self.attempt = ctl.stage_combined_attempt(**self.values, now=clock())
        return parent.CombinedOwnerReply(
            'commit_unknown' if self.failure == 'admission_unknown' else 'committed', self.attempt
        )

    def read_attempt(self):
        with self.db.begin():
            return ctl.current_combined_attempt(**self.values, now=clock())

    def _observation(self, phase, reservation, offer):
        now = clock()
        expires = (
            min(now + timedelta(seconds=60), self.attempt.consumed.expires_at)
            if phase == 'created'
            else now + timedelta(seconds=60)
        )
        observation = parent.CombinedLifecycleObservation(
            phase,
            reservation,
            'c' * 64,
            _IMAGE,
            ('d' if phase == 'created' else 'e') * 64,
            offer,
            now,
            expires,
            b'',
        )
        signature = self.state.observer.sign(
            parent.lifecycle_statement(
                self.binding,
                self.attempt,
                observation,
                observer_ref=self.state[0].evidence.observer_authority_ref,
            )
        )
        return replace(observation, signature=signature)

    def open(self, reservation, attempt):
        self.calls.append('open')
        self.worker, start = _start_fixture(
            self.values, self.state, attempt, clock(), task_id=reservation.task_id, reservation=reservation
        )
        obs = start.observation
        if self.failure == 'invalid_launch':
            obs = replace(obs, worker_image_digest='sha256:' + 'b' * 64)
        return parent.CombinedOpenedWorker(start, obs)

    def start(self, opened):
        self.calls.append('start')
        with self.db.begin():
            started = ctl.stage_combined_worker_start(**self.values, start=opened.start, now=clock())
        start = opened.start
        if started is not None:
            assert self.worker.accept_start(
                combined_start_statement(
                    self.binding,
                    start.authority.task_id,
                    start.authority,
                    start.started_at,
                    self.attempt.consumed.expires_at,
                ),
                start.reviewer_signature,
                read_current=lambda: start.authority,
                now=clock(),
            )
        return parent.CombinedOwnerReply('committed', started)

    def read_started(self, opened):
        if self.failure == 'start_readback_unknown':
            raise RuntimeError('synthetic unverified readback')
        with self.db.begin():
            return ctl.current_combined_worker(**self.values, start=opened.start, now=clock())

    def replace(self, opened, started):
        self.calls.append('replace')
        review, signature, _members = prepare_replacement_fixture(
            self.db,
            self.values,
            self.state,
            self.now,
            self.attempt,
            started,
            self.monkeypatch,
        )
        with self.db.begin():
            self.proof = replacement.stage_combined_credential_replacement(
                **self.values,
                start=opened.start,
                review=review,
                reviewer_signature=signature,
                now=clock(),
            )
        assert self.proof is not None
        self.state[0] = replace(self.state[0], replacement_evidence=self.proof)
        self.plan = _plan(self.values, self.proof, self.now, self.state)
        self.monkeypatch.setattr(material, 'resolve_current_combined_material_plan', lambda **kwargs: self.plan)
        return parent.CombinedOwnerReply('committed', self.proof)

    def read_replacement(self, _opened):
        with self.db.begin():
            readback = replacement.current_combined_replacement(
                binding=self.binding,
                targets=self.targets,
                authority=self.state[0],
                proof=self.proof,
                now=clock(),
            )
        return self.proof if readback is not None else None

    def material(self, opened, _replacement):
        self.calls.append('material')
        with self.db.begin():
            receipt = material.stage_combined_material_use(**self.values, start=opened.start, now=clock())
        return parent.CombinedOwnerReply(
            'commit_unknown' if self.failure == 'material_unknown' else 'committed', receipt
        )

    def read_material(self, opened):
        with self.db.begin():
            return material.current_combined_material_use(**self.values, start=opened.start, now=clock())

    def collect(self, opened, _plan, _receipt, _replacement):
        self.calls.append('collect')
        if self.failure == 'collection_refused':
            return None
        return self.worker.finish(
            _feed(_combined()).finish(status='successful', rc=0),
            read_current=lambda: opened.start.authority,
            clock=clock,
        )

    def remove(self, reservation, opened):
        self.calls.append('remove')
        self.worker.discard()
        observation = self._observation('removed', reservation, opened.start.offer.public_key)
        if self.failure == 'removal_refused':
            return replace(observation, signature=b'bad')
        return observation

    def commit_result(self, opened, receipt, wire, removal):
        self.calls.append('commit')
        if self.failure == 'owner_removal_drift':
            removal = replace(removal, signature=b'foreign')
        created = opened.observation
        if self.failure == 'owner_created_drift':
            # A different independently signed capture is still not the
            # original immutable committed start.
            created = replace(created, native_capture_ref='f' * 64)
            created = replace(
                created,
                signature=self.state.observer.sign(
                    parent.lifecycle_statement(
                        self.binding, self.attempt, created, observer_ref=self.state[0].evidence.observer_authority_ref
                    )
                ),
            )

        authority = stage.CombinedTechnicalStageAuthority(
            self.proof.review.predecessor.context,
            self.binding.attempt_authority_fingerprint,
            opened.start.authority,
            opened.start.reviewer_signature,
            self.state[0].source,
            self.state[0],
            opened.start,
            receipt,
        )
        with self.db.begin():
            job_id = self.db.execute(
                select(JobExecution.id).where(JobExecution.public_id == self.binding.job_public_id)
            ).scalar_one()
            fingerprint = stage.stage_closed_combined_technical_result(
                job_id=job_id,
                task_id=opened.start.authority.task_id,
                binding=self.binding,
                targets=self.targets,
                wire=wire,
                created=created,
                removed=removal,
                expected_worker_image_digest=_IMAGE,
                read_current_authority=lambda: authority,
            )
        return parent.CombinedOwnerReply(
            'commit_unknown' if self.failure == 'result_unknown' else 'committed', fingerprint
        )

    def read_result(self, fingerprint):
        with self.db.begin():
            job = self.db.execute(
                select(JobExecution).where(JobExecution.public_id == self.binding.job_public_id)
            ).scalar_one()
            if job.status != 'partially_succeeded' or job.result_type != stage.COMBINED_TECHNICAL_RESULT_TYPE:
                return None
            if (
                job.result_summary_json['result_fingerprint'] != fingerprint
                or job.result_summary_json['full_preflight_verified'] is not False
            ):
                return None
            return parent.CombinedCommittedResult(job.public_id, fingerprint)


@pytest.mark.parametrize(
    'failure,expected,sequence',
    [
        (None, 'partial_recorded', ['admit', 'open', 'start', 'replace', 'material', 'collect', 'remove', 'commit']),
        ('admission_unknown', 'reconciliation_required', ['admit']),
        ('invalid_launch', 'reconciliation_required', ['admit', 'open', 'remove']),
        ('start_readback_unknown', 'reconciliation_required', ['admit', 'open', 'start', 'remove']),
        ('material_unknown', 'reconciliation_required', ['admit', 'open', 'start', 'replace', 'material', 'remove']),
        ('collection_refused', 'incomplete', ['admit', 'open', 'start', 'replace', 'material', 'collect', 'remove']),
        (
            'removal_refused',
            'reconciliation_required',
            ['admit', 'open', 'start', 'replace', 'material', 'collect', 'remove'],
        ),
        (
            'owner_removal_drift',
            'reconciliation_required',
            ['admit', 'open', 'start', 'replace', 'material', 'collect', 'remove', 'commit'],
        ),
        (
            'owner_created_drift',
            'reconciliation_required',
            ['admit', 'open', 'start', 'replace', 'material', 'collect', 'remove', 'commit'],
        ),
        (
            'result_unknown',
            'reconciliation_required',
            ['admit', 'open', 'start', 'replace', 'material', 'collect', 'remove', 'commit'],
        ),
    ],
)
def test_one_parent_transaction_chain_no_retry_and_exact_local_cleanup(
    controller, monkeypatch, failure, expected, sequence
):
    ports = FixturePorts(controller, monkeypatch, failure)
    reservation = parent.CombinedLaunchReservation(str(uuid4()), 'b' * 64)
    result = parent.run_combined_preflight(
        ports.binding, ports.targets, reservation, ports, worker_image_digest=_IMAGE, clock=clock
    )
    assert result.status == expected
    assert ports.calls == sequence
    assert result.execution_authorized is False and result.full_preflight_verified is False
    with ports.db.begin():
        job = ports.db.execute(
            select(JobExecution).where(JobExecution.public_id == ports.binding.job_public_id)
        ).scalar_one()
        assert (job.status == 'partially_succeeded') == (failure is None or failure == 'result_unknown')
        if failure is None:
            assert result.local_removed and result.result_fingerprint == job.result_summary_json['result_fingerprint']
            rows = (
                ports.db.execute(
                    select(Notification).where(Notification.event_type == stage.COMBINED_TECHNICAL_RESULT_EVENT)
                )
                .scalars()
                .all()
            )
            audit = next(row for row in rows if row.metadata_json.get('job_execution_id') == job.id)
            assert len(audit.metadata_json['local_worker_removal_ref']) == 64
            assert job.result_summary_json['remote_cessation_verified'] is False


@pytest.mark.parametrize('fault', [None, 'appointment', 'publication', 'absent', 'provider-cleanup'])
def test_optional_native_witness_lifecycle_is_bounded_and_publication_uncertainty_stops_commit(
    controller, monkeypatch, fault
):
    ports = FixturePorts(controller, monkeypatch, None)

    class Witnesses:
        def prepare(self, binding, targets, opened, started, current):
            assert current().replacement_evidence is not None
            assert binding == ports.binding and targets == ports.targets
            ports.calls.append('witness-prepare')
            if fault in ('appointment', 'provider-cleanup'):
                raise RuntimeError('fixture refusal')
            return None if fault == 'absent' else 'fixture-appointment'

        def complete(self, prepared, wire):
            assert ports.calls[-1] == 'remove'
            assert prepared == (None if fault == 'absent' else 'fixture-appointment')
            assert type(wire) is bytes
            ports.calls.append('witness-publish')
            if fault == 'publication':
                raise RuntimeError('fixture uncertain publication')
            return None

        def abort(self):
            ports.calls.append('witness-abort')
            return fault != 'provider-cleanup'

    result = parent.run_combined_preflight(
        ports.binding,
        ports.targets,
        parent.CombinedLaunchReservation(str(uuid4()), 'b' * 64),
        ports,
        worker_image_digest=_IMAGE,
        clock=clock,
        witness_coordinator=Witnesses(),
    )
    assert result.execution_authorized is result.full_preflight_verified is False
    assert ports.calls.count('witness-prepare') == 1
    assert ports.calls.count('remove') == 1
    assert result.local_removed
    if fault in ('appointment', 'provider-cleanup'):
        assert ports.calls.count('witness-abort') == 1
        assert result.status == ('reconciliation_required' if fault == 'provider-cleanup' else 'incomplete')
        assert result.stage == 'witness-appointment'
        assert 'material' not in ports.calls and 'commit' not in ports.calls
    elif fault == 'publication':
        assert result.status == 'reconciliation_required' and result.stage == 'witness-publication'
        assert 'witness-abort' in ports.calls and 'commit' not in ports.calls
    else:
        assert result.status == 'partial_recorded'
        assert ports.calls[-4:] == ['collect', 'remove', 'witness-publish', 'commit']
    with ports.db.begin():
        job = ports.db.execute(
            select(JobExecution).where(JobExecution.public_id == ports.binding.job_public_id)
        ).scalar_one()
        assert (job.status == 'partially_succeeded') == (fault in (None, 'absent'))
