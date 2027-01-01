"""The pure stock approval bridge must reproduce the native role's exact intent."""

from copy import deepcopy
from hashlib import sha256

import pytest
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_managed_native_dns_policy_adoption_4800 import prepared_adoption as prepared_adoption
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _END, _TARGETS

from scripts.devcontainer import native_dns_base_context as base
from scripts.devcontainer import native_dns_policy_input_offer as offer
from scripts.devcontainer import native_dns_policy_stock_review as stock
from scripts.devcontainer import native_dns_stock_approval as bridge
from scripts.devcontainer import native_preinstall_dns_policy_role_job as role


def checked(prepared_adoption):
    f, host, selected, _, _, inputs = prepared_adoption
    now = inputs['clock']()
    scope = selected.request['scope']
    deployment = dict(
        deployment_ref=host.permit.deployment_ref,
        deployment_evidence_ref='e' * 64,
        source_owner_id=host.permit.source_owner_id,
        checker_id=host.permit.checker_id,
        cluster_id=scope['cluster'],
        expires_at=_END.isoformat(),
    )
    packet = base.build_base_context(
        scope=scope, deployment=deployment, context=_context(), targets=_TARGETS, expires_at=_END, now=now
    )
    req = stock.prepare_offer_request(host, selected, packet, issued_at=now, expires_at=_END, now=now)
    signed = stock.qualify_selection(req['selection'], scope=scope, now=now)
    custody = f['ports']['read_custody']()
    source = selected.catalog['sources']['dns_resolution']
    pin = {k: source[k] for k in ('public_key', 'authority_ref')}
    basis = stock.derive_offer_basis(req, signed, custody, dns_metadata=pin)
    raw = offer.build_input_offer_from_base_packet(basis=basis, packet=packet, issued_at=now, expires_at=_END, now=now)
    declared = offer.prepare_declaration(
        raw,
        provider_policy_reference='explicit fixture DNS policy',
        rows=[dict(asset_id=t.asset_id, name='fixture.example.invalid', expected_ipv4='192.0.2.5') for t in _TARGETS],
        base_context=_context(),
        targets=_TARGETS,
        scope_expires_at=_END,
        now=now,
    )
    data = offer.parse_input_offer(raw, now=now)
    approval = dict(
        schema='kaori.automation.native_dns_policy_dual_approval.v1',
        scope=scope,
        offer_fingerprint=sha256(raw).hexdigest(),
        declaration_fingerprint=declared.fingerprint,
        policy_review_fingerprint=declared.review.fingerprint,
        provider_policy_ref=declared.provider_policy_ref,
        registration_fingerprint=data['registration_fingerprint'],
        catalog_fingerprint=data['catalog_fingerprint'],
        owner_decision='1' * 64,
        checker_decision='2' * 64,
        source_owner_id=data['source_owner_id'],
        checker_id=data['checker_id'],
        expires_at=data['expires_at'],
        policy_sign_publish_adopt_authorized=True,
        **{k: False for k in offer.FLAGS},
    )
    approved = dict(offer_wire=raw.hex(), declaration_wire=declared.wire.hex(), approval=approval)
    return req, approved, custody, pin, now


def test_pure_stock_packet_matches_typed_role_and_exact_approval(prepared_adoption):
    req, approved, custody, pin, now = checked(prepared_adoption)
    packet = bridge.build_stock_role_packet(req, approved, custody, dns_metadata=pin, now=now)
    intent, record = role.qualify_role_packet(packet, clock=lambda: now)
    assert record == custody and intent.fingerprint == packet['intent_fingerprint']
    assert intent.review.fingerprint == approved['approval']['policy_review_fingerprint']
    assert bridge.require_stock_approval(req, approved, packet, now=now)['claim_fingerprint'] == intent.fingerprint
    for defect in ('same-checker', 'changed-wire', 'changed-root', 'wrong-scope', 'changed-decision'):
        bad = deepcopy(approved)
        bad_packet = deepcopy(packet)
        if defect == 'same-checker':
            bad['approval']['checker_decision'] = bad['approval']['owner_decision']
        elif defect == 'changed-wire':
            bad['declaration_wire'] = '00'
        elif defect == 'changed-root':
            bad_packet['owner']['public_key'] = 'f' * 64
        elif defect == 'wrong-scope':
            bad_packet['scope']['connection_id'] += 1
        else:
            bad['approval']['policy_sign_publish_adopt_authorized'] = False
        with pytest.raises(ValueError):
            bridge.require_stock_approval(req, bad, bad_packet, now=now)


def test_stock_claim_commits_only_exact_signed_native_wire_and_never_retries(prepared_adoption, monkeypatch):
    from scripts.devcontainer import native_dns_stock_journal as journal

    f, host, selected, _, _, _ = prepared_adoption
    req, approved, custody, pin, now = checked(prepared_adoption)
    packet = bridge.build_stock_role_packet(req, approved, custody, dns_metadata=pin, now=now)
    current = approved

    def read():
        return current

    claim = journal.StockDnsSigningJournal(host.directory, req, packet, read_approved=read, clock=lambda: now)
    assert claim.read_claim() is None
    assert claim.claim_once() == packet['intent_fingerprint']
    assert claim.read_claim() == packet['intent_fingerprint']
    with pytest.raises(ValueError):
        claim.claim_once()
    signature = f['keys']['dns-policy'].sign(bytes.fromhex(packet['statement']))
    with pytest.raises(ValueError):
        claim.record_signature(bytes(64))
    current = {**approved, 'approval': {**approved['approval'], 'checker_decision': '3' * 64}}
    with pytest.raises(ValueError):
        claim.record_signature(signature)
    current = approved
    completed = claim.record_signature(signature)
    assert completed['generation'] == sha256(bytes.fromhex(completed['wire'])).hexdigest()
    assert claim.read_signed() == completed
    with pytest.raises(ValueError):
        claim.claim_once()
    current = None
    with pytest.raises(ValueError):
        claim.read_signed()


def test_stock_role_bridge_claim_then_current_then_exact_verified_completion(prepared_adoption, monkeypatch):
    from types import SimpleNamespace

    from scripts.devcontainer import native_dns_stock_journal as journal
    from scripts.devcontainer import native_dns_stock_role as stock_role

    f, host, selected, _, _, _ = prepared_adoption
    req, approved, custody, pin, now = checked(prepared_adoption)
    current = approved

    def read_approved(fp):
        assert fp == approved['approval']['offer_fingerprint']
        if current is None:
            return None
        return bytes.fromhex(current['offer_wire']), bytes.fromhex(current['declaration_wire']), current['approval']

    monkeypatch.setattr(stock, 'host_reader', lambda *a, **kw: lambda op, arg: req['selection'])
    workspace = SimpleNamespace(read_dns_approved_context=read_approved)
    owner = journal.signing_owner_reader(
        host,
        selected,
        req,
        workspace,
        None,
        offer_fingerprint=approved['approval']['offer_fingerprint'],
        clock=lambda: now,
    )
    actual_raw = bytes.fromhex(approved['offer_wire'])

    def context(request, *, checkout, read_owner, clock, operation):
        return operation(
            actual_raw, lambda **kw: actual_raw, SimpleNamespace(current=lambda: custody), lambda purpose: pin, object()
        )

    monkeypatch.setattr(stock, '_run_stock_context', context)
    calls = []

    def native(packet, *, checkout, clock, read_current, claim_once, record_signature):
        calls.append('claim')
        assert claim_once(packet) == packet['intent_fingerprint']
        expected = bridge.require_stock_approval(req, approved, packet, now=now)
        for _ in range(4):
            calls.append('current')
            assert read_current() == expected
        calls.append('sign')
        return record_signature(f['keys']['dns-policy'].sign(bytes.fromhex(packet['statement'])))

    monkeypatch.setattr(stock_role, 'invoke_stock_dns_role', native)

    def finish(request, packet, result, *, read_current, ports, clock):
        assert read_current()['claim_fingerprint'] == packet['intent_fingerprint']
        assert owner('signed-readback', sha256(bridge.canonical(packet)).hexdigest()) == result
        calls.append('finish')
        return result

    result = stock_role.run_stock_signing(req, checkout='fixture', read_owner=owner, clock=lambda: now, finish=finish)
    assert result['generation'] == sha256(bytes.fromhex(result['wire'])).hexdigest()
    assert calls == ['claim', 'current', 'current', 'current', 'current', 'sign', 'finish']
    with pytest.raises(ValueError):
        stock_role.run_stock_signing(req, checkout='fixture', read_owner=owner, clock=lambda: now, finish=finish)
    assert calls.count('sign') == 1
    current = None
    with pytest.raises(ValueError):
        owner('approval', approved['approval']['offer_fingerprint'])


def test_stock_public_roles_mount_only_exact_generation_and_verify_native_policy(prepared_adoption, monkeypatch):
    from app.infrastructure_automation.remote_combined_dns_policy import qualify_combined_dns_policy
    from scripts.devcontainer import native_dns_stock_journal as journal
    from scripts.devcontainer import native_dns_stock_public_role as public
    from scripts.devcontainer import native_dns_stock_publication as publication

    f, host, _, _, _, _ = prepared_adoption
    req, approved, custody, pin, now = checked(prepared_adoption)
    packet = bridge.build_stock_role_packet(req, approved, custody, dns_metadata=pin, now=now)
    claim = journal.StockDnsSigningJournal(
        host.directory, req, packet, read_approved=lambda: approved, clock=lambda: now
    )
    claim.claim_once()
    result = claim.record_signature(f['keys']['dns-policy'].sign(bytes.fromhex(packet['statement'])))
    guard = publication.expected_guard(packet, result)
    for mode in ('writer', 'reader'):
        args = publication.public_role_command(
            req['scope'], result['generation'], mode, checkout='/home/fixture/KAORI', nonce='a' * 32
        )
        mounts = [args[i + 1] for i, arg in enumerate(args) if arg == '--mount']
        assert len(mounts) == 3 and result['generation'] in mounts[-1]
        assert all('readonly' in m for m in mounts[:2])
        assert ('readonly' in mounts[-1]) == (mode == 'reader') and args[args.index('--network') + 1] == 'none'
        assert args[args.index('--user') + 1] == ('0:0' if mode == 'writer' else '1000:1000')
    reads = []

    def read_current():
        reads.append(True)
        return guard

    def writer(**kw):
        intent = kw['read_current_intent']()
        assert kw['read_signed']().generation == result['generation']
        assert intent.fingerprint == packet['intent_fingerprint']
        assert kw['read_active_generation']() is None
        return 'published'

    monkeypatch.setattr(public.installer, 'publish_preinstall_native_dns_policy', writer)
    monkeypatch.setattr(public.os, 'geteuid', lambda: 0)
    assert (
        public.run_public_role('writer', packet, result, read_current=read_current, clock=lambda: now)['state']
        == 'published'
    )

    def reader(**kw):
        return qualify_combined_dns_policy(
            bytes.fromhex(result['wire']),
            root_public_key=kw['expected_root_public_key'],
            expected_fingerprint=kw['expected_policy_fingerprint'],
            base_context=kw['base_context'],
            targets=kw['targets'],
            scope_expires_at=kw['scope_expires_at'],
            now=kw['now'],
        )

    monkeypatch.setattr(public, 'read_protected_combined_dns_policy', reader)
    monkeypatch.setattr(public.os, 'geteuid', lambda: 1000)
    assert (
        public.run_public_role('reader', packet, result, read_current=read_current, clock=lambda: now)['state']
        == 'verified'
    )
    assert len(reads) >= 4
    with pytest.raises(ValueError):
        public.run_public_role(
            'reader', packet, result, read_current=lambda: {**guard, 'claim_fingerprint': 'f' * 64}, clock=lambda: now
        )


def test_stock_adoption_real_owner_signature_binds_decisions_and_preserves_registration(prepared_adoption, monkeypatch):
    from scripts.devcontainer import managed_native_owner_registration as registration
    from scripts.devcontainer import native_dns_stock_adoption as adoption
    from scripts.devcontainer import native_dns_stock_journal as journal

    f, host, selected, _, _, _ = prepared_adoption
    req, approved, custody, pin, now = checked(prepared_adoption)
    packet = bridge.build_stock_role_packet(req, approved, custody, dns_metadata=pin, now=now)
    claim = journal.StockDnsSigningJournal(
        host.directory, req, packet, read_approved=lambda: approved, clock=lambda: now
    )
    claim.claim_once()
    result = claim.record_signature(f['keys']['dns-policy'].sign(bytes.fromhex(packet['statement'])))
    reads = []
    current = approved

    def read_approved():
        return current

    def mounted():
        reads.append(True)
        return dict(
            state='verified', generation=result['generation'], execution_authorized=False, mutation_authorized=False
        )

    calls = []
    original = adoption.issuer.sign_with_existing_host_key

    def sign(*args):
        calls.append(True)
        return original(*args)

    monkeypatch.setattr(adoption.issuer, 'sign_with_existing_host_key', sign)
    before = (host.directory / registration.ACTIVE).read_bytes()
    args = dict(read_approved=read_approved, read_signed=claim.read_signed, read_published=mounted, clock=lambda: now)
    assert adoption.install_stock_dns_adoption(host, selected, req, packet, result, **args) == result['generation']
    assert (host.directory / registration.ACTIVE).read_bytes() == before
    assert len(calls) == 1 and len(reads) >= 3
    assert adoption.install_stock_dns_adoption(host, selected, req, packet, result, **args) == result['generation']
    assert len(calls) == 1
    current = None
    with pytest.raises(ValueError):
        adoption.install_stock_dns_adoption(host, selected, req, packet, result, **args)


def test_stock_delivery_composes_one_native_sign_publication_independent_host_read_and_adoption(
    prepared_adoption, monkeypatch
):
    from types import SimpleNamespace

    from scripts.devcontainer import managed_native_owner_registration as registration
    from scripts.devcontainer import native_dns_stock_journal as journal
    from scripts.devcontainer import native_dns_stock_publication as publication
    from scripts.devcontainer import native_dns_stock_role as stock_role

    f, host, selected, _, _, _ = prepared_adoption
    host.context = 'fixture'
    req, approved, custody, pin, now = checked(prepared_adoption)

    def read_approved(fp):
        assert fp == approved['approval']['offer_fingerprint']
        return bytes.fromhex(approved['offer_wire']), bytes.fromhex(approved['declaration_wire']), approved['approval']

    monkeypatch.setattr(stock, 'host_reader', lambda *a, **kw: lambda op, arg: req['selection'])
    workspace = SimpleNamespace(read_dns_approved_context=read_approved)
    owner = journal.signing_owner_reader(
        host,
        selected,
        req,
        workspace,
        None,
        offer_fingerprint=approved['approval']['offer_fingerprint'],
        clock=lambda: now,
    )
    raw = bytes.fromhex(approved['offer_wire'])
    monkeypatch.setattr(
        stock,
        '_run_stock_context',
        lambda request, **kw: kw['operation'](
            raw, lambda **kw: raw, SimpleNamespace(current=lambda: custody), lambda purpose: pin, object()
        ),
    )
    calls = []

    def native(packet, *, checkout, clock, read_current, claim_once, record_signature):
        assert claim_once(packet) == packet['intent_fingerprint']
        for _ in range(4):
            assert read_current()['claim_fingerprint'] == packet['intent_fingerprint']
        calls.append('native-sign')
        return record_signature(f['keys']['dns-policy'].sign(bytes.fromhex(packet['statement'])))

    monkeypatch.setattr(stock_role, 'invoke_stock_dns_role', native)

    def publish(request, packet, result, *, checkout, ports, read_current, read_signed, clock):
        assert read_signed() == result and read_current()['claim_fingerprint'] == packet['intent_fingerprint']
        calls.append('public-write-read')
        return dict(
            state='verified', generation=result['generation'], execution_authorized=False, mutation_authorized=False
        )

    monkeypatch.setattr(publication, 'publish_stock_policy_generation', publish)

    def reader(mode, packet, result, *, checkout, read_current, read_signed, clock, docker_context):
        assert mode == 'reader' and docker_context == 'fixture'
        assert read_signed() == result and read_current(deep=False)['claim_fingerprint'] == packet['intent_fingerprint']
        calls.append('independent-host-reader')
        return dict(
            state='verified', generation=result['generation'], execution_authorized=False, mutation_authorized=False
        )

    monkeypatch.setattr(publication, 'invoke_public_role', reader)
    before = (host.directory / registration.ACTIVE).read_bytes()
    result = stock_role.run_stock_approved_delivery(req, checkout='fixture', read_owner=owner, clock=lambda: now)
    assert result['state'] == 'dns_policy_adopted' and owner('delivery-result', result) == result
    assert calls[:2] == ['native-sign', 'public-write-read'] and calls.count('independent-host-reader') >= 3
    assert (host.directory / registration.ACTIVE).read_bytes() == before
    with pytest.raises(ValueError):
        journal.signing_owner_reader(
            host,
            selected,
            req,
            workspace,
            None,
            offer_fingerprint=approved['approval']['offer_fingerprint'],
            clock=lambda: now,
        )
    assert calls.count('native-sign') == 1


def test_stock_registered_generation_port_consumes_exact_durable_adoption_only(prepared_adoption, monkeypatch):
    from scripts.devcontainer import managed_native_owner_host_review as host_review
    from scripts.devcontainer import native_dns_stock_adoption as adoption
    from scripts.devcontainer import native_dns_stock_journal as journal
    from scripts.devcontainer import native_dns_stock_publication as publication

    f, host, selected, _, _, _ = prepared_adoption
    host.context = 'fixture'
    req, approved, custody, pin, now = checked(prepared_adoption)
    packet = bridge.build_stock_role_packet(req, approved, custody, dns_metadata=pin, now=now)
    with adoption.registered_dns_policy_port(host, selected, clock=lambda: now) as read:
        assert read() is None
    claim = journal.StockDnsSigningJournal(
        host.directory, req, packet, read_approved=lambda: approved, clock=lambda: now
    )
    claim.claim_once()
    result = claim.record_signature(f['keys']['dns-policy'].sign(bytes.fromhex(packet['statement'])))
    expected = dict(
        state='verified', generation=result['generation'], execution_authorized=False, mutation_authorized=False
    )
    adoption.install_stock_dns_adoption(
        host,
        selected,
        req,
        packet,
        result,
        read_approved=lambda: approved,
        read_signed=claim.read_signed,
        read_published=lambda: expected,
        clock=lambda: now,
    )
    current = approved

    class Workspace:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read_dns_approved_context(self, fp):
            assert fp == approved['approval']['offer_fingerprint']
            if current is None:
                return None
            return bytes.fromhex(current['offer_wire']), bytes.fromhex(current['declaration_wire']), current['approval']

    monkeypatch.setattr(host_review, 'ManagedNativeOwnerWorkspaceRead', Workspace)
    calls = []

    def reader(mode, packet, result, *, checkout, read_current, read_signed, clock, docker_context):
        assert mode == 'reader' and read_current()['claim_fingerprint'] == packet['intent_fingerprint']
        assert read_signed() == result
        calls.append('readonly')
        return expected

    monkeypatch.setattr(publication, 'invoke_public_role', reader)
    with adoption.registered_dns_policy_port(host, selected, clock=lambda: now) as read:
        assert read() == result['generation']
    assert calls == ['readonly', 'readonly']
    current = None
    with pytest.raises(ValueError):
        with adoption.registered_dns_policy_port(host, selected, clock=lambda: now):
            pytest.fail('revoked decision must not reach package preparation')


def test_late_adoption_approval_invalidates_mount_before_physical_owner_signature(prepared_adoption, monkeypatch):
    from scripts.devcontainer import native_dns_stock_adoption as adoption
    from scripts.devcontainer import native_dns_stock_journal as journal

    f, host, selected, _, _, _ = prepared_adoption
    req, approved, custody, pin, now = checked(prepared_adoption)
    packet = bridge.build_stock_role_packet(req, approved, custody, dns_metadata=pin, now=now)
    claim = journal.StockDnsSigningJournal(
        host.directory, req, packet, read_approved=lambda: approved, clock=lambda: now
    )
    claim.claim_once()
    result = claim.record_signature(f['keys']['dns-policy'].sign(bytes.fromhex(packet['statement'])))
    reference = sha256(selected.wire).hexdigest()
    pending = host.directory / ('native-dns-policy-adoption-' + reference + '.pending')
    mounted_reads = []
    valid = True

    def read_approval():
        nonlocal valid
        if pending.exists() and len(mounted_reads) >= 2:
            valid = False
        return approved

    def read_published():
        mounted_reads.append(True)
        if not valid:
            return None
        return dict(
            state='verified', generation=result['generation'], execution_authorized=False, mutation_authorized=False
        )

    calls = []
    monkeypatch.setattr(adoption.issuer, 'sign_with_existing_host_key', lambda *args: calls.append(True))
    with pytest.raises(ValueError):
        adoption.install_stock_dns_adoption(
            host,
            selected,
            req,
            packet,
            result,
            read_approved=read_approval,
            read_signed=claim.read_signed,
            read_published=read_published,
            clock=lambda: now,
        )
    assert pending.exists() and not calls


def test_stock_role_requalifies_full_source_before_signature_and_after_verified_signature(
    prepared_adoption, monkeypatch
):
    from types import SimpleNamespace

    from scripts.devcontainer import native_dns_stock_role as stock_role

    f, _, _, _, _, _ = prepared_adoption
    req, approved, custody, pin, now = checked(prepared_adoption)
    packet = bridge.build_stock_role_packet(req, approved, custody, dns_metadata=pin, now=now)
    signature = f['keys']['dns-policy'].sign(bytes.fromhex(packet['statement']))
    expected = bridge.require_stock_approval(req, approved, packet, now=now)
    checks = []
    retired = []

    class Stream:
        closed = False

        def close(self):
            self.closed = True

        def read(self, n):
            return b''

    process = SimpleNamespace(stdin=Stream(), stdout=Stream(), wait=lambda **kw: 0)

    class Frames:
        buffer = b''

        def __init__(self, *args):
            self.rows = iter([{'op': 'current'}] * 4 + [{'signature': signature.hex()}])

        def send(self, value):
            pass

        def receive(self):
            return next(self.rows)

    monkeypatch.setattr(stock_role.subprocess, 'Popen', lambda *a, **kw: process)
    monkeypatch.setattr(stock_role, '_Frames', Frames)
    monkeypatch.setattr(stock_role, '_stop', lambda *a, **kw: None)
    monkeypatch.setattr(stock_role, 'require_signer_child_absent', lambda **kw: retired.append(True))

    def current(*, deep):
        checks.append(deep)
        return expected

    def complete(sig):
        assert sig == signature and retired
        wire = bridge.canonical(
            dict(payload=__import__('json').loads(bytes.fromhex(packet['statement'])), signature=sig.hex())
        )
        return dict(
            intent_fingerprint=packet['intent_fingerprint'],
            review_fingerprint=packet['review_fingerprint'],
            generation=sha256(wire).hexdigest(),
            wire=wire.hex(),
            execution_authorized=False,
            mutation_authorized=False,
        )

    result = stock_role.invoke_stock_dns_role(
        packet,
        checkout='/home/fixture/KAORI',
        clock=lambda: now,
        read_current=current,
        claim_once=lambda value: value['intent_fingerprint'],
        record_signature=complete,
    )
    assert result['generation'] and checks == [False, False, True, False, True, False, False]
