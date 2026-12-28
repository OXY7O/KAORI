"""Private linked worker handoff, isolated database and synthetic transport only."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_material_4800 import material_owner as material_owner
from test_remote_combined_technical_replacement_owner_4800 import replacement_owner as replacement_owner
from test_remote_combined_technical_stream_4800 import _combined, _feed

from app.infrastructure_automation import remote_combined_technical_broker as broker
from app.infrastructure_automation import remote_combined_technical_material as material
from app.infrastructure_automation.remote_combined_technical_session import combined_start_statement
from scripts.devcontainer import worker_combined_technical_session as service


@pytest.mark.parametrize('failure', [None, 'before_broker', 'after_broker', 'during_runner'])
def test_private_worker_links_admission_marker_broker_proof_and_one_signed_result(material_owner, monkeypatch, failure):
    db, values, state, now, start, replacement, plan = material_owner
    binding = values['binding']
    targets = values['targets']
    worker = state[3]
    with db.begin():
        receipt = material.stage_combined_material_use(**values, start=start, now=now + timedelta(seconds=4))
        assert receipt is not None
    assert worker.accept_start(
        combined_start_statement(
            binding,
            start.authority.task_id,
            start.authority,
            start.started_at,
            replacement.started.attempt.consumed.expires_at,
        ),
        start.reviewer_signature,
        read_current=lambda: start.authority,
        now=start.started_at,
    )
    active = [start.authority if failure != 'before_broker' else None]
    calls = []
    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    pin = 'c' * 64
    nonce = 'b' * 64
    key = state[0].evidence.checker_key

    def clock():
        return datetime.now(UTC)

    env = {'FIXTURE_SECRET': 'synthetic'}
    monkeypatch.setattr(
        service, 'os', SimpleNamespace(geteuid=lambda: 1000, getppid=lambda: 1, getpid=lambda: 2, environ=env)
    )
    monkeypatch.setattr(
        service,
        'prepare_combined_technical_source_candidate',
        lambda path: nullcontext(SimpleNamespace(review=state[0].source)),
    )

    def authorize(proof_nonce):
        with db.begin():
            return broker.authorize_combined_material_read(
                **values,
                start=start,
                reviewer_key=state[2],
                project=project,
                broker_public_sha256=pin,
                nonce=proof_nonce,
                now=clock(),
            )

    def collect_material(**kwargs):
        calls.append('broker')
        signed = kwargs['current_authorization'](nonce)
        assert broker.verify_combined_material_read_proof(
            signed,
            binding=binding,
            targets=targets,
            plan=plan,
            receipt=receipt,
            replacement=replacement,
            reviewer_key=key,
            project=project,
            broker_public_sha256=pin,
            nonce=nonce,
            now=clock(),
        )
        if failure == 'after_broker':
            active[0] = None
        return object()  # No credential material read.

    monkeypatch.setattr(service, 'collect_combined_worker_material', collect_material)
    monkeypatch.setattr(service, 'prepare_combined_ephemeral_ssh', lambda *a, **kw: nullcontext(object()))
    inputs = SimpleNamespace(replacement_environment=(('PATH', '/fixture'),))
    monkeypatch.setattr(service, 'prepare_combined_runner_inputs', lambda *a, **kw: nullcontext(inputs))

    def run(_inputs, **kwargs):
        calls.append('runner')
        assert env == {'PATH': '/fixture'}
        assert kwargs['current']() and kwargs['deadline_current']()
        if failure == 'during_runner':
            active[0] = None
        return _feed(_combined()).finish(status='successful', rc=0)

    monkeypatch.setattr(service, 'collect_supervised_combined_native', run)
    args = dict(
        session=worker,
        binding=binding,
        targets=targets,
        task_id=start.authority.task_id,
        source_path='/fixture',
        plan=plan,
        receipt=receipt,
        replacement=replacement,
        reviewer_key=key,
        project=project,
        broker_public_sha256=pin,
        read_current_worker=lambda: active[0],
        current_authorization=authorize,
        clock=clock,
    )
    wire = service.collect_combined_worker_result(**args)
    assert (wire is not None) == (failure is None)
    assert calls == (
        [] if failure == 'before_broker' else ['broker'] if failure == 'after_broker' else ['broker', 'runner']
    )
    assert service.collect_combined_worker_result(**args) is None
