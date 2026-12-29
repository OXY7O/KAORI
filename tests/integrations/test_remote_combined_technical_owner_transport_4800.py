"""Isolated owner admission commit/readback; no live transport registration or worker."""

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native

from app.bootstrap import combined_technical_owner_operator as owner
from app.infrastructure_automation.remote_combined_technical_admission import combined_intent_role_statement
from app.models.job import JobExecution
from scripts.devcontainer import worker_combined_technical_decisions as decisions
from scripts.devcontainer import worker_combined_technical_owner_transport as transport


def clock():
    return datetime.now(UTC)


@pytest.fixture
def candidate(native, monkeypatch):
    controller, keys, p, pins, roots, req, obs, current, _ = native
    session, values, state, _ = controller
    measured = decisions.prepare_combined_native_measurement(
        p, pins, roots, req, obs, keys['observer'], now=clock(), read_current=current
    )
    intent = decisions.prepare_combined_native_intent(
        p, pins, roots, req, obs, measured, now=clock(), read_current=current
    )
    assert intent is not None
    value = json.loads(intent.intent_wire)
    authority = decisions.assemble_combined_native_authority(
        p,
        pins,
        roots,
        req,
        obs,
        measured,
        intent,
        maker_signature=keys['admission'].sign(combined_intent_role_statement(value, 'maker')),
        checker_signature=keys['transition'].sign(combined_intent_role_statement(value, 'checker')),
        now=clock(),
        read_current=current,
    )
    assert authority is not None
    monkeypatch.setattr(owner, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(owner, 'begin_security_review_transaction', lambda: session.begin())
    monkeypatch.setattr(owner, 'review_combined_technical_source_candidate', lambda path: req.source)
    return session, p, pins, roots, req, authority, intent, keys


@pytest.mark.parametrize(
    'fault', [None, 'wrong-role', 'bad-signature', 'wrong-pin', 'commit-unknown', 'postcommit-drift', 'foreign-target']
)
def test_owner_commits_once_and_independently_reloads(candidate, monkeypatch, fault):
    session, p, pins, roots, req, authority, intent, keys = candidate
    raw = owner.admission_request_wire('consume', intent.binding, req.target.targets, authority)
    nonce = '9' * 64

    def inputs():
        return pins, roots

    proof = transport.prove_admission_owner(
        p,
        keys['observer'] if fault == 'wrong-role' else keys['reviewer'],
        raw=raw,
        nonce=nonce,
        now=clock(),
        read_pins=inputs,
    )
    if fault == 'wrong-role':
        assert proof is None
        return
    assert proof is not None
    if fault == 'bad-signature':
        proof = replace(proof, signature=b'x' * 64)
    if fault == 'wrong-pin':

        def inputs():
            return pins, (b'0' * 32, *roots[1:])

    if fault == 'foreign-target':
        mutant = replace(req.target.targets[0], asset_id='foreign')
        raw = owner.admission_request_wire('consume', intent.binding, (mutant, *req.target.targets[1:]), authority)
    if fault == 'commit-unknown':

        def fail_commit():
            raise RuntimeError('synthetic commit ambiguity')

        monkeypatch.setattr(session, 'commit', fail_commit)
    if fault == 'postcommit-drift':
        original = owner.current_combined_attempt
        calls = 0

        def readback(**kw):
            nonlocal calls
            calls += 1
            return original(**kw) if calls == 1 else None

        monkeypatch.setattr(owner, 'current_combined_attempt', readback)
    packet = transport.admission_owner_packet(raw, proof)
    outcome = transport.execute_admission_owner(
        p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=packet, read_pins=inputs
    )
    decoded = transport.decode_admission_outcome(
        outcome, p, raw, nonce=nonce, now=clock(), read_pins=lambda: (pins, roots)
    )
    assert not session.in_transaction()
    if fault in ('bad-signature', 'wrong-pin', 'foreign-target'):
        assert decoded is None or decoded.status == 'refused'
    else:
        assert decoded is not None
        assert decoded.status == (
            'commit-unknown'
            if fault == 'commit-unknown'
            else 'committed-unverified'
            if fault == 'postcommit-drift'
            else 'committed'
        )
    if fault == 'commit-unknown':
        monkeypatch.undo()
    with session.begin():
        job = session.execute(
            select(JobExecution).where(JobExecution.public_id == intent.binding.job_public_id)
        ).scalar_one_or_none()
        assert (job is not None) == (fault in (None, 'postcommit-drift'))
        if job:
            assert job.status == 'queued' and job.celery_task_id is None
    if fault is None:
        # Exact read-only operation must confirm committed attempt; replay
        # of the consume request cannot create a second job or marker.
        read_raw = owner.admission_request_wire('read', intent.binding, req.target.targets, authority)
        read_nonce = '8' * 64
        read_proof = transport.prove_admission_owner(
            p, keys['reviewer'], raw=read_raw, nonce=read_nonce, now=clock(), read_pins=inputs
        )
        assert read_proof is not None
        read = transport.execute_admission_owner(
            p,
            ('1' * 64, '2' * 64, p.review_root, p.runtime_root),
            nonce=read_nonce,
            raw=transport.admission_owner_packet(read_raw, read_proof),
            read_pins=inputs,
        )
        actual = transport.decode_admission_outcome(read, p, read_raw, nonce=read_nonce, now=clock(), read_pins=inputs)
        assert actual is not None and actual.status == 'current' and actual.value == decoded.value
        replay = transport.execute_admission_owner(
            p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=packet, read_pins=inputs
        )
        refused = transport.decode_admission_outcome(replay, p, raw, nonce=nonce, now=clock(), read_pins=inputs)
        assert refused is not None and refused.status == 'refused'


@pytest.mark.parametrize('fault', [None, 'lost-response', 'binding-drift-after', 'invalid-proof', 'wrong-binding'])
def test_parent_owner_dispatch_never_retries_after_unknown_commit(candidate, monkeypatch, fault):
    import secrets

    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
    from scripts.devcontainer.worker_authority_principals import _encode
    from scripts.devcontainer.worker_ledger_transport import encode_read_proof

    session, p, pins, roots, req, authority, intent, keys = candidate
    raw = owner.admission_request_wire('consume', intent.binding, req.target.targets, authority)
    nonce = '9' * 64
    monkeypatch.setattr(secrets, 'token_hex', lambda count: nonce)
    calls = []
    checks = []

    def current():
        checks.append(True)
        if fault == 'binding-drift-after' and len(checks) > 2:
            raise ValueError('fixture deployment changed')

    bound = BoundLedger(
        p.project,
        p.cluster,
        p.source_revision,
        'b' * 40 if fault == 'wrong-binding' else p.source_revision,
        pins.image,
        '/workspace/kaori',
        p.connection_id,
        1,
        {},
        _encode(p),
        b'',
        b'',
        current,
    )

    def inputs():
        return pins, roots

    def exchange(op, body, timeout, actual_nonce):
        assert actual_nonce == nonce
        calls.append(op)
        if op == 'combined-owner-prove':
            proof = transport.prove_admission_owner(
                p, keys['reviewer'], raw=body, nonce=nonce, now=clock(), read_pins=inputs
            )
            assert proof is not None and timeout == 20
            return encode_read_proof(replace(proof, signature=b'0' * 64) if fault == 'invalid-proof' else proof)
        assert op == 'combined-owner-run' and timeout == 40
        result = transport.execute_admission_owner(
            p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=body, read_pins=inputs
        )
        return None if fault == 'lost-response' else result

    outcome = transport.invoke_combined_admission_owner(bound, raw, clock=clock, read_pins=inputs, exchange=exchange)
    assert outcome.status == (
        'committed'
        if fault is None
        else 'commit-unknown'
        if fault == 'lost-response'
        else 'committed-unverified'
        if fault == 'binding-drift-after'
        else 'refused'
    )
    assert calls == (
        []
        if fault == 'wrong-binding'
        else ['combined-owner-prove']
        if fault == 'invalid-proof'
        else ['combined-owner-prove', 'combined-owner-run']
    )
    assert not session.in_transaction()
    with session.begin():
        result = session.execute(
            select(JobExecution).where(JobExecution.public_id == intent.binding.job_public_id)
        ).scalar_one_or_none()
        assert (result is not None) == (fault not in ('invalid-proof', 'wrong-binding'))


@pytest.mark.parametrize('role', ['combined-owner', 'combined-start', 'combined-post'])
def test_fixed_owner_jobs_mount_only_public_pins_and_separate_db(candidate, role):
    from scripts.devcontainer.worker_authority_ledger_launcher import ledger_job

    _, p, pins, _, _, _, _, _ = candidate
    common = dict(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        native_source=p.source_revision,
        image=pins.image,
        checkout='/workspace/kaori',
        connection_id=p.connection_id,
        nonce='9' * 64,
    )
    scope = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    signer = ledger_job(**common, operation=role + '-prove', db_version=None, review_scope=None)
    reader = ledger_job(**common, operation=role + '-run', db_version=1, review_scope=scope)
    for command in (signer, reader):
        assert any('/runtime-authority-input/intake.json' in arg and 'readonly' in arg for arg in command)
        assert any('/runtime-authority-input/public-pins.json' in arg and 'readonly' in arg for arg in command)
        assert sum('target=/run/kaori/automation-worker-authority,' in arg for arg in command) == 1
        assert not any('/ssh-material-broker/' in arg or 'custody-role/identity' in arg for arg in command)
    assert 'none' in signer and any('/principal-role/identity.pem' in arg for arg in signer)
    assert not any('setup-db' in arg or 'remote-combined-technical-source' in arg for arg in signer)
    assert any('/setup-db/postgresql-runtime.json' in arg for arg in reader)
    assert any('remote-combined-technical-source' in arg and 'readonly' in arg for arg in reader)
    assert not any('/principal-role/identity.pem' in arg for arg in reader)
    if role == 'combined-post':
        review = ledger_job(**common, operation='combined-post-review', db_version=None, review_scope=None)
        assert 'none' in review and any('/principal-role/identity.pem' in arg for arg in review)
        assert not any(
            'setup-db' in arg or 'worker-authority-custody/' in arg or 'remote-combined-technical-source' in arg
            for arg in review
        )
