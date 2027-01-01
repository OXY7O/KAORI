from dataclasses import replace
from hashlib import sha256

import pytest
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_native_vmware_authority_key_4800 import selection as selection
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture

from scripts.devcontainer import native_five_key_review as cohort
from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding


def _ports(selection):
    transport, args, state = selection
    p = args['plan']

    def binding(purpose, a):
        return LocalSourceBinding(
            purpose,
            a,
            sha256(a.encode()).hexdigest(),
            '1' * 64,
            resolver_fingerprint='2' * 64 if purpose == 'dns_resolution' else None,
            principal='fixture' if purpose == 'privileged_identity' else None,
            uid=1000 if purpose == 'privileged_identity' else None,
            network_namespace_ref=sha256(('netns' + a).encode()).hexdigest()
            if purpose == 'network_path_policy'
            else None,
        )

    return dict(
        read_authority_plan=args['read_current_plan'],
        read_assets=lambda: tuple(m.asset_id for m in p.source.members),
        read_binding=binding,
        clock=args['clock'],
    )


def test_exact_five_key_review_does_not_create_permission(selection):
    transport, args, state = selection
    ports = _ports(selection)
    intent = cohort.prepare_five_key_review(**ports)
    result = cohort.five_key_approval_payload(intent)
    assert len(result['keys']) == 5 and result['key_creation_authorized'] is True
    assert not result['provider_registration_authorized'] and not result['execution_authorized']
    assert transport.writes == []
    with pytest.raises(ValueError):
        cohort.five_key_approval_payload(replace(intent, fingerprint='0' * 64))


def test_stale_native_source_refuses_combined_review(selection):
    ports = _ports(selection)
    original = ports['read_binding']

    def read(p, a):
        b = original(p, a)
        if p == 'independent_clock_reference':
            return replace(b, machine_fingerprint=sha256(ports['read_assets']()[0].encode()).hexdigest())
        return b

    with pytest.raises(ValueError):
        cohort.prepare_five_key_review(**dict(ports, read_binding=read))


def test_dual_review_claim_and_exact_five_native_keys(selection, monkeypatch, tmp_path):
    from dataclasses import asdict

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import combined_native_setup_host_job as host_job
    from scripts.devcontainer import native_five_key_offer as offer
    from scripts.devcontainer import native_provider_key_bootstrap as provider
    from scripts.devcontainer import native_vmware_authority_key as authority

    transport, args, state = selection
    original = args['plan']
    owner = Ed25519PrivateKey.generate()
    pin = owner.public_key().public_bytes_raw()
    scope = asdict(original.scope)
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=scope['cluster'],
        expires_at=original.expires_at.isoformat(),
    )
    independent = offer.independent_owner_ref(scope, deployment)
    ports = _ports(selection)
    plan = authority.prepare_vmware_authority_key_plan(
        scope=original.scope,
        source=original.source,
        read_scope=lambda: original.scope,
        read_source=lambda: original.source,
        read_deployment_owner=lambda: pin,
        read_independent_owner_ref=lambda: independent,
        read_assets=ports['read_assets'],
        clock=ports['clock'],
        issued_at=original.issued_at,
        expires_at=original.expires_at,
    )
    ports['read_authority_plan'] = lambda: plan
    intent = cohort.prepare_five_key_review(**ports)
    offer_wire = offer.build_key_offer(intent, deployment, now=ports['clock']())
    ref = sha256(offer_wire).hexdigest()
    decision = dict(
        scope=scope,
        intent_fingerprint=intent.fingerprint,
        offer_fingerprint=ref,
        independent_owner_ref=independent,
        owner_decision='7' * 64,
        checker_decision='8' * 64,
        **{f: False for f in offer.FLAGS},
    )
    state_intent = [intent]
    sign_calls = []
    reads = [0]

    def drifting_dual(_):
        reads[0] += 1
        if reads[0] >= 2:
            state_intent[0] = None
        return decision

    def sign(data):
        sign_calls.append(data)
        return owner.sign(data)

    with pytest.raises(ValueError):
        cohort.sign_current_five_key_approval(
            intent,
            offer_wire=offer_wire,
            read_current_intent=lambda: state_intent[0],
            read_current_offer=lambda: offer_wire,
            read_dual_approval=drifting_dual,
            read_owner_pin=lambda: pin,
            sign_owner=sign,
            clock=ports['clock'],
        )
    assert sign_calls == [] and transport.writes == []
    state_intent[0] = intent
    import json

    forged = json.loads(offer_wire)
    forged['network_source_fingerprint'] = 'f' * 64
    forged_wire = cohort.canonical(forged)
    with pytest.raises(ValueError):
        cohort.sign_current_five_key_approval(
            intent,
            offer_wire=forged_wire,
            read_current_intent=lambda: intent,
            read_current_offer=lambda: forged_wire,
            read_dual_approval=lambda _: decision,
            read_owner_pin=lambda: pin,
            sign_owner=sign,
            clock=ports['clock'],
        )
    assert sign_calls == []
    wire = cohort.sign_current_five_key_approval(
        intent,
        offer_wire=offer_wire,
        read_current_intent=lambda: intent,
        read_current_offer=lambda: offer_wire,
        read_dual_approval=lambda _: decision,
        read_owner_pin=lambda: pin,
        sign_owner=owner.sign,
        clock=ports['clock'],
    )
    directory = tmp_path / 'owner'
    directory.mkdir(mode=0o700)
    public = directory / 'root.pub'
    public.write_text(pin.hex() + '\n')
    public.chmod(0o600)
    monkeypatch.setattr(host_job, '_require_host_context', lambda *a: directory)
    monkeypatch.setattr(host_job, '_locks', lambda *a: None)
    monkeypatch.setattr(provider, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(provider, 'require_native_audit', lambda *a, **kw: None)
    params = dict(
        intent=intent,
        directory=directory,
        checkout=str(directory),
        offer_wire=offer_wire,
        read_current_offer=lambda: offer_wire,
        read_dual_approval=lambda _: decision,
        transport=transport,
        root='fixture-root',
        read_current_intent=lambda: intent,
        read_approval_wire=lambda: wire,
        read_owner_pin=lambda: pin,
        read_independent_owner_ref=lambda: independent,
        require_native_lifecycle=lambda: None,
        sign_owner_phase=owner.sign,
        clock=ports['clock'],
    )
    import json

    reads[0] = 0
    state_intent[0] = intent
    with pytest.raises(ValueError):
        cohort.execute_approved_five_key_batch(
            **dict(
                params,
                read_dual_approval=drifting_dual,
                read_current_intent=lambda: state_intent[0],
            )
        )
    assert transport.writes == [] and list(directory.glob('native-five-key-*')) == []
    state_intent[0] = intent
    result = json.loads(cohort.execute_approved_five_key_batch(**params))
    assert len(result['provider_keys']) == 4 and len(transport.writes) == 7
    assert all('/sign/' not in path and '/auth/' not in path for path, _ in transport.writes)
    with pytest.raises(ValueError):
        cohort.execute_approved_five_key_batch(**params)
    assert len(transport.writes) == 7


def test_single_owner_decision_cannot_create_five_key_permit(selection):
    from dataclasses import asdict

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import native_five_key_offer as offer
    from scripts.devcontainer import native_vmware_authority_key as authority

    transport, args, state = selection
    p = args['plan']
    scope = asdict(p.scope)
    owner = Ed25519PrivateKey.generate()
    pin = owner.public_key().public_bytes_raw()
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=scope['cluster'],
        expires_at=p.expires_at.isoformat(),
    )
    independent = offer.independent_owner_ref(scope, deployment)
    ports = _ports(selection)
    plan = authority.prepare_vmware_authority_key_plan(
        scope=p.scope,
        source=p.source,
        read_scope=lambda: p.scope,
        read_source=lambda: p.source,
        read_deployment_owner=lambda: pin,
        read_independent_owner_ref=lambda: independent,
        read_assets=ports['read_assets'],
        clock=ports['clock'],
        issued_at=p.issued_at,
        expires_at=p.expires_at,
    )
    ports['read_authority_plan'] = lambda: plan
    intent = cohort.prepare_five_key_review(**ports)
    raw = offer.build_key_offer(intent, deployment, now=ports['clock']())
    with pytest.raises(ValueError):
        cohort.sign_current_five_key_approval(
            intent,
            offer_wire=raw,
            read_current_intent=lambda: intent,
            read_current_offer=lambda: raw,
            read_dual_approval=lambda _: None,
            read_owner_pin=lambda: pin,
            sign_owner=owner.sign,
            clock=ports['clock'],
        )
    assert transport.writes == []
