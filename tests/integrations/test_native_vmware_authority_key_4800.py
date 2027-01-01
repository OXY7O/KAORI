from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_native_provider_key_bootstrap_4800 import FixtureTransport
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _NOW

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer import native_vmware_authority_key as setup
from scripts.devcontainer.combined_vmware_network_source import VMwareMember, VMwareSource


@pytest.fixture
def selection(prepared, monkeypatch):
    scope = prepared['installation'].scope
    key = Ed25519PrivateKey.generate()
    owner = key.public_key().public_bytes_raw()
    members = tuple(
        VMwareMember(str(UUID(int=i + 1)), f'192.168.174.{i + 10}', sha256(str(i).encode()).hexdigest())
        for i in range(3)
    )
    source = VMwareSource('a' * 64, 'b' * 64, 'c' * 64, members)
    state = dict(source=source, independent='d' * 64, now=_NOW)
    ports = dict(
        scope=scope,
        source=source,
        read_scope=lambda: scope,
        read_source=lambda: state['source'],
        read_deployment_owner=lambda: owner,
        read_independent_owner_ref=lambda: state['independent'],
        read_assets=lambda: tuple(m.asset_id for m in members),
        clock=lambda: state['now'],
        issued_at=_NOW,
        expires_at=_NOW + timedelta(minutes=10),
    )
    plan = setup.prepare_vmware_authority_key_plan(**ports)
    body = setup.authority_key_approval_payload(plan)
    wire = canonical_statement(dict(payload=body, signature=key.sign(canonical_statement(body)).hex()))
    t = FixtureTransport(plan)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', scope.project)
    monkeypatch.delenv('KAORI_SERVER_NATIVE_TARGET', raising=False)
    from app.integrations.secrets_management.secrets_pki.providers.openbao import qualification
    from scripts.devcontainer import native_provider_key_bootstrap

    # Patch the same two fixture-only dependencies at their owners; public
    # review no longer imports the protected App provisioning module eagerly.
    monkeypatch.setattr(qualification, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(native_provider_key_bootstrap, 'require_native_audit', lambda *a, **kw: None)
    args = dict(
        transport=t,
        root='fixture-root',
        plan=plan,
        read_current_plan=lambda: setup.prepare_vmware_authority_key_plan(**ports),
        read_owner_pin=lambda: owner,
        read_approval_wire=lambda: wire,
        read_independent_owner_ref=lambda: state['independent'],
        clock=ports['clock'],
    )
    return t, args, state


def test_dedicated_key_no_role_or_token_and_existing_claim_refused(selection):
    t, args, _ = selection
    a = setup.provision_approved_vmware_authority_key(**args)
    assert a.source_fingerprint == args['plan'].source.source_fingerprint
    assert a.public_key != args['plan'].deployment_owner
    assert len(t.writes) == 2 and all('/sign/' not in path and '/auth/' not in path for path, _ in t.writes)
    with pytest.raises(ValueError):
        setup.provision_approved_vmware_authority_key(**args)
    assert len(t.writes) == 2


@pytest.mark.parametrize('fault', ['approval', 'source', 'owner', 'expiry', 'after_claim', 'unsafe_native_key'])
def test_authority_key_refuses_drift_or_unapproved_native_mutation(selection, fault):
    t, args, state = selection
    if fault == 'approval':
        args['read_approval_wire'] = lambda: b'{}'
    elif fault == 'source':
        state['source'] = replace(state['source'], evidence_ref='e' * 64)
    elif fault == 'owner':
        state['independent'] = 'e' * 64
    elif fault == 'expiry':
        state['now'] += timedelta(minutes=10)
    elif fault == 'after_claim':
        t.on_write = lambda: state.update(independent='e' * 64)
    elif fault == 'unsafe_native_key':
        t.bad_key = True
    with pytest.raises(ValueError):
        setup.provision_approved_vmware_authority_key(**args)
    assert len(t.writes) == (1 if fault == 'after_claim' else 2 if fault == 'unsafe_native_key' else 0)


def test_forged_plan_fingerprint_and_owner_callback_revocation(selection):
    transport, args, state = selection
    plan = args['plan']
    with pytest.raises(ValueError):
        setup.authority_key_approval_payload(replace(plan, source=replace(plan.source, evidence_ref='e' * 64)))
    old = args['read_approval_wire']()
    valid = [old]

    def changed_plan():
        valid[0] = b'{}'
        return plan

    with pytest.raises(ValueError):
        setup.provision_approved_vmware_authority_key(
            **dict(args, read_current_plan=changed_plan, read_approval_wire=lambda: valid[0])
        )
    assert transport.writes == []
