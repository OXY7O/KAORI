"""Full post-start owner wire chain with disposable PostgreSQL only.

Synthetic upstream issuer/host evidence, actual six revision and marker/terminal writes.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native
from test_remote_combined_technical_key_owner_4800 import opened as opened
from test_remote_combined_technical_material_4800 import _plan
from test_remote_combined_technical_owner_transport_4800 import candidate as candidate
from test_remote_combined_technical_replacement_owner_4800 import prepare_replacement_fixture
from test_remote_combined_technical_start_owner_4800 import ready as ready
from test_remote_combined_technical_stream_4800 import _combined, _feed

from app.bootstrap import combined_technical_poststart_operator as owner
from app.bootstrap.combined_technical_owner_operator import CombinedAdmissionRequest
from app.bootstrap.combined_technical_start_operator import CombinedStartOwnerRequest
from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation import remote_combined_technical_material as material
from app.infrastructure_automation import remote_combined_technical_transport as worker_transport
from app.infrastructure_automation.remote_combined_technical_lifecycle import lifecycle_statement
from app.infrastructure_automation.remote_combined_technical_session import combined_start_statement
from app.models.job import JobExecution
from app.models.notification import Notification
from app.models.scope_access import ScopeAccessPolicy
from scripts.devcontainer import worker_combined_technical_poststart_transport as transport
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_authority_principals import _encode
from scripts.devcontainer.worker_ledger_transport import encode_read_proof


def clock():
    return datetime.now(UTC)


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'wrong-replacement',
        'replacement-unknown',
        'wrong-material',
        'material-unknown',
        'foreign-closure',
        'result-lost-reply',
        'terminal-audit-drift',
        'witness-bundle',
        'witness-disappeared',
        'terminal-archive',
    ],
)
def test_combined_poststart_owner_chain_no_fallback(ready, monkeypatch, fault):
    candidate, context, start, worker, args = ready
    session, p, pins, roots, req, authority, intent, keys = candidate
    with session.begin():
        started = ctl.stage_combined_worker_start(**args, start=start, now=clock())
        assert started is not None
    assert worker.accept_start(
        combined_start_statement(
            intent.binding,
            start.authority.task_id,
            start.authority,
            start.started_at,
            started.attempt.consumed.expires_at,
        ),
        start.reviewer_signature,
        read_current=lambda: start.authority,
        now=clock(),
    )
    state = [authority, keys['runtime'], keys['reviewer']]
    review, sig, members = prepare_replacement_fixture(
        session, args, state, clock(), started.attempt, started, monkeypatch
    )
    basis = CombinedStartOwnerRequest(
        'read-start',
        CombinedAdmissionRequest('read', intent.binding, req.target.targets, authority),
        context.mounted.attempt,
        start,
    )
    monkeypatch.setattr(owner, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(owner, 'begin_security_review_transaction', lambda: session.begin())
    monkeypatch.setattr(owner, 'review_combined_technical_source_candidate', lambda path: req.source)
    bound = BoundLedger(
        p.project,
        p.cluster,
        p.source_revision,
        p.source_revision,
        pins.image,
        '/workspace/kaori',
        p.connection_id,
        1,
        {},
        _encode(p),
        b'',
        b'',
        lambda: None,
    )

    def read_pins():
        return pins, roots

    calls = []
    stop_response = None

    def exchange(op, body, timeout, nonce):
        calls.append(op)
        if op == 'combined-post-prove':
            proof = transport.prove_poststart_owner(
                p, keys['reviewer'], raw=body, nonce=nonce, now=clock(), read_pins=read_pins
            )
            return encode_read_proof(proof) if proof is not None else None
        assert op == 'combined-post-run'
        value = transport.execute_poststart_owner(
            p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=body, read_pins=read_pins
        )
        return None if stop_response == 'lost' else value

    def invoke(raw, **kw):
        return transport.invoke_combined_poststart_owner(
            bound, raw, clock=clock, read_pins=read_pins, exchange=exchange, **kw
        )

    raw = owner.poststart_request_wire('review-replacement', basis, started)
    replies = []
    response = invoke(raw, capture_current=lambda nonce, wire: replies.append((nonce, wire)))
    assert response.status == 'current' and response.value == review and len(replies) == 1
    replace_raw = transport.approve_replacement_review(
        p, keys['reviewer'], transport.replacement_approval_input(raw, *replies[0]), now=clock(), read_pins=read_pins
    )
    assert replace_raw is not None
    if fault == 'wrong-replacement':
        replace_raw = owner.poststart_request_wire(
            'replace', basis, started, review=review, reviewer_signature=b'x' * 64
        )
    if fault == 'replacement-unknown':
        stop_response = 'lost'
    replaced = invoke(replace_raw)
    if fault in ('wrong-replacement', 'replacement-unknown'):
        assert replaced.status == ('refused' if fault == 'wrong-replacement' else 'commit-unknown')
        with session.begin():
            for member in members:
                assert session.get(ScopeAccessPolicy, member.local_policy_id).current_revision == (
                    1 if fault == 'wrong-replacement' else 2
                )
        return
    assert replaced.status == 'committed'
    proof = replaced.value
    assert (
        invoke(owner.poststart_request_wire('read-replacement', basis, started, replacement_proof=proof)).value == proof
    )
    assert invoke(replace_raw).status == 'refused'
    with session.begin():
        for member in members:
            assert session.get(ScopeAccessPolicy, member.local_policy_id).current_revision == 2
            assert session.get(ScopeAccessPolicy, member.remote_policy_id).current_revision == 2
    plan = _plan(args, proof, clock(), state)
    monkeypatch.setattr(material, 'resolve_current_combined_material_plan', lambda **kw: plan)
    monkeypatch.setattr(
        worker_transport,
        'resolve_deployment_authority',
        lambda scope, **kw: plan.native.deployment if scope == plan.native.deployment.scope else None,
    )
    material_raw = owner.poststart_request_wire('material', basis, started, replacement_proof=proof)
    if fault == 'wrong-material':
        material_raw = owner.poststart_request_wire(
            'material', basis, started, replacement_proof=replace(proof, marker_fingerprint='0' * 64)
        )
    if fault == 'material-unknown':
        stop_response = 'lost'
    marked = invoke(material_raw)
    if fault in ('wrong-material', 'material-unknown'):
        assert marked.status == ('refused' if fault == 'wrong-material' else 'commit-unknown')
        return
    assert marked.status == 'committed' and marked.value.plan == plan
    receipt = marked.value.receipt
    assert (
        invoke(owner.poststart_request_wire('read-material', basis, started, replacement_proof=proof)).value
        == marked.value
    )
    assert invoke(material_raw).status == 'refused'
    wire = worker.finish(
        _feed(_combined()).finish(status='successful', rc=0), read_current=lambda: start.authority, clock=clock
    )
    removed = replace(
        start.observation,
        phase='removed',
        native_capture_ref='e' * 64,
        observed_at=clock(),
        expires_at=clock() + timedelta(seconds=55),
        signature=b'',
    )
    removed = replace(
        removed,
        signature=keys['observer'].sign(
            lifecycle_statement(
                intent.binding, started.attempt, removed, observer_ref=authority.evidence.observer_authority_ref
            )
        ),
    )
    if fault == 'foreign-closure':
        removed = replace(removed, container_id='f' * 64)
        removed = replace(
            removed,
            signature=keys['observer'].sign(
                lifecycle_statement(
                    intent.binding, started.attempt, removed, observer_ref=authority.evidence.observer_authority_ref
                )
            ),
        )
    mounted_witnesses = None
    if fault in ('witness-bundle', 'witness-disappeared'):
        from hashlib import sha256

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from test_remote_combined_technical_witness_4800 import make_appointment
        from test_remote_combined_technical_witness_readback_4800 import fixture_mount
        from test_remote_technical_signed_handoff_4800 import _envelope

        from app.common.credential_version_proof import canonical_statement
        from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology

        # Separate synthetic purpose key and owner appointment; no real native
        # authority or host observation is created in this disposable fixture.
        purpose = 'network_path_policy'
        observer = Ed25519PrivateKey.generate()
        ref = sha256(purpose.encode()).hexdigest()
        ctx = req.target.context
        expiry = started.attempt.consumed.expires_at
        actual = sha256(wire).hexdigest()
        witness_keys = {purpose: observer}
        refs = {purpose: ref}
        if ctx.dns_requirements:
            witness_keys['dns_resolution'] = Ed25519PrivateKey.generate()
            refs['dns_resolution'] = sha256(b'dns_resolution').hexdigest()
        appointment = make_appointment(intent.binding, witness_keys, refs, issued=start.started_at, expires=expiry)
        rows = [
            {
                'kind': x.kind,
                'source_asset': x.source_asset,
                'destination_asset': x.destination_asset,
                'protocol': x.protocol,
                'port': x.port,
                'state': 'allowed',
                'native_evidence_ref': 'a' * 64,
            }
            for x in assess_technical_topology(ctx.inventory(), ctx.topology()).peer_paths
        ]
        evidence = _envelope(
            {
                'schema': 'kaori.automation.combined_technical_independent_witness.v1',
                'purpose': purpose,
                'binding': intent.binding.statement(),
                'result_fingerprint': actual,
                'context_fingerprint': ctx.fingerprint(req.target.targets),
                'authority_ref': ref,
                'issued_at': clock().isoformat(),
                'expires_at': expiry.isoformat(),
                'observations': rows,
            },
            observer,
        )
        witness_wires = {purpose: evidence.hex()}
        if ctx.dns_requirements:
            wire_dns = _envelope(
                {
                    'schema': 'kaori.automation.combined_technical_independent_witness.v1',
                    'purpose': 'dns_resolution',
                    'binding': intent.binding.statement(),
                    'result_fingerprint': actual,
                    'context_fingerprint': ctx.fingerprint(req.target.targets),
                    'authority_ref': refs['dns_resolution'],
                    'issued_at': clock().isoformat(),
                    'expires_at': expiry.isoformat(),
                    'observations': [
                        {
                            'asset_id': r.asset_id,
                            'name': r.name,
                            'state': 'resolved',
                            'answers': [r.expected_ipv4],
                            'native_evidence_ref': 'b' * 64,
                        }
                        for r in ctx.dns_requirements
                    ],
                },
                witness_keys['dns_resolution'],
            )
            witness_wires['dns_resolution'] = wire_dns.hex()
        bundle = canonical_statement(
            {
                'schema': 'kaori.automation.combined_technical_witness_bundle.v1',
                'binding': intent.binding.statement(),
                'result_fingerprint': actual,
                'appointment_fingerprint': appointment.expected_fingerprint,
                'witnesses': witness_wires,
                'clock': None,
            }
        )
        mounted_witnesses, _present = fixture_mount(monkeypatch, intent.binding, appointment, bundle, actual)
    result_raw = owner.poststart_request_wire(
        'result', basis, started, replacement_proof=proof, receipt=receipt, result_wire=wire, removed=removed
    )
    if fault == 'result-lost-reply':
        stop_response = 'lost'
    result = invoke(result_raw)
    if fault in ('foreign-closure', 'result-lost-reply'):
        assert result.status == ('refused' if fault == 'foreign-closure' else 'commit-unknown')
        with session.begin():
            job = session.execute(
                select(JobExecution).where(JobExecution.public_id == intent.binding.job_public_id)
            ).scalar_one()
            assert job.status == ('running' if fault == 'foreign-closure' else 'partially_succeeded')
        return
    assert result.status == 'committed' and result.value.full_preflight_verified is False
    read_raw = owner.poststart_request_wire(
        'read-result', basis, started, replacement_proof=proof, receipt=receipt, result_wire=wire, removed=removed
    )
    readback = invoke(read_raw)
    assert readback.status == 'current' and readback.value == result.value
    assert invoke(result_raw).status == 'refused'
    with session.begin():
        job = session.execute(
            select(JobExecution).where(JobExecution.public_id == intent.binding.job_public_id)
        ).scalar_one()
        assert job.status == 'partially_succeeded' and not job.result_summary_json['full_preflight_verified']
        if mounted_witnesses is not None:
            assert job.result_summary_json['network_policy_status'] == 'observed_policy'
            assert job.result_summary_json['dns_status'] == (
                'observed_resolution' if req.target.context.dns_requirements else 'unknown'
            )
            assert job.result_summary_json['privilege_status'] == 'unknown'
            row = session.execute(
                select(Notification).where(
                    Notification.event_type == 'automation_combined_technical_observations_recorded',
                    Notification.metadata_json['job_execution_id'].as_integer() == job.id,
                )
            ).scalar_one()
            assert len(row.metadata_json['independent_witness_readback_ref']) == 64
        if fault == 'terminal-audit-drift':
            row = session.execute(
                select(Notification).where(
                    Notification.event_type == 'automation_combined_technical_observations_recorded',
                    Notification.metadata_json['job_execution_id'].as_integer() == job.id,
                )
            ).scalar_one()
            row.metadata_json = {**row.metadata_json, 'material_fingerprint': '0' * 64}
    if fault == 'witness-disappeared':
        mounted_witnesses.clear()
        assert invoke(read_raw).status == 'refused'
    elif fault == 'terminal-audit-drift':
        assert invoke(read_raw).status == 'refused'
    else:
        later = started.attempt.consumed.expires_at + timedelta(seconds=1)
        assert owner.decode_poststart_request(read_raw, p, read_pins=read_pins, now=later) is not None
        assert owner.decode_poststart_request(result_raw, p, read_pins=read_pins, now=later) is None

        class HistoricalClock:
            @staticmethod
            def now(zone):
                return later

        monkeypatch.setattr(owner, 'datetime', HistoricalClock)

        def no_material(*a, **kw):
            raise AssertionError('terminal read must not reopen material access')

        monkeypatch.setattr(material, 'resolve_current_combined_material_plan', no_material)
        proof = transport.prove_poststart_owner(
            p, keys['reviewer'], raw=read_raw, nonce='a' * 64, now=later, read_pins=read_pins
        )
        assert proof is not None
        out = transport.execute_poststart_owner(
            p,
            ('1' * 64, '2' * 64, p.review_root, p.runtime_root),
            nonce='a' * 64,
            raw=transport.poststart_owner_packet(read_raw, proof),
            read_pins=read_pins,
        )
        historical = transport.decode_poststart_outcome(
            out, p, read_raw, nonce='a' * 64, now=later, read_pins=read_pins
        )
        assert historical is not None and historical.status == 'current' and historical.value == result.value
        if fault == 'terminal-archive':
            import json
            from hashlib import sha256

            from app.bootstrap import combined_terminal_review_archive as archive
            from app.common.credential_version_proof import canonical_statement
            from app.infrastructure_automation.source import AutomationPilotDenied

            inputs = dict(
                p=p,
                verified_native=('1' * 64, '2' * 64, p.review_root, p.runtime_root),
                binding=intent.binding,
                result_fingerprint=result.value.result_fingerprint,
                reviewer=proof,
                nonce='a' * 64,
                read_pins=read_pins,
                clock=lambda: later,
            )
            # The original attempt is expired. Only exact historical terminal
            # readback is permitted; the operation must never reopen material.
            raw = archive.prepare_terminal_archive(read_raw, **inputs)
            assert (
                archive.archive_request(raw, **{k: v for k, v in inputs.items() if k not in ('reviewer', 'nonce')})
                == read_raw
            )
            verified = archive.verify_terminal_archive(raw, **inputs)
            assert verified.job_public_id == result.value.job_public_id
            assert verified.result_fingerprint == result.value.result_fingerprint
            assert verified.archive_fingerprint == sha256(raw).hexdigest()
            assert (
                verified.full_preflight_verified
                is verified.remote_cessation_verified
                is verified.execution_authorized
                is verified.mutation_authorized
                is False
            )
            # No role transport proof or material plan is retained (the exact
            # request is solely the strict signed historical read-result wire).
            payload = json.loads(raw)
            assert set(payload) == {
                'schema',
                'appointment_fingerprint',
                'binding',
                'result_fingerprint',
                'request_fingerprint',
                'request',
                'execution_authorized',
                'mutation_authorized',
                'full_preflight_verified',
                'remote_cessation_verified',
            }
            assert bytes.fromhex(payload['request']) == read_raw
            assert archive.prepare_terminal_archive(read_raw, **inputs) == raw
            for bad in (
                canonical_statement({**payload, 'execution_authorized': True}),
                canonical_statement({**payload, 'appointment_fingerprint': '0' * 64}),
                canonical_statement(
                    {**payload, 'request': result_raw.hex(), 'request_fingerprint': sha256(result_raw).hexdigest()}
                ),
                canonical_statement({**payload, 'request_fingerprint': '0' * 64}),
                canonical_statement({**payload, 'private_key': 'synthetic-refusal'}),
            ):
                with pytest.raises(AutomationPilotDenied):
                    archive.verify_terminal_archive(bad, **inputs)
            with pytest.raises(AutomationPilotDenied):
                archive.prepare_terminal_archive(result_raw, **inputs)
            with pytest.raises(AutomationPilotDenied):
                archive.verify_terminal_archive(raw, **{**inputs, 'reviewer': replace(proof, signature=b'x' * 64)})
            with pytest.raises(AutomationPilotDenied):
                archive.verify_terminal_archive(raw, **{**inputs, 'result_fingerprint': '0' * 64})
            with pytest.raises(AutomationPilotDenied):
                archive.verify_terminal_archive(
                    raw, **{**inputs, 'binding': replace(intent.binding, attempt_nonce='0' * 64)}
                )
            # The dedicated Docker fixture mounts only its own synthetic
            # project/connection archive as RW writer and RO reader.
            import os
            import re

            if volume := os.environ.get('KAORI_QA_TERMINAL_ARCHIVE_VOLUME'):
                from scripts.devcontainer import combined_terminal_review_archive_delivery as delivery

                assert re.fullmatch(r'kaori-terminal-fixture-[0-9a-f]{12}', volume)
                assert p.connection_id == 1
                monkeypatch.setattr(delivery, 'VOLUME', volume)
                read_inputs = {k: v for k, v in inputs.items() if k not in ('reviewer', 'nonce')}
                with pytest.raises(AutomationPilotDenied):
                    delivery.read_protected_terminal_request(**read_inputs)
                assert delivery.publish_terminal_archive(read_raw, **inputs) == 'published'
                assert delivery.publish_terminal_archive(read_raw, **inputs) == 'already-recorded'
                assert delivery.read_protected_terminal_request(**read_inputs) == read_raw
                assert delivery.verify_protected_terminal_archive(**inputs) == verified
                assert delivery.terminal_archive_mount(p, 'reader').endswith(',readonly')
                assert not delivery.terminal_archive_mount(p, 'writer').endswith(',readonly')
                # An actual RO mount cannot be chmod'd, even for its exact owner UID.
                name = 'attempt-' + intent.binding.attempt_nonce + '.json'
                with pytest.raises(OSError):
                    os.chmod(delivery.READER / name, 0o600)
                # Wrong permissions, orphaned staging, or writable reader are
                # refusal; never overwrite or remove an ambiguous archive.
                os.chmod(delivery.WRITER / name, 0o600)
                with pytest.raises(AutomationPilotDenied):
                    delivery.verify_protected_terminal_archive(**inputs)
                with pytest.raises(AutomationPilotDenied):
                    delivery.publish_terminal_archive(read_raw, **inputs)
                os.chmod(delivery.WRITER / name, 0o400)
                pending = delivery.WRITER / ('.' + name + '.pending')
                pending.write_bytes(b'synthetic incomplete archival write')
                with pytest.raises(AutomationPilotDenied):
                    delivery.verify_protected_terminal_archive(**inputs)
                with pytest.raises(AutomationPilotDenied):
                    delivery.publish_terminal_archive(read_raw, **inputs)
                pending.unlink()
                with monkeypatch.context() as patch:
                    patch.setattr(delivery, 'READER', delivery.WRITER)
                    with pytest.raises(AutomationPilotDenied):
                        delivery.verify_protected_terminal_archive(**inputs)
                assert delivery.verify_protected_terminal_archive(**inputs) == verified

                # Independent latest-attempt qualification never falls back to
                # an older correctly signed terminal archive for Plan review.
                from app.models.integration import IntegrationInstance
                from scripts.devcontainer import combined_latest_terminal_review as latest

                with session.begin():
                    connection = session.get(IntegrationInstance, p.connection_id)
                    connection.environment = 'development'
                latest_inputs = {
                    k: v for k, v in inputs.items() if k not in ('binding', 'result_fingerprint', 'reviewer', 'nonce')
                }
                selection = latest.read_latest_terminal_archive_request(**latest_inputs)
                assert selection.request == read_raw
                assert selection.pointer.binding == intent.binding
                assert selection.pointer.result_fingerprint == result.value.result_fingerprint
                verified_latest = latest.verify_latest_terminal_archive(
                    selection,
                    **latest_inputs,
                    reviewer=proof,
                    nonce=inputs['nonce'],
                )
                assert verified_latest.archive == verified
                assert verified_latest.full_preflight_verified is verified_latest.execution_authorized is False
                with pytest.raises(AutomationPilotDenied):
                    latest.read_latest_terminal_archive_request(
                        **{**latest_inputs, 'clock': lambda: later + timedelta(minutes=16)}
                    )
                with session.begin():
                    newer = JobExecution(
                        job_type='infrastructure_automation',
                        operation='automation_kubespray_combined_technical_preflight',
                        integration_type='configuration_automation',
                        integration_instance_id=p.connection_id,
                        requested_by_user_id=intent.binding.actor_id,
                        workload_class='validation',
                        queue_name='automation',
                        status='failed',
                        deduplication_key='synthetic-newer-archive-refusal-' + intent.binding.attempt_nonce,
                        parameter_fingerprint='0' * 64,
                        created_at=later,
                        queued_at=later,
                        completed_at=later,
                    )
                    session.add(newer)
                    session.flush()
                    newer_id = newer.id
                # Historical terminal proof still authenticates its own job,
                # but it is no longer the latest candidate for review.
                assert delivery.verify_protected_terminal_archive(**inputs) == verified
                with pytest.raises(AutomationPilotDenied):
                    latest.read_latest_terminal_archive_request(**latest_inputs)
                with pytest.raises(AutomationPilotDenied):
                    latest.verify_latest_terminal_archive(
                        selection, **latest_inputs, reviewer=proof, nonce=inputs['nonce']
                    )
                with session.begin():
                    session.delete(session.get(JobExecution, newer_id))

            # Replacing a persisted canonical notification destroys terminal
            # qualification even though all original signatures remain valid.
            with session.begin():
                job = session.execute(
                    select(JobExecution).where(JobExecution.public_id == intent.binding.job_public_id)
                ).scalar_one()
                row = session.execute(
                    select(Notification).where(
                        Notification.event_type == 'automation_combined_technical_observations_recorded',
                        Notification.metadata_json['job_execution_id'].as_integer() == job.id,
                    )
                ).scalar_one()
                row.metadata_json = {**row.metadata_json, 'material_fingerprint': '0' * 64}
            with pytest.raises(AutomationPilotDenied):
                archive.verify_terminal_archive(raw, **inputs)
            if volume:
                with pytest.raises(AutomationPilotDenied):
                    delivery.verify_protected_terminal_archive(**inputs)
                with pytest.raises(AutomationPilotDenied):
                    delivery.publish_terminal_archive(read_raw, **inputs)
    assert not session.in_transaction()


def test_bound_poststart_client_is_one_sequence_without_manual_approval(ready, monkeypatch):
    from scripts.devcontainer.worker_combined_technical_parent import CombinedOpenedWorker
    from scripts.devcontainer.worker_combined_technical_poststart_client import CombinedPostStartClient

    candidate, context, start, worker, args = ready
    session, p, pins, roots, req, authority, intent, keys = candidate
    with session.begin():
        started = ctl.stage_combined_worker_start(**args, start=start, now=clock())
        assert started is not None
    assert worker.accept_start(
        combined_start_statement(
            intent.binding,
            start.authority.task_id,
            start.authority,
            start.started_at,
            started.attempt.consumed.expires_at,
        ),
        start.reviewer_signature,
        read_current=lambda: start.authority,
        now=clock(),
    )
    state = [authority, keys['runtime'], keys['reviewer']]
    prepare_replacement_fixture(session, args, state, clock(), started.attempt, started, monkeypatch)
    basis = CombinedStartOwnerRequest(
        'read-start',
        CombinedAdmissionRequest('read', intent.binding, req.target.targets, authority),
        context.mounted.attempt,
        start,
    )
    monkeypatch.setattr(owner, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(owner, 'begin_security_review_transaction', lambda: session.begin())
    monkeypatch.setattr(owner, 'review_combined_technical_source_candidate', lambda path: req.source)
    bound = BoundLedger(
        p.project,
        p.cluster,
        p.source_revision,
        p.source_revision,
        pins.image,
        '/workspace/kaori',
        p.connection_id,
        1,
        {},
        _encode(p),
        b'',
        b'',
        lambda: None,
    )

    def read_pins():
        return pins, roots

    calls = []

    def exchange(op, body, timeout, nonce):
        calls.append(op)
        if op == 'combined-post-review':
            return transport.approve_replacement_review(p, keys['reviewer'], body, now=clock(), read_pins=read_pins)
        if op == 'combined-post-prove':
            proof = transport.prove_poststart_owner(
                p, keys['reviewer'], raw=body, nonce=nonce, now=clock(), read_pins=read_pins
            )
            return encode_read_proof(proof) if proof is not None else None
        return transport.execute_poststart_owner(
            p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=body, read_pins=read_pins
        )

    client = CombinedPostStartClient(bound, basis, started, read_pins=read_pins, exchange=exchange, clock=clock)
    opened = CombinedOpenedWorker(start, context.observation)
    replaced = client.replace(opened, started)
    assert replaced.status == 'committed' and client.read_replacement(opened) == replaced.value
    proof = replaced.value
    assert client.current_authority() == replace(authority, replacement_evidence=proof)
    plan = _plan(args, proof, clock(), state)
    monkeypatch.setattr(material, 'resolve_current_combined_material_plan', lambda **kw: plan)
    monkeypatch.setattr(
        worker_transport,
        'resolve_deployment_authority',
        lambda scope, **kw: plan.native.deployment if scope == plan.native.deployment.scope else None,
    )
    marked = client.material(opened, proof)
    assert marked.status == 'committed' and client.read_material(opened) == (plan, marked.value)
    wire = worker.finish(
        _feed(_combined()).finish(status='successful', rc=0), read_current=lambda: start.authority, clock=clock
    )
    removed = replace(
        start.observation,
        phase='removed',
        native_capture_ref='e' * 64,
        observed_at=clock(),
        expires_at=clock() + timedelta(seconds=40),
        signature=b'',
    )
    removed = replace(
        removed,
        signature=keys['observer'].sign(
            lifecycle_statement(
                intent.binding, started.attempt, removed, observer_ref=authority.evidence.observer_authority_ref
            )
        ),
    )
    result = client.commit_result(opened, marked.value, wire, removed)
    assert result.status == 'committed' and client.read_result(result.value).result_fingerprint == result.value
    assert calls.count('combined-post-review') == 1 and client.closed
    before = list(calls)
    assert client.replace(opened, started).status == 'refused'
    assert calls == before


@pytest.mark.parametrize('controller', ['dns'], indirect=True)
def test_source_only_native_chain_preserves_owned_dns_correlation_to_terminal_result(ready, monkeypatch):
    candidate, _context, _start, _worker, _args = ready
    _session, _p, _pins, _roots, req, authority, _intent, _keys = candidate
    assert req.target.context.dns_policy_ref is not None
    assert authority.dns_policy_ref == req.target.context.dns_policy_ref
    assert authority.dns_requirements == req.target.context.dns_requirements
    # Full canonical owner chain uses actual DB markers and native wire with
    # separately signed synthetic DNS/network observations; no live authority.
    test_combined_poststart_owner_chain_no_fallback(ready, monkeypatch, 'witness-bundle')
