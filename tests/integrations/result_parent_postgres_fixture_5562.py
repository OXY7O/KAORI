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


def exercise_parent(p, keys, queued, launch, owner_call, fresh_context, reviewer_call, monkeypatch):
    from app.bootstrap import remote_ssh_material_operator as material

    _, _, _, template, _, _ = getattr(material_plan, '__wrapped__')(monkeypatch)
    session = ResultWorkerSession(queued)
    offer = session.offer()
    events = []
    frames = []
    running = None
    plan = None
    receipt = None
    challenge = None
    files = {}

    def bound_plan(_p, context, _path):
        return replace(
            template, context_sha256=sha256(context_wire(context)).hexdigest(), expires_at=context.expires_at
        )

    monkeypatch.setattr(material, '_resolve_plan', bound_plan)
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
            fresh_context(context)
            req = DeliveryRequest(context, observed_offer, uuid4().hex * 2, uuid4().hex * 2)
            approval = reviewer_call('reviewer-key', uuid4().hex * 2, delivery_request_wire(req))
            authorized = decode_authorized_delivery(approval, p, now=datetime.now(UTC))
            assert authorized is not None and authorized.request == req
            for _ in range(3):
                fresh_context(context)
                nonce = uuid4().hex * 2
                proof = reviewer_call('reviewer-current', nonce, reviewer_context_wire(context, nonce))
                assert verify_current_response(proof, p, context, nonce=nonce, now=datetime.now(UTC)) == context
            signature = keys['runtime'].sign(authorized.candidate.statement)
            wire = signed_result_key(authorized.candidate, signature, p.runtime_root, now=datetime.now(UTC))
            files['runtime-root.pub'] = p.runtime_root.hex().encode()
            files[authorized.candidate.name] = wire
            fresh_context(context)
            return True

        def send(self, frame, deadline):
            nonlocal running, plan, receipt, challenge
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
                if os.environ.get('KAORI_QA_NATIVE_FACTS_PIPE') == '1':
                    # Explicit test bridge: real provider/SSH fixture runs only
                    # after actual DB start/material marker and reviewer proof.
                    # Credential selection and authorization remain synthetic.
                    fresh_context(running)
                    print(
                        'FIXTURE_FACTS_REQUEST='
                        + json.dumps(
                            {'deadline': running.expires_at.isoformat(), 'hosts': len(running.targets)}, sort_keys=True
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

        def activate(self, hosts):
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
    outcome = run_committed_attempt(p, queued, launch, Ports())
    assert outcome.status == 'committed', events
    assert events.count('start') == events.count('material') == events.count('result') == 1
    assert events.index('fixture-removal') < events.index('result')
    assert datetime.now(UTC) < queued.expires_at
    print(
        f'COMPOSED_POSTGRES_PARENT=PASS; actual owner commit, exact synthetic worker signatures, parent sequence; elapsed={(datetime.now(UTC) - started).total_seconds():.3f}s; no live SSH; native_facts_bridge={os.environ.get("KAORI_QA_NATIVE_FACTS_PIPE") == "1"}',
        flush=True,
    )
    return outcome
