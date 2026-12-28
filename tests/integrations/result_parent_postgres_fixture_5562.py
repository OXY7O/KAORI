"""Actual parent protocol + PostgreSQL owner fixture; synthetic worker/authority.

Uses the real one-use worker, receipt verification, reviewer proofs and parent
sequencing, with actual PostgreSQL owner writes/readbacks supplied by the
calling fixture. SSH/gate and protected filesystem signatures are deliberately
synthetic here; native provider and three SSH hosts are qualified separately.
"""

import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

from app.bootstrap.remote_ssh_material_operator import MaterialUseReceipt, decode_material_plan
from app.bootstrap.result_failure_operator import ResultClosure
from app.bootstrap.result_key_operator import context_wire, decode_result_context
from app.infrastructure_automation import remote_result_key
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsReview, RemoteLinuxFacts
from scripts.devcontainer.worker_authority_principals import RoleProof, verify_role_proof
from scripts.devcontainer.worker_ledger_transport import decode_read_proof
from scripts.devcontainer.worker_result_key_delivery import signed_result_key
from scripts.devcontainer.worker_result_key_transport import (
    DeliveryRequest,
    decode_authorized_delivery,
    delivery_request_wire,
    reviewer_context_wire,
    verify_current_response,
)
from scripts.devcontainer.worker_result_parent import run_committed_attempt
from scripts.devcontainer.worker_result_session import ResultWorkerSession
from scripts.devcontainer.worker_ssh_material import _material_ref
from tests.integrations.test_remote_result_handoff_5555 import _payload
from tests.integrations.test_ssh_material_broker_5204 import material_plan


def exercise_parent(
    p,
    keys,
    queued,
    launch,
    owner_call,
    fresh_context,
    reviewer_call,
    monkeypatch,
    native_hosts=None,
    native_bridge=None,
):
    from app.bootstrap import remote_ssh_material_operator as material

    separate = native_bridge is not None and native_bridge.role_launch is not None
    template = None
    if not separate:
        _, _, _, template, _, _ = getattr(material_plan, '__wrapped__')(monkeypatch)
    session = ResultWorkerSession(queued)
    offer = session.offer()
    events = []
    frames = []
    running = None
    plan = None
    receipt = None
    challenge = None
    material_rounds = 0
    # This composed fixture does not execute the actual worker pipe. For
    # production-shaped stress, front-load all ten native broker proof
    # exchanges against the persisted owner before the real gated facts run.
    # The independent worker test covers the receipt-time proof verification.
    required_rounds = 10 if os.environ.get('KAORI_QA_OBSERVED_HEADROOM_STRESS') == '1' else 1
    files = {}

    def bound_plan(_p, context, _path, **kw):
        hosts = template.hosts
        if native_hosts is not None:
            by_alias = {row['alias']: row for row in native_hosts}
            assert {(row['alias'], row['asset_id']) for row in native_hosts} == {
                (t.alias, t.asset_id) for t in context.targets
            }
            hosts = tuple(
                replace(
                    t,
                    address=by_alias[t.alias]['address'],
                    port=2222,
                    public_key=by_alias[t.alias]['host_key'],
                    host_key_digest=by_alias[t.alias]['host_key_digest'],
                    expires_at=context.expires_at,
                )
                for t in hosts
            )
        value = replace(
            template,
            context_sha256=sha256(context_wire(context)).hexdigest(),
            expires_at=context.expires_at,
            hosts=hosts,
        )
        if kw.get('_validate_plan') is not None and not kw['_validate_plan'](value):
            return None
        if (
            kw.get('_capture_owner') is not None
            and material._project(_p, context.scope, _path, _capture_owner=kw['_capture_owner']) != context
        ):
            return None
        return value

    if separate:
        # The parent is explicitly a fixture process; supply *identical signed
        # public bytes* to the real issuer parser, not a resolver bypass.
        from app.secrets_pki import issuer_authority
        from tests.integrations.native_fixture_issuer_5562 import select_fixture_issuer

        value = native_bridge.fixture_owner_public
        assert value is not None
        issuer_files = {k: bytes.fromhex(v) for k, v in value['issuer_files'].items()}
        monkeypatch.setattr(issuer_authority, '_read_authority_file', issuer_files.get)
        select_fixture_issuer(value, now=datetime.now(UTC))
        assert material.resolve_deployment_authority is issuer_authority.resolve_deployment_authority
    elif os.environ.get('KAORI_QA_REAL_MATERIAL_PLAN') == '1':
        assert native_hosts is not None
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from app.extensions.db import db
        from app.infrastructure_automation.credential_evidence import QualifiedCredentialEvidenceSelection
        from app.models.secrets_pki import SecretProviderRepresentation
        from app.secrets_pki.issuer_authority import deployment_identity_ref
        from tests.integrations.test_native_credential_reader_5204 import _selection

        selected, _ = _selection('vault')
        verifier = Ed25519PrivateKey.generate().public_key()
        deployments = {}

        def qualify_fixture_issuer(policy, target, *, now):
            # This is the only substituted issuer port. Material plan reads,
            # exact DB policy/revision, host trust, proof correlation and
            # owner readbacks all remain real. The fixture provider is inert.
            rep = db.session.get(
                SecretProviderRepresentation,
                target.secret_representation_id,
                populate_existing=True,
                with_for_update=True,
            )
            assert rep is not None and rep.provider_key == 'vault'
            scope = replace(
                selected.deployment.scope,
                instance_id=policy.integration_instance_id,
                provider_namespace=rep.provider_namespace,
                mount=rep.mount,
            )
            scope = replace(scope, deployment_ref=deployment_identity_ref(scope, selected.deployment.transit))
            deployment = replace(selected.deployment, scope=scope)
            deployments[scope] = deployment
            selector = replace(
                selected.selector,
                deployment_ref=scope.deployment_ref,
                secret_identity_id=target.secret_identity_id,
                representation_id=rep.id,
                credential=replace(
                    selected.selector.credential,
                    integration_instance_id=scope.instance_id,
                    provider_namespace=scope.provider_namespace,
                    mount=scope.mount,
                    path_sha256=rep.path_sha256,
                    version=target.secret_version,
                ),
            )
            return QualifiedCredentialEvidenceSelection(
                selector,
                deployment,
                'a' * 64,
                verifier,
                deployment.issued_at if hasattr(deployment, 'issued_at') else None,
                deployment.expires_at,
            )

        monkeypatch.setattr(material, '_qualify_credential_evidence_selection', qualify_fixture_issuer)
        monkeypatch.setattr(material, 'resolve_deployment_authority', lambda scope, **_: deployments.get(scope))
    else:
        monkeypatch.setattr(material, '_resolve_plan', bound_plan)
    if native_bridge is None:
        monkeypatch.setattr(remote_result_key, 'read_authority_file', lambda _directory, name: files.get(name))

    def proof_from(packet, nonce):
        return RoleProof(bytes.fromhex(packet['statement']), bytes.fromhex(packet['signature']), nonce)

    class Ports:
        def open(self, context, deadline):
            assert context == queued and deadline == queued.expires_at
            events.append('open')
            frames.append(
                {'kind': 'result-key-offer', 'public_key': offer.public_key.hex(), 'proof': offer.proof.hex()}
            )

        def receive(self, deadline):
            assert deadline == queued.expires_at and frames
            frame = frames.pop(0)
            events.append(frame['kind'])
            return frame

        def deliver(self, context, observed_offer):
            assert context == queued and observed_offer == offer
            events.append('key-delivery')
            if native_bridge is not None and native_bridge.role_launch is not None:
                return native_bridge.role_result_key(context, observed_offer)
            fresh_context(context)
            req = DeliveryRequest(context, observed_offer, uuid4().hex * 2, uuid4().hex * 2)
            approval = reviewer_call('reviewer-key', uuid4().hex * 2, delivery_request_wire(req))
            authorized = decode_authorized_delivery(approval, p, now=datetime.now(UTC))
            assert authorized is not None and authorized.request == req

            def current_reply(nonce):
                fresh_context(context)
                proof = reviewer_call('reviewer-current', nonce, reviewer_context_wire(context, nonce))
                assert verify_current_response(proof, p, context, nonce=nonce, now=datetime.now(UTC)) == context
                return proof

            if native_bridge is not None:
                signature = native_bridge.result_key(approval, context, current_reply)
                expected = signed_result_key(authorized.candidate, signature, p.runtime_root, now=datetime.now(UTC))
                assert (
                    remote_result_key.read_authority_file(remote_result_key._AUTHORITY_DIR, authorized.candidate.name)
                    == expected
                )
            else:
                for _ in range(3):
                    current_reply(uuid4().hex * 2)
                signature = keys['runtime'].sign(authorized.candidate.statement)
                wire = signed_result_key(authorized.candidate, signature, p.runtime_root, now=datetime.now(UTC))
                files['runtime-root.pub'] = p.runtime_root.hex().encode()
                files[authorized.candidate.name] = wire
            fresh_context(context)
            return True

        def send(self, frame, deadline):
            nonlocal running, plan, receipt, challenge, material_rounds
            assert deadline == queued.expires_at
            kind = frame['kind']
            events.append(kind)
            if kind == 'receipt-ready':
                proof = session.start_proof(now=datetime.now(UTC))
                assert proof is not None
                frames.append({'kind': 'worker-start-proof', 'proof': proof.hex()})
            elif kind == 'start-confirmed':
                running = decode_result_context(bytes.fromhex(frame['context']), p, queued.scope, now=datetime.now(UTC))
                assert running is not None
                proof = proof_from(frame['proof'], launch.launch_nonce)
                assert session.accept_start(p, running, proof, now=datetime.now(UTC))
            elif kind == 'material-plan':
                assert running is not None
                plan = decode_material_plan(bytes.fromhex(frame['plan']), running, now=datetime.now(UTC))
                assert plan is not None
                body = frame['receipt']
                receipt = MaterialUseReceipt(
                    body['fingerprint'], body['plan_fingerprint'], body['job_public_id'], plan.expires_at
                )
                challenge = uuid4().hex * 2
                frames.append(
                    {'kind': 'material-currentness-request', 'nonce': challenge, 'use_fingerprint': receipt.fingerprint}
                )
            elif kind == 'material-currentness-proof':
                assert running is not None and plan is not None and receipt is not None and challenge is not None
                proof = proof_from(frame, challenge)
                assert frame['nonce'] == challenge and verify_role_proof(
                    p,
                    proof.statement,
                    proof.signature,
                    role='reviewer',
                    operation='authorize-material-read',
                    content_ref=_material_ref(running, plan, receipt),
                    nonce=challenge,
                    now=datetime.now(UTC),
                )
                material_rounds += 1
                if required_rounds == 10:
                    from time import sleep

                    # Account for the observed X300 proof transport overhead,
                    # without changing any signed deadline or provider gate.
                    sleep(0.9)
                    assert datetime.now(UTC) < deadline
                if material_rounds < required_rounds:
                    challenge = uuid4().hex * 2
                    frames.append(
                        {
                            'kind': 'material-currentness-request',
                            'nonce': challenge,
                            'use_fingerprint': receipt.fingerprint,
                        }
                    )
                    return
                if os.environ.get('KAORI_QA_NATIVE_FACTS_PIPE') == '1':
                    # Explicit test bridge: real provider/SSH fixture runs only
                    # after actual DB start/material marker and reviewer proof.
                    # Credential selection and authorization remain synthetic.
                    fresh_context(running)
                    print(
                        'FIXTURE_FACTS_REQUEST='
                        + json.dumps(
                            {'deadline': plan.expires_at.isoformat(), 'hosts': len(running.targets)}, sort_keys=True
                        ),
                        flush=True,
                    )
                    body = json.loads(input())
                    facts = RemoteFactsReview(tuple(RemoteLinuxFacts(**row) for row in body['hosts']))
                    assert facts.committed_summary() == body
                    fresh_context(running)
                else:
                    facts = RemoteFactsReview(tuple(RemoteLinuxFacts(**row) for row in _payload()['facts']['hosts']))
                wire = session.finish(facts, now=datetime.now(UTC))
                assert wire is not None
                frames.append({'kind': 'signed-partial-result', 'wire': wire.hex()})
            else:
                raise AssertionError('unexpected fixture parent frame')

        def owner(self, request):
            events.append(request.operation)
            assert request.launch == launch
            result = owner_call(request)
            assert result.status == ('current' if request.operation == 'read-material' else 'committed')
            return result

        def start_proof(self, context):
            fresh_context(context)
            raw = reviewer_call(
                'reviewer-start', launch.launch_nonce, reviewer_context_wire(context, launch.launch_nonce)
            )
            return decode_read_proof(raw, expected_nonce=launch.launch_nonce)

        def material_proof(self, context, wire, challenge_nonce):
            raw = reviewer_call(
                'reviewer-material', challenge_nonce, reviewer_context_wire(context, challenge_nonce, material=wire)
            )
            return decode_read_proof(raw, expected_nonce=challenge_nonce)

        def activate(self, hosts, *, deadline):
            assert deadline == plan.expires_at if plan is not None else deadline <= queued.expires_at
            assert len(hosts) == 3 and 'read-material' in events
            events.append('synthetic-gate')
            return True

        def verify_active(self, hosts):
            return len(hosts) == 3 and 'synthetic-gate' in events

        def finish(self, deadline):
            assert not frames and deadline == queued.expires_at
            events.append('fixture-exit')
            return True

        def remove(self, reason):
            events.append('fixture-removal')
            return ResultClosure(launch.container_id, launch.launch_nonce, reason, datetime.now(UTC), True, False)

        def failure(self, context, closure):
            raise AssertionError('positive composed fixture entered failure path: ' + str(events))

    started = datetime.now(UTC)
    outcome = run_committed_attempt(p, queued, launch, Ports(), trace=native_bridge is not None)
    assert outcome.status == 'committed', events
    assert events.count('start') == events.count('material') == events.count('result') == 1
    assert material_rounds == required_rounds
    print(
        f'COMPOSED_MATERIAL_PROOF_ROUNDS={material_rounds}; actual owner/reviewer transport; synthetic worker pipe',
        flush=True,
    )
    assert events.index('fixture-removal') < events.index('result')
    assert datetime.now(UTC) < queued.expires_at
    print(
        f'COMPOSED_POSTGRES_PARENT=PASS; actual owner commit, exact synthetic worker signatures, parent sequence; elapsed={(datetime.now(UTC) - started).total_seconds():.3f}s; no live SSH; native_facts_bridge={os.environ.get("KAORI_QA_NATIVE_FACTS_PIPE") == "1"}',
        flush=True,
    )
    return outcome


def exercise_real_persisted_parent(
    p, keys, mkey, projection, args, native, native_hosts, expires, monkeypatch, native_bridge=None
):
    """Connect real persisted predecessor and owner to the actual gated facts pipe."""
    import time

    from app.bootstrap import remote_ssh_material_operator as material_operator
    from app.bootstrap import result_failure_operator, result_key_operator
    from app.bootstrap import result_transaction_operator as owner
    from app.bootstrap.runtime_decision_operator import encode_projection
    from app.common.credential_version_proof import canonical_statement
    from app.extensions.db import db
    from app.infrastructure_automation import remote_credential_readback as replacement
    from app.infrastructure_automation import remote_facts_attempt_state as attempts
    from app.infrastructure_automation import remote_paired_activation as paired
    from app.models.integration import IntegrationInstance
    from app.models.job import JobExecution
    from scripts.devcontainer import worker_result_transaction_transport as transport
    from scripts.devcontainer.worker_result_ledger_session import (
        RoleSession,
        owner_response,
        reviewer_response,
        session_request,
    )

    samples = {}

    def timed(module, name):
        original = getattr(module, name)

        def record(*a, **kw):
            started = time.monotonic()
            try:
                return original(*a, **kw)
            finally:
                key = module.__name__.split('.')[-1] + '.' + name
                count, elapsed = samples.get(key, (0, 0.0))
                samples[key] = (count + 1, elapsed + time.monotonic() - started)

        monkeypatch.setattr(module, name, record)

    for module, names in (
        (paired, ('_review_replacement_readback', '_transition_measurement_current', '_review_replaced_target')),
        (replacement, ('_review_replaced_member',)),
        (owner, ('_project', '_current_paired_remote_activation', '_material_wire')),
        (result_key_operator, ('_project', '_current_paired_remote_activation')),
        (attempts, ('_authority_for_attempt',)),
        (material_operator, ('_project',)),
    ):
        for name in names:
            timed(module, name)
    phase_deadline = expires
    if mkey is not None:
        keys['runtime'] = mkey
    for mod in (owner, result_key_operator, result_failure_operator):
        monkeypatch.setattr(mod, 'read_protected_appointment', lambda **_: p)
    external_roles = native_bridge is not None and native_bridge.role_launch is not None
    launch = native_bridge.role_launch if external_roles else owner.LaunchIdentity(str(uuid4()), 'b' * 64, 'c' * 64)
    decision_scope = projection.scope
    initial = owner.OwnerRequest('activate', launch, decision_scope, encode_projection(projection))
    reviewer = dbrole = None
    if external_roles:
        native_bridge.bind_role_activation(initial, projection.expires_at)
    else:
        reviewer = RoleSession(p, launch, 'reviewer')
        dbrole = RoleSession(p, launch, 'owner')
        for role in (reviewer, dbrole):
            role.bind(owner.request_wire(initial))

    def reviewer_call(operation, nonce, raw):
        if external_roles:
            return native_bridge.role_reviewer(operation, nonce, raw, phase_deadline)
        op, challenge, body = reviewer.accept(session_request(operation, nonce, raw))
        return reviewer_response(reviewer, keys['reviewer'], op, challenge, body, now=datetime.now(UTC))

    def owner_call(request, observer=None):
        if external_roles:
            out = native_bridge.role_owner(request, observer, phase_deadline)
        else:
            if native_bridge is not None:
                native_bridge.guard_supervisor()
            nonce = uuid4().hex * 2
            raw = owner.request_wire(request)
            proof = decode_read_proof(reviewer_call('owner-prove', nonce, raw), expected_nonce=nonce)
            assert proof is not None
            packet = transport.owner_packet(raw, proof, observer)
            op, challenge, body = dbrole.accept(session_request('owner-run', nonce, packet))
            result = owner_response(dbrole, native, op, challenge, body, source_path='/fixture-source')
            out = transport.decode_owner_outcome(result, expected_nonce=nonce)
        assert out is not None
        print(
            'REAL_OWNER_STAGE',
            request.operation,
            out.status,
            'remaining',
            round((phase_deadline - datetime.now(UTC)).total_seconds(), 3),
            'profile',
            {k: (v[0], round(v[1], 3)) for k, v in samples.items()},
            flush=True,
        )
        if request.operation == 'activate' and out.status == 'committed':
            assert samples.get('remote_paired_activation._review_replacement_readback', (0, 0))[0] <= 6, (
                'Activation must use its exact final staged context inside the same transaction, retain full independent precommit and postcommit reads'
            )
        if (
            request.operation == 'result'
            and out.status == 'committed'
            and os.environ.get('KAORI_QA_REAL_MATERIAL_PLAN') == '1'
        ):
            assert samples.get('remote_paired_activation._review_replacement_readback', (0, 0))[0] <= 8, (
                'Result initial material qualification should supply the same locked owner attempt; retain independent final and postcommit checks'
            )
        samples.clear()
        if native_bridge is not None and not external_roles:
            native_bridge.guard_supervisor()
        return out

    def fresh_context(ctx):
        if external_roles:
            native_bridge.role_current(ctx)
            return
        if native_bridge is not None:
            native_bridge.guard_supervisor()
        nonce = uuid4().hex * 2
        raw = canonical_statement({'scope': ctx.scope})
        proof = reviewer_call('result-prove', nonce, raw)
        body = canonical_statement({'scope': ctx.scope, 'proof': proof.hex()})
        op, challenge, packet = dbrole.accept(session_request('result-read', nonce, body))
        data = json.loads(owner_response(dbrole, native, op, challenge, packet, source_path='/fixture-source'))
        assert data['state'] == 'current' and data['wire'] == context_wire(ctx).hex()
        print('REAL_OWNER_FRESH_PROFILE', {k: (v[0], round(v[1], 3)) for k, v in samples.items()}, flush=True)
        assert samples.get('remote_paired_activation._review_replacement_readback', (0, 0))[0] == 2, (
            'fresh protected result read requires exactly two full independent replacement checks'
        )
        samples.clear()
        if native_bridge is not None:
            native_bridge.guard_supervisor()

    observer = owner.authorize_request(
        p, keys['observer'], initial, nonce=uuid4().hex * 2, now=datetime.now(UTC), role='observer'
    )
    assert observer is not None
    if os.environ.get('KAORI_QA_ACTIVATION_PRECOMMIT_DRIFT') == '1':
        from app.models.audit import AuditEvent

        # Disposable PostgreSQL only. Simulate a damaged staged audit marker
        # after the transaction-local context was captured, before the full
        # independent durable readback. The entire activation must roll back.
        activate = owner._activate

        def corrupt_staged_record(*a, **kw):
            context = activate(*a, **kw)
            assert context is not None
            row = db.session.query(AuditEvent).filter_by(target_type=paired._TARGET).one()
            row.metadata_json = {**row.metadata_json, 'record_fingerprint': '0' * 64}
            db.session.flush()
            return context

        monkeypatch.setattr(owner, '_activate', corrupt_staged_record)
        result = owner_call(initial, observer)
        assert result.status == 'refused' and result.private_wire is None
        with db.session.begin():
            assert db.session.query(JobExecution).count() == 0
            assert (
                db.session.query(AuditEvent)
                .filter(AuditEvent.target_type.in_((paired._TARGET, paired._CONSUMPTION_TARGET, owner._LAUNCH_TARGET)))
                .count()
                == 0
            )
            assert not db.session.get(IntegrationInstance, args['connection_id']).enabled
        print(
            'ACTIVATION_STAGED_DRIFT_ROLLBACK=PASS; independent precommit rejects damaged marker, zero jobs/markers',
            flush=True,
        )
        return
    result = owner_call(initial, observer)
    assert result.status == 'committed' and result.private_wire is not None
    ctx = decode_result_context(result.private_wire, p, json.loads(result.private_wire)['scope'], now=datetime.now(UTC))
    assert ctx is not None and not ctx.started_at
    assert ctx.attempt_authority is not None
    assert ctx.attempt_authority.freshness_expires_at == expires
    assert ctx.attempt_authority.consumed_at < expires
    assert ctx.expires_at == ctx.attempt_authority.expires_at and ctx.expires_at > expires
    phase_deadline = ctx.expires_at
    print('SEPARATE_OWNER_ATTEMPT_WINDOW', round((ctx.expires_at - expires).total_seconds(), 3), flush=True)
    if os.environ.get('KAORI_QA_REVOKE_ATTEMPT') == '1':
        from app.bootstrap.runtime_decision_operator import decode_projection
        from app.models.audit import AuditEvent
        from app.models.automation import AutomationHostTrustRevision

        # Only the dedicated PostgreSQL fixture is changed: deliberately drift
        # a single selected host trust while the committed attempt is current.
        time.sleep(max(0, (expires - datetime.now(UTC)).total_seconds()) + 0.1)
        assert expires < datetime.now(UTC) < phase_deadline
        fresh_context(ctx)
        assert (
            decode_projection(
                encode_projection(projection), p, projection.scope, nonce=projection.nonce, now=datetime.now(UTC)
            )
            is None
        )
        with db.session.begin():
            trust = db.session.query(AutomationHostTrustRevision).filter_by(lifecycle_status='active').first()
            assert trust is not None
            trust.lifecycle_status = 'revoked'
        nonce = uuid4().hex * 2
        raw = canonical_statement({'scope': ctx.scope})
        proof = reviewer_call('result-prove', nonce, raw)
        op, challenge, packet = dbrole.accept(
            session_request('result-read', nonce, canonical_statement({'scope': ctx.scope, 'proof': proof.hex()}))
        )
        data = json.loads(owner_response(dbrole, native, op, challenge, packet, source_path='/fixture-source'))
        assert data['state'] == 'not_qualified' and data['wire'] is None
        with db.session.begin():
            assert db.session.query(JobExecution).count() == 1
            assert db.session.query(JobExecution).one().status == 'queued'
            assert (
                db.session.query(AuditEvent)
                .filter(
                    AuditEvent.target_type.in_(
                        ('automation_remote_material_use', 'automation_remote_facts_attempt_started')
                    )
                )
                .count()
                == 0
            )
        print(
            'AGED_ATTEMPT_REVOKED_TRUST=PASS; current read refused; stale projection denied; no start/material',
            flush=True,
        )
        return
    outcome = exercise_parent(
        p,
        keys,
        ctx,
        launch,
        owner_call,
        fresh_context,
        reviewer_call,
        monkeypatch,
        native_hosts=native_hosts,
        native_bridge=native_bridge,
    )
    assert outcome.status == 'committed'
    with db.session.begin():
        job = db.session.query(JobExecution).filter_by(public_id=ctx.binding.job_public_id).one()
        assert job.status == 'partially_succeeded' and job.result_summary_json['execution_authorized'] is False
        assert not db.session.get(IntegrationInstance, args['connection_id']).enabled
    if os.environ.get('KAORI_QA_AGED_MEASUREMENT') == '1':
        assert expires < datetime.now(UTC) < phase_deadline, (
            'actual result commit must cross original freshness while attempt remains current'
        )
    if external_roles:
        native_bridge.close_role_transport()
    print(
        'REAL_PERSISTED_PARENT_COMMIT=PASS; attempt deadline remaining',
        round((phase_deadline - datetime.now(UTC)).total_seconds(), 3),
        'original freshness remaining',
        round((expires - datetime.now(UTC)).total_seconds(), 3),
        flush=True,
    )
