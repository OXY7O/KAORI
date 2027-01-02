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


@pytest.mark.parametrize("native_drift", [False, True])
@pytest.mark.parametrize("atomic_context", [False, True])
def test_dual_review_claim_and_exact_five_native_keys(selection, monkeypatch, tmp_path, native_drift, atomic_context):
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
    def forbidden_separate_read(*args):
        pytest.fail('atomic context must not use split decision readers')

    atomic = dict(
        read_current_review=lambda actual: (offer_wire, decision) if actual == ref else None,
        read_current_offer=forbidden_separate_read,
        read_dual_approval=forbidden_separate_read,
    )
    if atomic_context:
        signing_reads = []

        def fresh_before_signing():
            signing_reads.append(True)
            return intent

        atomic_wire = cohort.sign_current_five_key_approval(
            intent, offer_wire=offer_wire, read_current_intent=fresh_before_signing,
            read_owner_pin=lambda: pin, sign_owner=owner.sign, clock=ports['clock'], **atomic,
        )
        assert atomic_wire and len(signing_reads) == 2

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
    full_reads = []

    def fresh_intent():
        full_reads.append(len(transport.writes))
        return state_intent[0]

    params['read_current_intent'] = fresh_intent
    if atomic_context:
        params.update(atomic)
    if native_drift:
        def changed_after_write():
            state_intent[0] = None

        transport.on_write = changed_after_write
        with pytest.raises(ValueError):
            cohort.execute_approved_five_key_batch(**params)
        assert len(transport.writes) == 1
        assert len(list(directory.glob('native-five-key-*.pending'))) == 1
        assert not list(directory.glob('native-five-key-*.json'))
        state_intent[0] = intent
        with pytest.raises(ValueError):
            cohort.execute_approved_five_key_batch(**params)
        assert len(transport.writes) == 1
        return

    result = json.loads(cohort.execute_approved_five_key_batch(**params))
    assert len(result['provider_keys']) == 4 and len(transport.writes) == 7
    # A complete independently rederived cohort must precede every native
    # mutation and the durable result, not every pure scalar callback.
    assert set(range(8)).issubset(full_reads)
    assert len(full_reads) <= 12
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


def test_current_prekey_offer_derives_exact_deployment_and_rechecks_native_sources(selection):
    from dataclasses import asdict

    from scripts.devcontainer import native_five_key_offer as offer

    transport, args, state = selection
    original = args['plan']
    ports = _ports(selection)
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=original.scope.cluster,
        expires_at=original.expires_at.isoformat(),
    )
    current_deployment = [deployment]
    source = [original.source]
    bound = dict(
        scope=original.scope,
        read_scope=lambda: original.scope,
        read_source=lambda: source[0],
        read_deployment=lambda: current_deployment[0],
        read_deployment_owner=lambda: original.deployment_owner,
        read_assets=ports['read_assets'],
        read_binding=ports['read_binding'],
        clock=ports['clock'],
        issued_at=original.issued_at,
        expires_at=original.expires_at,
    )
    # Each independent checkpoint must obtain a new source observation, but
    # local immutable plan derivation must not repeat expensive native reads.
    samples = []
    def observe_source():
        samples.append(source[0])
        return source[0]

    prepared = cohort.prepare_current_five_key_offer(**dict(bound, read_source=observe_source))
    assert len(samples) == 3
    public = offer.parse_key_offer(prepared.offer_wire, now=ports['clock']())
    assert public['scope'] == asdict(original.scope)
    assert public['independent_owner_ref'] == offer.independent_owner_ref(asdict(original.scope), deployment)
    assert prepared.intent.fingerprint == public['intent_fingerprint']
    assert prepared.offer_wire == cohort.prepare_current_five_key_offer(**bound).offer_wire
    assert not any(public[k] for k in offer.FLAGS)
    assert not transport.writes

    from scripts.devcontainer import native_five_key_mailbox_transport as pipe

    packet = dict(
        operation=pipe.PUBLISH,
        scope=public['scope'],
        issued_at=public['issued_at'],
        expires_at=public['expires_at'],
        intent_wire=cohort.public_intent_wire(prepared.intent).hex(),
    )
    reader = pipe.owner_reader(
        packet,
        read_scope=lambda: asdict(original.scope),
        read_deployment=lambda: current_deployment[0],
        read_prepared=lambda: cohort.prepare_current_five_key_offer(**bound),
        clock=ports['clock'],
    )
    assert reader('scope', None) == packet['scope']
    assert reader('deployment', None) == deployment
    assert reader('key-intent', None) == packet['intent_wire']
    for op, arg in (('sign', None), ('create-keys', None), ('key-intent', 'unexpected')):
        with pytest.raises(ValueError):
            reader(op, arg)
    current_deployment[0] = dict(deployment, deployment_evidence_ref='c' * 64)
    with pytest.raises(ValueError):
        reader('key-intent', None)

    current_deployment[0] = dict(deployment, checker_id=12)
    with pytest.raises(ValueError):
        cohort.prepare_current_five_key_offer(**bound)
    current_deployment[0] = deployment

    reads = [0]

    def changed_source():
        reads[0] += 1
        return original.source if reads[0] == 1 else replace(original.source, source_fingerprint='0' * 64)

    with pytest.raises(ValueError):
        cohort.prepare_current_five_key_offer(**dict(bound, read_source=changed_source))
    assert not transport.writes


def test_installed_owner_only_dispatches_public_prekey_review(selection, monkeypatch):
    from dataclasses import asdict
    from types import SimpleNamespace

    from scripts.devcontainer import managed_native_owner_host_review as managed
    from scripts.devcontainer import native_five_key_mailbox_transport as pipe

    transport, args, _ = selection
    original = args['plan']
    ports = _ports(selection)
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=original.scope.cluster,
        expires_at=original.expires_at.isoformat(),
    )
    scope = asdict(original.scope)

    class WorkspaceBoundary:
        def __init__(self, host, *, scope, clock):
            assert scope == asdict(original.scope)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def _current(self):
            return None

        def read_key_deployment(self):
            return deployment

    observed = []

    def public_only(request, *, read_scope, read_deployment, read_prepared, clock):
        reader = pipe.owner_reader(
            request, read_scope=read_scope, read_deployment=read_deployment, read_prepared=read_prepared, clock=clock
        )
        assert reader('scope', None) == scope
        assert reader('deployment', None) == deployment
        observed.append(request['operation'])
        if request['operation'] == pipe.PUBLISH:
            assert reader('key-intent', None) == request['intent_wire']
            return {'state': 'approval_required'}
        assert request['intent_wire'] is None
        return {'state': 'mailbox_prepared'}

    monkeypatch.setattr(managed, 'ManagedNativeOwnerWorkspaceRead', WorkspaceBoundary)
    monkeypatch.setattr(pipe, 'invoke_mailbox_operator', public_only)
    h = SimpleNamespace(pin=original.deployment_owner)
    timing = dict(clock=ports['clock'], issued_at=original.issued_at, expires_at=original.expires_at)
    assert (
        managed.prepare_managed_five_key_mailbox(h, scope=scope, read_scope=lambda: scope, **timing)['state']
        == 'mailbox_prepared'
    )
    assert (
        managed.publish_managed_five_key_review(
            h,
            scope=original.scope,
            read_scope=lambda: original.scope,
            read_source=lambda: original.source,
            read_assets=ports['read_assets'],
            read_binding=ports['read_binding'],
            **timing,
        )['state']
        == 'approval_required'
    )
    assert observed == [pipe.PREPARE, pipe.PUBLISH]
    assert not transport.writes


@pytest.mark.parametrize("timing", ["unchanged", "late", "permit-cap", "deployment-cap", "expired-prepare", "expired-publish",
                                   "legacy", "legacy-unapproved", "legacy-subject-changed"])
def test_installer_prepares_and_publishes_one_current_native_selection(selection, monkeypatch, timing):
    from dataclasses import asdict
    from datetime import timedelta
    from types import SimpleNamespace

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import combined_vmware_network_source as vmware
    from scripts.devcontainer import managed_issuer_installer as installer
    from scripts.devcontainer import managed_native_owner_host_review as managed
    from scripts.devcontainer import native_five_key_mailbox_transport as pipe
    from scripts.devcontainer import native_five_key_offer as offer

    transport, args, state = selection
    original = args['plan']
    ports = _ports(selection)
    scope = asdict(original.scope)
    owner_key = Ed25519PrivateKey.generate()
    pin = owner_key.public_key().public_bytes_raw()
    permit_expiry = original.issued_at + timedelta(minutes=12 if timing == "permit-cap" else 30)
    deployment_expiry = original.issued_at + timedelta(minutes=13 if timing == "deployment-cap" else 30)
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=original.scope.cluster,
        expires_at=deployment_expiry.isoformat(),
    )
    permit = SimpleNamespace(
        project=original.scope.project,
        cluster_id=original.scope.cluster,
        source_sha=original.scope.source,
        workspace_image=original.scope.image,
        connection_id=original.scope.connection_id,
        evidence_ref='d' * 64,
        expires_at=permit_expiry,
    )
    host = SimpleNamespace(pin=pin, permit=permit, directory='fixture-custody')
    payload = dict(
        schema='kaori.automation.native_five_key_source_selection.v1',
        scope=scope,
        permit_evidence_ref=permit.evidence_ref,
        members=[asdict(m) for m in original.source.members],
        vmware_implementation='5' * 64,
        powershell_sha256='6' * 64,
        network_source_fingerprint=original.source.source_fingerprint,
        source_fingerprints=dict(cohort.prepare_five_key_review(**ports).source_fingerprints),
        issued_at=original.issued_at.isoformat(),
        expires_at=original.expires_at.isoformat(),
        **{f: False for f in offer.FLAGS},
    )

    def signed(body):
        return cohort.canonical(dict(payload=body, signature=owner_key.sign(cohort.canonical(body)).hex()))

    selected = [signed(payload)]
    native_source = [original.source]
    observed = []
    entered = []
    native_reads = []
    published = []
    reviewed = []
    full_preparations = []
    original_prepare = cohort.prepare_current_five_key_offer

    def count_prepare(**kwargs):
        full_preparations.append((kwargs['issued_at'], kwargs['expires_at']))
        return original_prepare(**kwargs)

    monkeypatch.setattr(cohort, 'prepare_current_five_key_offer', count_prepare)

    class Workspace:
        def __init__(self, actual, *, scope, clock):
            assert actual is host and scope == asdict(original.scope)

        def __enter__(self):
            entered.append(True)
            return self

        def __exit__(self, *exc):
            return False

        def _current(self):
            return None

        def read_key_deployment(self):
            return deployment

    def observe(members, *, expected_implementation, expected_powershell_sha256):
        assert members == original.source.members
        assert (expected_implementation, expected_powershell_sha256) == ('5' * 64, '6' * 64)
        native_reads.append(True)
        return native_source[0]

    def public_only(request, *, read_scope, read_deployment, read_prepared, clock, read_legacy_selection=None):
        reader = pipe.owner_reader(
            request, read_scope=read_scope, read_deployment=read_deployment, read_prepared=read_prepared, clock=clock,
            read_legacy_selection=read_legacy_selection,
        )
        actual = pipe._current(request, reader, clock)
        observed.append(request['operation'])
        if request['operation'] == pipe.PUBLISH:
            reviewed.append(request['intent_wire'])
        if timing.startswith("legacy"):
            if request['operation'] == pipe.PUBLISH_LEGACY:
                from scripts.devcontainer import native_existing_custody_selection as legacy
                raw = bytes.fromhex(request['legacy_selection_wire'])
                assert legacy.verify_selection(raw, actual[1], owner_pin=pin, permit_ref=permit.evidence_ref,
                                                now=clock())['operator_subject_ref'] == 'a'*64
                reviewed.append(raw)
        elif timing != "unchanged":
            if request['operation'] == pipe.PREPARE:
                state['now'] = original.issued_at + timedelta(minutes=10 if timing == "expired-prepare" else 8)
            else:
                published.append(actual[1])
                if timing == "expired-publish":
                    state['now'] = original.expires_at
        return pipe.expected_result(request, actual[1])

    monkeypatch.setattr(managed, 'ManagedNativeOwnerWorkspaceRead', Workspace)
    monkeypatch.setattr(vmware, 'read_vmware_source', observe)
    monkeypatch.setattr(pipe, 'invoke_mailbox_operator', public_only)
    call = dict(
        read_selection=lambda: selected[0],
        read_scope=lambda: original.scope,
        read_assets=ports['read_assets'],
        read_binding=ports['read_binding'],
        clock=ports['clock'],
    )
    if timing.startswith("legacy"):
        from scripts.devcontainer import managed_issuer_host_controller as issuer
        from scripts.devcontainer import native_existing_custody_selection as legacy
        from scripts.devcontainer import native_existing_custody_windows as windows

        subject_ref = 'a'*64
        approval = legacy.subject_approval_ref(scope=scope, permit_ref=permit.evidence_ref,
                                               source_selection_wire=selected[0], subject_ref=subject_ref)
        monkeypatch.setattr(windows, 'current_windows_subject_ref',
                            lambda: 'b'*64 if timing == 'legacy-subject-changed' else subject_ref)
        signatures = []
        def sign(directory, body, actual_pin):
            assert directory == host.directory and actual_pin == pin
            signatures.append(body)
            return owner_key.sign(body)
        monkeypatch.setattr(issuer, 'sign_with_existing_host_key', sign)
        call.update(legacy_subject_ref=subject_ref,
                    read_legacy_subject_approval=lambda: '0'*64 if timing == 'legacy-unapproved' else approval)
        if timing == 'legacy':
            result = managed.prepare_selected_five_key_review(host, **call)
            assert observed == [pipe.PREPARE, pipe.PUBLISH_LEGACY] and len(signatures) == 1
            assert result['legacy_selection_ref'] == sha256(reviewed[0]).hexdigest()
        else:
            with pytest.raises(ValueError):
                managed.prepare_selected_five_key_review(host, **call)
            assert observed == [pipe.PREPARE] and not signatures
        assert not transport.writes
        return
    if timing.startswith("expired"):
        with pytest.raises(ValueError):
            installer.prepare_managed_native_key_review(host, **call)
        assert observed == ([pipe.PREPARE] if timing == "expired-prepare" else [pipe.PREPARE, pipe.PUBLISH])
        assert not transport.writes
        return
    result = installer.prepare_managed_native_key_review(host, **call)
    assert result['state'] == 'approval_required'
    assert not any(result[f] for f in offer.FLAGS)
    assert observed == [pipe.PREPARE, pipe.PUBLISH] and len(entered) == 1 and native_reads
    # One qualified original plan, one fresh plan after preparation, and
    # independently requalify on pipe read and final return.
    assert len(full_preparations) == 4
    assert not transport.writes

    if timing != "unchanged":
        data = offer.parse_key_offer(published[0], now=state['now'])
        review_issued = original.issued_at + timedelta(minutes=8)
        review_expires = min(review_issued + timedelta(minutes=15), permit_expiry, deployment_expiry)
        assert data['issued_at'] == review_issued.isoformat()
        assert data['expires_at'] == review_expires.isoformat()
        assert data['expires_at'] > payload['expires_at']
        assert data['network_source_fingerprint'] == payload['network_source_fingerprint']
        # Once the selection expires, the newly timed public review is still
        # usable only with its own exact fresh intent, not the old selection.
        state['now'] = original.expires_at + timedelta(seconds=1)
        assert offer.parse_key_offer(published[0], now=state['now']) == data
        exact = cohort.prepare_current_five_key_offer(
            scope=original.scope, read_scope=call['read_scope'],
            read_source=lambda: original.source, read_deployment=lambda: deployment,
            read_deployment_owner=lambda: pin, read_assets=call['read_assets'],
            read_binding=call['read_binding'], clock=call['clock'],
            issued_at=review_issued, expires_at=review_expires,
        )
        assert exact.offer_wire == published[0]
        assert dict(exact.intent.source_fingerprints) == payload['source_fingerprints']
        assert cohort.public_intent_wire(exact.intent).hex() == reviewed[0]
        # A decision for an earlier review cannot authorize this new intent.
        # A current decision still requires the exact two distinct actor records.
        decision = dict(scope=scope, offer_fingerprint=sha256(published[0]).hexdigest(),
                        intent_fingerprint=exact.intent.fingerprint,
                        independent_owner_ref=exact.intent.authority_plan.independent_owner_ref,
                        owner_decision='7' * 64, checker_decision='8' * 64,
                        **{f: False for f in offer.FLAGS})
        signatures = []

        def sign(value):
            signatures.append(value)
            return owner_key.sign(value)

        selected_decision = [dict(decision, offer_fingerprint='f' * 64, intent_fingerprint='e' * 64)]
        decision_call = dict(offer_wire=published[0], read_current_intent=lambda: exact.intent,
                             read_current_offer=lambda: published[0],
                             read_dual_approval=lambda _: selected_decision[0],
                             read_owner_pin=lambda: pin, sign_owner=sign, clock=call['clock'])
        with pytest.raises(ValueError):
            cohort.sign_current_five_key_approval(exact.intent, **decision_call)
        assert not signatures
        selected_decision[0] = decision
        assert cohort.sign_current_five_key_approval(exact.intent, **decision_call)
        assert len(signatures) == 1
        # The expired selection cannot produce another review.
        count = len(observed)
        with pytest.raises(ValueError):
            installer.prepare_managed_native_key_review(host, **call)
        assert len(observed) == count and not transport.writes
        return

    observed.clear()
    selected[0] = b'{}'
    with pytest.raises(ValueError):
        installer.prepare_managed_native_key_review(host, **call)
    assert observed == []

    selected[0] = signed(dict(payload, network_source_fingerprint='f' * 64))
    with pytest.raises(ValueError):
        installer.prepare_managed_native_key_review(host, **call)
    assert observed == []

    selected[0] = signed(payload)
    native_source[0] = replace(original.source, source_fingerprint='f' * 64)
    with pytest.raises(ValueError):
        installer.prepare_managed_native_key_review(host, **call)
    assert observed == []

    native_source[0] = original.source

    def drift_after_prepare(request, **kwargs):
        result = public_only(request, **kwargs)
        selected[0] = signed(dict(payload, expires_at=(original.expires_at.replace(second=1)).isoformat()))
        return result

    monkeypatch.setattr(pipe, 'invoke_mailbox_operator', drift_after_prepare)
    with pytest.raises(ValueError):
        installer.prepare_managed_native_key_review(host, **call)
    assert observed == [pipe.PREPARE]
    assert not transport.writes


@pytest.mark.parametrize('fault', ['absent', 'owned', 'foreign', 'inventory-error', 'still-present'])
def test_mailbox_cleanup_qualifies_daemon_even_after_cli_exits(monkeypatch, fault):
    import subprocess
    from types import SimpleNamespace

    from scripts.devcontainer import native_five_key_mailbox_transport as pipe
    from scripts.devcontainer.combined_native_setup_owner_transport import LABEL

    name = 'kaori-portable-operator-' + 'a' * 16
    ident = 'b' * 64
    nonce = 'c' * 32
    image = 'sha256:' + 'd' * 64
    present = [fault != 'absent']
    removed = []

    def daemon(args, **kwargs):
        if 'ps' in args:
            assert 'name=^/' + name + '$' in args
            return SimpleNamespace(
                returncode=1 if fault == 'inventory-error' else 0,
                stdout=ident + '|' + name + '\n' if present[0] else '',
            )
        if 'inspect' in args:
            assert args[-1] == ident and any(LABEL in arg for arg in args)
            return SimpleNamespace(
                returncode=0,
                stdout='|'.join(('/' + name, image, ident, 'e' * 32 if fault == 'foreign' else nonce)),
            )
        assert args[-3:] == ['rm', '-f', ident]
        removed.append(ident)
        if fault != 'still-present':
            present[0] = False
        return SimpleNamespace(returncode=0, stdout='')

    monkeypatch.setattr(subprocess, 'run', daemon)
    process = SimpleNamespace(poll=lambda: 0)
    if fault == 'absent':
        pipe.cleanup_mailbox_operator(process, context='fixture', name=name, nonce=nonce, image=image)
    else:
        with pytest.raises(ValueError):
            pipe.cleanup_mailbox_operator(process, context='fixture', name=name, nonce=nonce, image=image)
    assert removed == ([ident] if fault in ('owned', 'still-present') else [])


@pytest.mark.parametrize("fault", ["", "foreign", "changed-permit", "changed-nic", "changed-binding", "expired"])
def test_prepare_public_five_key_source_selection(selection, monkeypatch, fault):
    from dataclasses import asdict
    from datetime import timedelta
    from types import SimpleNamespace

    from scripts.devcontainer import combined_vmware_network_source as vmware
    from scripts.devcontainer import managed_native_owner_host_review as managed
    from scripts.devcontainer import native_five_key_offer as offer

    transport, args, _ = selection
    plan = args["plan"]
    ports = _ports(selection)
    pin = plan.deployment_owner
    permit = SimpleNamespace(
        project=plan.scope.project, cluster_id=plan.scope.cluster, source_sha=plan.scope.source,
        workspace_image=plan.scope.image, connection_id=plan.scope.connection_id,
        evidence_ref="d" * 64, expires_at=plan.expires_at,
        deployment_ref="a" * 64, source_owner_id=12, checker_id=13,
    )
    host = SimpleNamespace(pin=pin, permit=permit)
    deployment = dict(
        deployment_ref=permit.deployment_ref, deployment_evidence_ref="b" * 64,
        source_owner_id=12, checker_id=13, cluster_id=plan.scope.cluster,
        expires_at=plan.expires_at.isoformat(),
    )
    calls = []
    source_reads = []

    class Workspace:
        def __init__(self, actual, *, scope, clock):
            assert actual is host and scope == asdict(plan.scope)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def _current(self):
            return None

        def read_key_deployment(self):
            return deployment

    def read_members():
        calls.append("members")
        if fault == "changed-nic" and len(calls) > 1:
            return (replace(plan.source.members[0], nic_sha256="e" * 64), *plan.source.members[1:])
        return plan.source.members

    def read_source(members, **pins):
        source_reads.append(True)
        assert members == plan.source.members
        if fault == "changed-permit" and len(source_reads) == 1:
            host.permit = SimpleNamespace(**{**vars(permit), "evidence_ref": "f" * 64})
        return plan.source

    binding_reads = []
    def binding(purpose, asset):
        binding_reads.append((purpose, asset))
        result = ports["read_binding"](purpose, asset)
        if fault == "changed-binding" and binding_reads.count((purpose, asset)) > 1:
            return replace(result, implementation_fingerprint="a" * 64)
        return result

    monkeypatch.setattr(managed, "ManagedNativeOwnerWorkspaceRead", Workspace)
    monkeypatch.setattr(vmware, "read_vmware_source", read_source)
    call = dict(
        read_scope=lambda: replace(plan.scope, project="foreign") if fault == "foreign" else plan.scope,
        read_assets=ports["read_assets"], read_binding=binding, read_members=read_members,
        read_vmware_pins=lambda: ("5" * 64, "6" * 64),
        clock=ports["clock"], issued_at=plan.issued_at,
        expires_at=plan.issued_at - timedelta(seconds=1) if fault == "expired" else plan.expires_at,
    )
    if fault:
        with pytest.raises(ValueError):
            managed.prepare_public_five_key_source_selection(host, **call)
    else:
        result = managed.prepare_public_five_key_source_selection(host, **call)
        import json
        body = json.loads(result.statement)
        assert result.fingerprint == sha256(result.statement).hexdigest()
        assert body["schema"] == managed.FIVE_KEY_SELECTION_SCHEMA
        assert body["permit_evidence_ref"] == permit.evidence_ref
        assert body["members"] == [asdict(m) for m in plan.source.members]
        assert body["network_source_fingerprint"] == plan.source.source_fingerprint
        assert body["source_fingerprints"] == dict(cohort.prepare_five_key_review(**ports).source_fingerprints)
        assert not any(body[f] for f in offer.FLAGS)
        assert result.presentation()["key_count"] == 5
        assert result.presentation()["state"] == "source_selection_prepared"
    assert not transport.writes


@pytest.mark.parametrize("fault", ["", "approval-missing", "drift", "partial", "wrong-signature", "drift-after-pending", "drift-after-receipt"])
def test_issue_public_selection_exact_approval_and_durable_one_shot(tmp_path, monkeypatch, fault):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import managed_issuer_host_controller as signer
    from scripts.devcontainer import managed_native_owner_host_review as managed
    from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope

    key = Ed25519PrivateKey.generate()
    pin = key.public_key().public_bytes_raw()
    now = datetime(2027, 1, 1, tzinfo=UTC)
    scope = dict(project="fixture", cluster="fixture", source="a"*40, image="sha256:"+"b"*64, connection_id=2)
    permit = SimpleNamespace(project=scope["project"], cluster_id=scope["cluster"], source_sha=scope["source"],
                             workspace_image=scope["image"], connection_id=2, evidence_ref="c"*64,
                             expires_at=now+timedelta(minutes=10))
    statement = cohort.canonical({"schema": managed.FIVE_KEY_SELECTION_SCHEMA, "scope": scope,
                                  "permit_evidence_ref": permit.evidence_ref, "issued_at": now.isoformat(),
                                  "expires_at": permit.expires_at.isoformat()})
    review = managed.PublicFiveKeySourceSelection(statement, sha256(statement).hexdigest(), b"fixture-offer")
    host = SimpleNamespace(pin=pin, directory=tmp_path, permit=permit)
    tmp_path.chmod(0o700)
    calls = []
    reads = []
    changed = [False]

    def prepare(actual, **ports):
        assert actual is host
        reads.append(True)
        return replace(review, statement=b"changed") if changed[0] or (fault == "drift" and len(reads) > 1) else review

    def sign(directory, data, owner):
        calls.append(data)
        assert directory == tmp_path and owner == pin and data == statement
        if fault == "partial":
            raise ValueError("signer interrupted")
        return b"x" * 64 if fault == "wrong-signature" else key.sign(data)

    monkeypatch.setattr(managed, "prepare_public_five_key_source_selection", prepare)
    original_create = managed.journal._create
    def create(fd, name, raw):
        original_create(fd, name, raw)
        if (fault == "drift-after-pending" and name.endswith(".pending")) or (
            fault == "drift-after-receipt" and name.endswith(".json")
        ):
            changed[0] = True

    monkeypatch.setattr(managed.journal, "_create", create)
    monkeypatch.setattr(signer, "_pin", lambda fd: pin)
    monkeypatch.setattr(signer, "sign_with_existing_host_key", sign)
    def approval():
        return None if fault == "approval-missing" else review.fingerprint

    if fault:
        with pytest.raises(ValueError):
            managed.issue_public_five_key_source_selection(host, review, read_approval=approval, clock=lambda: now)
        if fault in ("partial", "wrong-signature", "drift-after-receipt"):
            with pytest.raises(ValueError):
                managed.issue_public_five_key_source_selection(host, review, read_approval=approval, clock=lambda: now)
            assert calls == [statement]
        else:
            assert not calls
        assert not list(tmp_path.glob("*.verified"))
    else:
        first = managed.issue_public_five_key_source_selection(host, review, read_approval=approval, clock=lambda: now)
        assert cohort.canonical(_verify_envelope(first, pin)) == statement
        # Full checks under the signer lock at each durable boundary.
        # No duplicate unlocked expensive cohort read before the lock.
        assert len(reads) == 5
        assert managed.issue_public_five_key_source_selection(host, review, read_approval=approval, clock=lambda: now) == first
        assert managed.read_committed_five_key_source_selection(host, review, read_approval=approval, clock=lambda: now) == first
        marker = next(tmp_path.glob("*.verified"))
        marker.unlink()
        with pytest.raises(ValueError):
            managed.read_committed_five_key_source_selection(host, review, read_approval=approval, clock=lambda: now)
        assert calls == [statement]


@pytest.mark.parametrize("parallel_bindings", [False, True])
def test_installer_publishes_only_the_approved_prepared_selection(monkeypatch, parallel_bindings):
    from scripts.devcontainer import managed_issuer_installer as installer
    from scripts.devcontainer import managed_native_owner_host_review as managed

    host, review, wire = object(), object(), b"exact-signed-public-selection"
    ports = dict(
        read_scope=lambda: "scope", read_assets=lambda: (), read_binding=lambda p, a: None,
        read_members=lambda: (), read_vmware_pins=lambda: (), clock=lambda: None,
        issued_at=None, expires_at=None, parallel_bindings=parallel_bindings,
    )
    def approval():
        return "selection-approval"

    observed = []

    def issue(actual, selected, *, read_approval, **incoming):
        assert actual is host and selected is review and read_approval is approval and incoming == ports
        observed.append("signed")
        return wire

    def publish(actual, *, read_selection, read_scope, read_assets, read_binding, clock, parallel_bindings):
        assert parallel_bindings is ports['parallel_bindings']
        assert actual is host and read_selection() == wire
        assert (read_scope, read_assets, read_binding, clock) == tuple(ports[k] for k in (
            "read_scope", "read_assets", "read_binding", "clock"
        ))
        observed.append("published")
        return {"state": "approval_required"}

    monkeypatch.setattr(managed, "issue_public_five_key_source_selection", issue)
    def read_committed(actual, selected, *, read_approval, clock):
        assert actual is host and selected is review and read_approval is approval and clock is ports["clock"]
        observed.append("durable-read")
        return wire

    monkeypatch.setattr(managed, "read_committed_five_key_source_selection", read_committed)
    monkeypatch.setattr(managed, "prepare_selected_five_key_review", publish)
    assert installer.publish_managed_native_key_review_selection(host, review, read_approval=approval, **ports) == {
        "state": "approval_required"
    }
    assert observed == ["signed", "durable-read", "published"]


def test_independent_binding_read_passes_are_parallel_and_exact(selection):
    from collections import Counter
    from threading import Barrier, Lock

    ports = _ports(selection)
    serial = cohort.prepare_five_key_review(**ports)
    original = ports['read_binding']
    barrier = Barrier(4, timeout=3)
    lock = Lock()
    seen = Counter()
    first_per_asset = {}

    def independent(purpose, asset):
        with lock:
            seen[purpose, asset] += 1
            first_per_asset[asset] = first_per_asset.get(asset, 0) + 1
            first = (asset == 'reference' or first_per_asset[asset] in (1, 4))
        if first:
            barrier.wait()
        return original(purpose, asset)

    parallel = cohort.prepare_five_key_review(
        **dict(ports, read_binding=independent), parallel_bindings=True
    )
    assert parallel == serial
    assert len(seen) == 10 and set(seen.values()) == {2}


def test_parallel_native_binding_drift_still_fails_closed(selection):
    from collections import Counter
    from threading import Lock

    ports = _ports(selection)
    original = ports['read_binding']
    lock = Lock()
    seen = Counter()

    def independent(purpose, asset):
        with lock:
            seen[purpose, asset] += 1
            count = seen[purpose, asset]
        value = original(purpose, asset)
        if purpose == 'independent_clock_reference' and count == 2:
            return replace(value, implementation_fingerprint='b' * 64)
        return value

    with pytest.raises(ValueError):
        cohort.prepare_five_key_review(**dict(ports, read_binding=independent), parallel_bindings=True)
    assert seen['independent_clock_reference', 'reference'] == 2
    assert len(seen) == 10 and set(seen.values()) == {2}


@pytest.mark.parametrize('drift_at, published', [(None, True), (2, False), (3, False), (4, True)])
def test_mailbox_requalifies_once_per_publication_boundary(selection, monkeypatch, tmp_path, drift_at, published):
    from dataclasses import asdict

    from scripts.devcontainer import combined_native_review_mailbox as mailbox
    from scripts.devcontainer import native_five_key_mailbox_transport as pipe
    from scripts.devcontainer import native_five_key_offer as offer

    ports = _ports(selection)
    plan = selection[1]['plan']
    scope = asdict(plan.scope)
    deployment = dict(
        deployment_ref='a' * 64, deployment_evidence_ref='b' * 64,
        source_owner_id=12, checker_id=13, cluster_id=scope['cluster'],
        expires_at=plan.expires_at.isoformat(),
    )
    independent = offer.independent_owner_ref(scope, deployment)
    from scripts.devcontainer import native_vmware_authority_key as authority
    selected = authority.prepare_vmware_authority_key_plan(
        scope=plan.scope, source=plan.source, read_scope=lambda: plan.scope,
        read_source=lambda: plan.source, read_deployment_owner=lambda: plan.deployment_owner,
        read_independent_owner_ref=lambda: independent, read_assets=ports['read_assets'],
        clock=ports['clock'], issued_at=plan.issued_at, expires_at=plan.expires_at,
    )
    intent = cohort.prepare_five_key_review(**dict(ports, read_authority_plan=lambda: selected))
    wire = cohort.public_intent_wire(intent)
    packet = dict(operation=pipe.PUBLISH, scope=scope, issued_at=plan.issued_at.isoformat(),
                  expires_at=plan.expires_at.isoformat(), intent_wire=wire.hex())
    calls = []
    written = {}
    monkeypatch.setattr(mailbox.host, '_require_host_context', lambda *args: tmp_path)
    monkeypatch.setattr(mailbox.host, '_locks', lambda *args: None)
    monkeypatch.setattr(mailbox, '_identity', lambda *args, **kwargs: (1, 2, 0, 0, 0o755))

    def owner(op, arg):
        assert arg is None
        if op == 'key-intent':
            calls.append(op)
            return '00' if len(calls) == drift_at else wire.hex()
        return {'scope': scope, 'deployment': deployment}[op]

    def write(directory, actual_scope, raw, name):
        assert actual_scope == scope and name in ('key-review-staged.json', offer.FILE)
        written[name] = raw
        return sha256(raw).hexdigest()

    monkeypatch.setattr(mailbox, '_write_public', write)
    monkeypatch.setattr(mailbox, '_read', lambda _directory, name: written.get(name))
    if drift_at is None:
        result = pipe.run_mailbox_request(packet, checkout=tmp_path, read_owner=owner, clock=ports['clock'])
        assert result['state'] == 'approval_required'
        assert not any(result[f] for f in offer.FLAGS)
    else:
        with pytest.raises(ValueError):
            pipe.run_mailbox_request(packet, checkout=tmp_path, read_owner=owner, clock=ports['clock'])
    assert len(calls) == (drift_at or 4)
    assert (offer.FILE in written) is published
    if drift_at in (3, 4, None):
        assert 'key-review-staged.json' in written
    if published:
        assert written[offer.FILE] == written['key-review-staged.json']
        assert offer.parse_key_offer(written[offer.FILE], now=ports['clock']())['scope'] == scope


def test_public_native_review_imports_without_any_application_runtime():
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    program = """
import importlib.abc,sys
class NoApp(importlib.abc.MetaPathFinder):
    def find_spec(self,fullname,path=None,target=None):
        if fullname == 'app' or fullname.startswith('app.'):
            raise ImportError('App unavailable in native host runtime')
sys.meta_path.insert(0,NoApp())
sys.path.insert(0,sys.argv[1])
from scripts.devcontainer.native_five_key_review import prepare_current_five_key_offer
from scripts.devcontainer.native_vmware_authority_key import prepare_vmware_authority_key_plan
from scripts.devcontainer.native_public_review_primitives import NativeWitnessScope,source_manifest_fingerprint
from scripts.devcontainer.managed_native_owner_host_review import prepare_public_five_key_source_selection
assert callable(prepare_current_five_key_offer)
assert callable(prepare_vmware_authority_key_plan)
assert callable(prepare_public_five_key_source_selection)
assert callable(source_manifest_fingerprint)
assert 'app' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-c', program, str(root)],
        cwd=root, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_bounded_read_sweep_measured_with_independent_delayed_sources(selection):
    import time

    ports = _ports(selection)
    reader = ports['read_binding']

    def delayed(purpose, asset):
        time.sleep(0.08)
        return reader(purpose, asset)

    ports['read_binding'] = delayed
    start = time.perf_counter()
    serial = cohort.prepare_five_key_review(**ports)
    serial_time = time.perf_counter() - start
    start = time.perf_counter()
    concurrent = cohort.prepare_five_key_review(**ports, parallel_bindings=True)
    concurrent_time = time.perf_counter() - start
    print(f'BOUNDED_NATIVE_READ_FIXTURE serial={serial_time:.3f}s parallel={concurrent_time:.3f}s')
    assert concurrent == serial
    assert concurrent_time < serial_time * 0.75


@pytest.mark.parametrize('fault', ['none', 'missing-dual', 'expired', 'native-drift', 'approval-drift', 'foreign'])
def test_managed_current_approved_review_rederives_exact_native_intent(selection, monkeypatch, fault):
    from dataclasses import asdict
    from types import SimpleNamespace

    from scripts.devcontainer import combined_vmware_network_source as vmware
    from scripts.devcontainer import managed_native_owner_host_review as managed
    from scripts.devcontainer import native_five_key_offer as offer

    transport, args, state = selection
    plan = args['plan']
    scope = plan.scope
    ports = _ports(selection)
    deployment = dict(
        deployment_ref='a' * 64, deployment_evidence_ref='b' * 64,
        source_owner_id=12, checker_id=13, cluster_id=scope.cluster,
        expires_at=plan.expires_at.isoformat(),
    )
    permit = SimpleNamespace(
        project=scope.project, cluster_id=scope.cluster, source_sha=scope.source,
        workspace_image=scope.image, connection_id=scope.connection_id,
        expires_at=plan.expires_at, deployment_ref=deployment['deployment_ref'],
        source_owner_id=12, checker_id=13,
    )
    host = SimpleNamespace(pin=plan.deployment_owner, permit=permit)

    prepared = cohort.prepare_current_five_key_offer(
        scope=scope, read_scope=lambda: scope, read_source=lambda: plan.source,
        read_deployment=lambda: deployment, read_deployment_owner=lambda: host.pin,
        read_assets=ports['read_assets'], read_binding=ports['read_binding'], clock=ports['clock'],
        issued_at=plan.issued_at, expires_at=plan.expires_at,
    )
    raw = prepared.offer_wire
    ref = sha256(raw).hexdigest()
    decision = dict(
        scope=asdict(scope), offer_fingerprint=ref, intent_fingerprint=prepared.intent.fingerprint,
        independent_owner_ref=prepared.intent.authority_plan.independent_owner_ref,
        owner_decision='7' * 64, checker_decision='8' * 64, **{f: False for f in offer.FLAGS},
    )
    reads = []

    class Workspace:
        def __init__(self, actual, *, scope, clock):
            assert actual is host and scope == asdict(plan.scope)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def _current(self):
            return None

        def read_key_deployment(self):
            return deployment

        def read_key_approved_context(self, fingerprint):
            reads.append(fingerprint)
            if fault == 'missing-dual':
                return None
            current = dict(decision)
            if fault == 'approval-drift' and len(reads) > 1:
                current['checker_decision'] = 'e' * 64
            return raw, current

    def native(members, *, expected_implementation, expected_powershell_sha256):
        assert members == plan.source.members
        assert (expected_implementation, expected_powershell_sha256) == ('5' * 64, '6' * 64)
        return replace(plan.source, source_fingerprint='f' * 64) if fault == 'native-drift' else plan.source

    monkeypatch.setattr(managed, 'ManagedNativeOwnerWorkspaceRead', Workspace)
    monkeypatch.setattr(vmware, 'read_vmware_source', native)
    kwargs = dict(
        scope=scope, offer_fingerprint=ref if fault != 'foreign' else '0' * 64,
        read_scope=lambda: scope, read_members=lambda: plan.source.members,
        read_vmware_pins=lambda: ('5' * 64, '6' * 64),
        read_assets=ports['read_assets'], read_binding=ports['read_binding'], clock=ports['clock'],
    )
    if fault == 'expired':
        state['now'] = plan.expires_at
    if fault == 'missing-dual':
        assert managed.prepare_managed_approved_five_key_review(host, **kwargs) is None
    elif fault == 'none':
        result = managed.prepare_managed_approved_five_key_review(host, **kwargs)
        assert result.prepared == prepared
        assert result.approval_wire == cohort.canonical(decision)
        assert reads == [ref, ref]
    else:
        with pytest.raises(ValueError):
            managed.prepare_managed_approved_five_key_review(host, **kwargs)
    assert not transport.writes


def test_key_approved_context_requires_exact_offer_and_distinct_approval(selection, monkeypatch):
    from dataclasses import asdict

    from scripts.devcontainer import combined_native_owner_review_workspace_job as job
    from scripts.devcontainer import managed_native_owner_host_review as managed
    from scripts.devcontainer import native_five_key_offer as offer

    _, args, _ = selection
    plan = args['plan']
    scope = asdict(plan.scope)
    ports = _ports(selection)
    deployment = dict(
        deployment_ref='a' * 64, deployment_evidence_ref='b' * 64,
        source_owner_id=12, checker_id=13, cluster_id=plan.scope.cluster,
        expires_at=plan.expires_at.isoformat(),
    )
    prepared = cohort.prepare_current_five_key_offer(
        scope=plan.scope, read_scope=lambda: plan.scope, read_source=lambda: plan.source,
        read_deployment=lambda: deployment, read_deployment_owner=lambda: plan.deployment_owner,
        read_assets=ports['read_assets'], read_binding=ports['read_binding'], clock=ports['clock'],
        issued_at=plan.issued_at, expires_at=plan.expires_at,
    )
    raw = prepared.offer_wire
    ref = sha256(raw).hexdigest()
    decision = dict(
        scope=scope, offer_fingerprint=ref, intent_fingerprint=prepared.intent.fingerprint,
        independent_owner_ref=prepared.intent.authority_plan.independent_owner_ref,
        owner_decision='7' * 64, checker_decision='8' * 64, **{f: False for f in offer.FLAGS},
    )
    packet = dict(schema=job.SCHEMA, operation='key-approved-context', scope=scope, offer_fingerprint=ref)
    assert job.qualify_request(packet) == packet
    with pytest.raises(ValueError):
        job.qualify_request(dict(packet, offer_fingerprint=None))

    reader = object.__new__(managed.ManagedNativeOwnerWorkspaceRead)
    reader.scope, reader.clock = scope, ports['clock']
    frame = [dict(offer_wire=raw.hex(), approval=decision)]
    monkeypatch.setattr(reader, '_read', lambda op, fingerprint: frame[0])
    assert reader.read_key_approved_context(ref) == (raw, decision)
    for changed in (
        dict(decision, checker_decision=decision['owner_decision']),
        dict(decision, intent_fingerprint='0' * 64),
        dict(decision, execution_authorized=True),
        dict(decision, offer_fingerprint='0' * 64),
    ):
        frame[0] = dict(offer_wire=raw.hex(), approval=changed)
        with pytest.raises(ValueError):
            reader.read_key_approved_context(ref)
    frame[0] = dict(offer_wire=raw.hex(), approval=decision)
    with pytest.raises(ValueError):
        reader.read_key_approved_context('0' * 64)
    frame[0] = None
    assert reader.read_key_approved_context(ref) is None


def test_exact_native_boundary_rejects_uncertain_or_unexpected_mutation(selection, monkeypatch):
    from scripts.devcontainer import native_provider_key_bootstrap as provider

    transport, args, _ = selection
    plan = args['plan']
    checks = []
    monkeypatch.setattr(provider, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(provider, 'require_native_audit', lambda *a, **kw: None)

    def after():
        checks.append('after')
        raise ValueError('fixture uncertain result')

    boundary = cohort._FiveKeyNativeBoundaryTransport(
        transport, 'fixture-root', plan, local=lambda: None,
        before_write=lambda: checks.append('before'), before_commit=lambda: None, after_write=after,
    )
    mount_path = '/v1/sys/mounts/' + plan.mount
    # Neither arbitrary writes nor unexpected exact operations can reach root.
    for path, body in (
        ('/v1/auth/token/create', {'policies': ['root']}),
        (f'/v1/{plan.mount}/keys/vmware-network-policy-v1', {'type': 'ed25519'}),
        (mount_path, {'type': 'kv'}),
    ):
        with pytest.raises(ValueError):
            boundary._request(path, token='fixture-root', method='POST', payload=body)
    assert not transport.writes
    with pytest.raises(ValueError):
        boundary._request(mount_path, token='fixture-root', method='POST', payload={'type': 'transit'})
    assert len(transport.writes) == 1 and checks[0] == 'before'
    # The physical mutation may have happened. No further native request or
    # retry can escape this uncertain boundary.
    with pytest.raises(ValueError):
        boundary._request('/v1/sys/mounts', token='fixture-root')
    with pytest.raises(ValueError):
        boundary._request(mount_path, token='fixture-root', method='POST', payload={'type': 'transit'})
    assert len(transport.writes) == 1


def test_exact_native_boundary_refuses_mount_created_during_deep_read(selection, monkeypatch):
    from scripts.devcontainer import native_provider_key_bootstrap as provider

    transport, args, _ = selection
    plan = args['plan']
    monkeypatch.setattr(provider, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(provider, 'require_native_audit', lambda *a, **kw: None)

    def drift():
        transport.mounts[plan.mount + '/'] = {'type': 'transit'}

    boundary = cohort._FiveKeyNativeBoundaryTransport(
        transport, 'fixture-root', plan, local=lambda: None,
        before_write=drift, before_commit=lambda: None, after_write=lambda: None,
    )
    with pytest.raises(ValueError):
        boundary._request('/v1/sys/mounts/' + plan.mount, token='fixture-root', method='POST', payload={'type': 'transit'})
    assert not transport.writes


def test_exact_native_boundary_refuses_approval_changed_during_native_readback(selection, monkeypatch):
    from scripts.devcontainer import native_provider_key_bootstrap as provider

    transport, args, _ = selection
    plan = args['plan']
    monkeypatch.setattr(provider, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(provider, 'require_native_audit', lambda *a, **kw: None)
    current = [True]
    original = transport._request

    def native(path, token=None, method='GET', payload=None):
        result = original(path, token=token, method=method, payload=payload)
        if path == '/v1/sys/mounts' and method == 'GET':
            current[0] = False
        return result

    def before_commit():
        if not current[0]:
            raise ValueError('fixture approval changed during readback')

    monkeypatch.setattr(transport, '_request', native)
    boundary = cohort._FiveKeyNativeBoundaryTransport(
        transport, 'fixture-root', plan, local=lambda: None, before_write=lambda: None,
        before_commit=before_commit, after_write=lambda: None,
    )
    with pytest.raises(ValueError):
        boundary._request('/v1/sys/mounts/' + plan.mount, token='fixture-root', method='POST', payload={'type': 'transit'})
    assert not transport.writes


def test_existing_development_separates_approval_and_operation_windows(selection):
    from datetime import timedelta

    from scripts.devcontainer import native_five_key_offer as offer

    _, args, _ = selection
    p = args['plan']
    ports = _ports(selection)
    issued = ports['clock']()
    approval_deadline = issued + timedelta(minutes=15)
    upper = approval_deadline + timedelta(minutes=30)
    dep = dict(deployment_ref='a'*64, deployment_evidence_ref='b'*64,
               source_owner_id=12, checker_id=13, cluster_id=p.scope.cluster,
               expires_at=upper.isoformat())
    result = cohort.prepare_current_five_key_offer(
        scope=p.scope, read_scope=lambda: p.scope, read_source=lambda: p.source,
        read_deployment=lambda: dep, read_deployment_owner=lambda: p.deployment_owner,
        read_assets=ports['read_assets'], read_binding=ports['read_binding'],
        clock=ports['clock'], issued_at=issued, expires_at=upper,
        approval_expires_at=approval_deadline,
        legacy_binding=dict(mode=offer.LEGACY_MODE, operator_subject_ref='1'*64,
                            permit_ref='2'*64, subject_approval_ref='3'*64))
    data = offer.parse_key_offer(result.offer_wire, now=issued)
    assert data['approval_expires_at'] == approval_deadline.isoformat()
    assert data['expires_at'] == upper.isoformat()
    assert offer.decision_open(data, now=approval_deadline - timedelta(seconds=1))
    assert not offer.decision_open(data, now=approval_deadline)
    # Exact immutable offer can be read after the decision deadline, but
    # only a prior committed approval may authorize a bounded operation.
    checker_at = approval_deadline - timedelta(seconds=25)
    lease = offer.operation_window(data, checker_approved_at=checker_at)
    assert lease == checker_at + timedelta(minutes=30)
    with pytest.raises(ValueError):
        offer.operation_window(data, checker_approved_at=approval_deadline)
    assert offer.parse_key_offer(result.offer_wire, now=approval_deadline) == data
    with pytest.raises(ValueError):
        offer.parse_key_offer(result.offer_wire, now=upper)
