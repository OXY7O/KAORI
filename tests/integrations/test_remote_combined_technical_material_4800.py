"""Exact combined material selection and one-use marker, synthetic public evidence only."""

import base64
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_replacement_owner_4800 import replacement_owner as replacement_owner

from app.bootstrap.remote_ssh_material_operator import MaterialHost, MaterialReadPlan
from app.infrastructure_automation import remote_combined_technical_material as service
from app.infrastructure_automation import remote_combined_technical_replacement as replacement
from tests.integrations.test_ssh_material_broker_5204 import _selection


def _plan(values, proof, now, state):
    selection = _selection()
    hosts = []
    context = proof.review.predecessor.context
    policies = {m.asset_id: m for m in proof.review.members}
    for target in values['targets']:
        row = context.inventory()[target.asset_id]
        public = (
            Ed25519PrivateKey.generate()
            .public_key()
            .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
            .decode()
        )
        digest = 'sha256:' + sha256(base64.b64decode(public.split()[1])).hexdigest()
        hosts.append(
            MaterialHost(
                target.alias,
                target.asset_id,
                row['address'],
                row['ssh_port'],
                public,
                digest,
                policies[target.asset_id].remote_policy_id,
                policies[target.asset_id].remote_revision + 1,
                'c' * 64,
                'sha256:' + 'd' * 64,
                proof.started.attempt.consumed.expires_at,
            )
        )
    return service.CombinedMaterialPlan(
        values['binding'].statement()['parameter_fingerprint'],
        proof.started.start_fingerprint,
        proof.replacement_fingerprint,
        selection,
        tuple(hosts),
        proof.started.attempt.consumed.expires_at,
    )


@pytest.fixture
def material_owner(replacement_owner, monkeypatch):
    session, values, state, now, start, review, signature, members, started = replacement_owner
    with session.begin():
        proof = replacement.stage_combined_credential_replacement(
            **values, start=start, review=review, reviewer_signature=signature, now=now + timedelta(seconds=3)
        )
        assert proof is not None
    state[0] = replace(state[0], replacement_evidence=proof)
    plan = _plan(values, proof, now, state)
    # The canonical native material resolver is exercised separately. Here
    # test the actual locked one-use marker and exact readback of its plan.
    monkeypatch.setattr(service, 'resolve_current_combined_material_plan', lambda **kwargs: plan)
    return session, values, state, now, start, proof, plan


def test_material_plan_and_committed_marker_are_bound_to_v4_start(material_owner):
    session, values, state, now, start, proof, plan = material_owner
    assert service.qualify_combined_material_plan(
        plan, binding=values['binding'], targets=values['targets'], proof=proof, now=now + timedelta(seconds=4)
    )
    with session.begin():
        receipt = service.stage_combined_material_use(**values, start=start, now=now + timedelta(seconds=4))
        assert receipt is not None
    with session.begin():
        assert service.current_combined_material_use(**values, start=start, now=now + timedelta(seconds=5)) == (
            plan,
            receipt,
        )
        assert service.stage_combined_material_use(**values, start=start, now=now + timedelta(seconds=5)) is None
    assert 'ssh-enrollment/' not in repr(receipt)


@pytest.mark.parametrize(
    'drift', ['old_type', 'scope', 'start', 'replacement', 'address', 'trust', 'expired', 'duplicate']
)
def test_foreign_or_expired_material_plan_denied(material_owner, drift):
    _session, values, _state, now, _start, proof, plan = material_owner
    if drift == 'old_type':
        plan = MaterialReadPlan('a' * 64, plan.native, plan.hosts, plan.expires_at)
    elif drift == 'scope':
        plan = replace(plan, parameter_fingerprint='a' * 64)
    elif drift == 'start':
        plan = replace(plan, start_fingerprint='a' * 64)
    elif drift == 'replacement':
        plan = replace(plan, replacement_fingerprint='a' * 64)
    elif drift == 'address':
        plan = replace(plan, hosts=(replace(plan.hosts[0], address='10.0.1.7'), *plan.hosts[1:]))
    elif drift == 'trust':
        plan = replace(plan, hosts=(replace(plan.hosts[0], host_key_digest='sha256:' + 'f' * 64), *plan.hosts[1:]))
    elif drift == 'duplicate':
        plan = replace(plan, hosts=(plan.hosts[0], plan.hosts[0], plan.hosts[2]))
    elif drift == 'expired':
        now = plan.expires_at
    assert not service.qualify_combined_material_plan(
        plan, binding=values['binding'], targets=values['targets'], proof=proof, now=now + timedelta(seconds=4)
    )
