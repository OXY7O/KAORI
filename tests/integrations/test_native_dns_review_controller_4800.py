"""Dedicated review-only installer activation and one-shot UI approval cycle."""

import pytest
from test_native_dns_stock_approval_4800 import checked
from test_native_dns_stock_approval_4800 import package_fixture as package_fixture
from test_native_dns_stock_approval_4800 import prepared as prepared
from test_native_dns_stock_approval_4800 import prepared_adoption as prepared_adoption
from test_native_dns_stock_approval_4800 import witness_fixture as witness_fixture

from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer import native_dns_policy_stock_review as stock
from scripts.devcontainer import native_dns_review_controller as cycle


def test_review_service_has_distinct_activation_and_waits_for_actual_dual_approval(prepared_adoption, monkeypatch):
    f, host, selected, _, _, inputs = prepared_adoption
    now = inputs['clock']()
    req, approved, custody, pin, _ = checked(prepared_adoption)
    unit = 'fixture DNS review unit'
    activation = cycle.review_activation_fingerprint(host, selected, unit, now=now)
    started = []
    monkeypatch.setattr(cycle.issuer, 'controller_activation_ready', lambda *a: True)
    monkeypatch.setattr(
        registration,
        'read_registered_source_enrollment',
        lambda *args, **kw: dict(registered_count=1, unavailable_count=3),
    )
    with pytest.raises(ValueError):
        cycle.activate_review_controller(
            host,
            unit,
            read_approval=lambda: None,
            start=lambda: started.append(True),
            active=lambda: bool(started),
            clock=lambda: now,
        )
    assert not started and not cycle.review_controller_active(host, selected, unit, now=now)
    cycle.activate_review_controller(
        host,
        unit,
        read_approval=lambda: activation,
        start=lambda: started.append(True),
        active=lambda: bool(started),
        clock=lambda: now,
    )
    assert started == [True] and cycle.review_controller_active(host, selected, unit, now=now)
    assert not registration.native_owner_controller_active(host, unit)

    visible = None
    decisions = None
    base = None
    calls = []
    data = approved['approval']
    result = dict(
        state='dns_policy_review_required',
        offer_wire=approved['offer_wire'],
        offer_fingerprint=data['offer_fingerprint'],
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )

    class Workspace:
        def __init__(self, *args, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read_dns_base_context(self):
            return base

        def read_dns_offer_for_registration(self, fp):
            return None

        def read_dns_input_offer(self, fp):
            return visible if fp == result['offer_fingerprint'] else None

        def read_dns_approved_context(self, fp):
            return decisions

    from scripts.devcontainer import managed_native_owner_host_review as host_review

    monkeypatch.setattr(host_review, 'ManagedNativeOwnerWorkspaceRead', Workspace)

    def prepare(*args, **kw):
        nonlocal visible
        calls.append('prepare')
        visible = bytes.fromhex(result['offer_wire'])
        return result

    monkeypatch.setattr(stock, 'prepare_registered_dns_policy_input_review', prepare)
    from hashlib import sha256

    from scripts.devcontainer import native_dns_stock_adoption as adoption
    from scripts.devcontainer import native_dns_stock_approval as bridge
    from scripts.devcontainer import native_dns_stock_journal as signing

    adopted = {}
    packet = bridge.build_stock_role_packet(req, approved, custody, dns_metadata=pin, now=now)

    def complete(*args, **kw):
        calls.append('deliver')
        claim = signing.StockDnsSigningJournal(
            host.directory, req, packet, read_approved=lambda: approved, clock=lambda: now
        )
        claim.claim_once()
        signed = claim.record_signature(f['keys']['dns-policy'].sign(bytes.fromhex(packet['statement'])))
        published = dict(
            state='verified', generation=signed['generation'], execution_authorized=False, mutation_authorized=False
        )
        generation = adoption.install_stock_dns_adoption(
            host,
            selected,
            req,
            packet,
            signed,
            read_approved=lambda: approved,
            read_signed=claim.read_signed,
            read_published=lambda: published,
            clock=lambda: now,
        )
        body = adoption.adoption_statement(req, approved, packet, signed, now=now)
        adopted.update(
            state='dns_policy_adopted',
            generation=generation,
            packet_fingerprint=sha256(bridge.canonical(packet)).hexdigest(),
            adoption_fingerprint=sha256(bridge.canonical(body)).hexdigest(),
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )
        return adopted

    monkeypatch.setattr(stock, 'complete_registered_dns_policy_review', complete)
    from contextlib import contextmanager

    @contextmanager
    def port(*args, **kw):
        yield lambda: adopted['generation'] if 'deliver' in calls else None

    monkeypatch.setattr(adoption, 'registered_dns_policy_port', port)
    assert cycle.run_review_cycle(host, unit, clock=lambda: now) == 'access_preparation_required'
    assert not calls
    base = req['base_packet']
    assert cycle.run_review_cycle(host, unit, clock=lambda: now) == 'dns_policy_review_required'
    assert cycle.run_review_cycle(host, unit, clock=lambda: now) == 'dns_policy_review_required'
    assert calls == ['prepare']
    decisions = (bytes.fromhex(approved['offer_wire']), bytes.fromhex(approved['declaration_wire']), data)
    assert cycle.run_review_cycle(host, unit, clock=lambda: now) == 'dns_policy_adopted'
    assert cycle.run_review_cycle(host, unit, clock=lambda: now) == 'dns_policy_adopted'
    assert calls == ['prepare', 'deliver']
    assert not registration.native_owner_controller_active(host, unit)


def test_installer_prepares_only_dedicated_review_unit(prepared_adoption, monkeypatch, tmp_path):
    from scripts.devcontainer import managed_issuer_installer as installer

    _, host, selected, _, _, inputs = prepared_adoption
    now = inputs['clock']()
    unit_directory = tmp_path / 'units'
    unit_directory.mkdir(mode=0o700)
    calls = []
    monkeypatch.setattr(cycle.issuer, 'controller_activation_ready', lambda *a: True)
    monkeypatch.setattr(
        registration,
        'read_registered_source_enrollment',
        lambda *a, **kw: dict(registered_count=1, unavailable_count=3),
    )
    prepared = installer.prepare_registered_native_dns_review_unit(
        host,
        root='/home/fixture/KAORI',
        unit_directory=unit_directory,
        reload=lambda: calls.append('reload'),
        clock=lambda: now,
    )
    unit = prepared['unit']
    assert unit.startswith('kaori-managed-native-dns-review-')
    text = (unit_directory / unit).read_text()
    assert '--native-dns-review-loop' in text and '--native-source-loop' not in text
    assert prepared['package_activation_authorized'] is False and calls == ['reload']
    installer.activate_registered_native_dns_review_unit(
        host,
        root='/home/fixture/KAORI',
        unit_directory=unit_directory,
        read_approval=lambda: prepared['activation_fingerprint'],
        start=lambda u: calls.append(u),
        active=lambda u: u in calls,
        clock=lambda: now,
    )
    assert calls == ['reload', unit]
    assert cycle.review_controller_active(host, selected, text, now=now)
    assert not registration.native_owner_controller_active(host, text)


def test_expired_review_requires_explicit_owner_refresh_and_preserves_old_attempt(prepared_adoption, monkeypatch):
    from datetime import timedelta
    from hashlib import sha256

    from scripts.devcontainer import managed_native_owner_host_review as host_review
    from scripts.devcontainer import native_dns_policy_input_offer as offer
    from scripts.devcontainer import native_dns_review_refresh as refresh_contract

    _, host, selected, _, _, inputs = prepared_adoption
    now = inputs['clock']()
    req, approved, custody, pin, _ = checked(prepared_adoption)
    unit = 'fixture review unit'
    current = now
    old_expiry = now + timedelta(seconds=5)
    activation = cycle.review_activation_fingerprint(host, selected, unit, now=now)
    monkeypatch.setattr(cycle.issuer, 'controller_activation_ready', lambda *a: True)
    monkeypatch.setattr(
        registration,
        'read_registered_source_enrollment',
        lambda *a, **kw: dict(registered_count=1, unavailable_count=3),
    )
    cycle.activate_review_controller(
        host, unit, read_approval=lambda: activation, start=lambda: None, active=lambda: True, clock=lambda: current
    )
    packet = req['base_packet']
    signed = stock.qualify_selection(req['selection'], scope=req['scope'], now=now)
    basis = stock.derive_offer_basis(req, signed, custody, dns_metadata=pin)
    old_wire = offer.build_input_offer_from_base_packet(
        basis=basis, packet=packet, issued_at=now, expires_at=old_expiry, now=now
    )
    old = offer.parse_input_offer(old_wire, now=now)
    visible = None
    decision = None
    calls = []

    def result(raw):
        return dict(
            state='dns_policy_review_required',
            offer_wire=raw.hex(),
            offer_fingerprint=sha256(raw).hexdigest(),
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )

    class Workspace:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read_dns_base_context(self):
            return packet

        def read_dns_offer_for_registration(self, fp):
            return None

        def read_dns_input_offer(self, fp):
            return visible if visible and sha256(visible).hexdigest() == fp else None

        def read_dns_approved_context(self, fp):
            return None

        def read_dns_refresh_request(self, fp, *, prior):
            return decision

    monkeypatch.setattr(host_review, 'ManagedNativeOwnerWorkspaceRead', Workspace)

    def prepare(*a, **kw):
        nonlocal visible
        calls.append(kw.get('refresh'))
        if kw.get('refresh') is None:
            visible = old_wire
        else:
            assert kw['prior'] == old_wire.hex() and kw['refresh'] == decision
            visible = offer.build_input_offer_from_base_packet(
                basis=basis, packet=packet, issued_at=current, expires_at=current + timedelta(seconds=20), now=current
            )
        return result(visible)

    monkeypatch.setattr(stock, 'prepare_registered_dns_policy_input_review', prepare)
    assert cycle.run_review_cycle(host, unit, clock=lambda: current) == 'dns_policy_review_required'
    prefix = cycle._prefix(selected)
    before = cycle._records(host, prefix)
    current = old_expiry + timedelta(seconds=1)
    assert cycle.run_review_cycle(host, unit, clock=lambda: current) == 'dns_review_expired'
    assert calls == [None]
    decision = dict(
        schema=refresh_contract.SCHEMA,
        scope=old['scope'],
        prior_offer_fingerprint=sha256(old_wire).hexdigest(),
        registration_fingerprint=old['registration_fingerprint'],
        catalog_fingerprint=old['catalog_fingerprint'],
        deployment_ref=old['deployment_ref'],
        deployment_evidence_ref=old['deployment_evidence_ref'],
        source_owner_id=old['source_owner_id'],
        checker_id=old['checker_id'],
        actor_access=[5, 'database', False],
        base_context_fingerprint=packet['fingerprint'],
        requested_at=current.isoformat(),
        expires_at=(current + timedelta(minutes=1)).isoformat(),
        public_review_preparation_authorized=True,
        request_fingerprint='f' * 64,
        **{flag: False for flag in offer.FLAGS},
    )
    assert cycle.run_review_cycle(host, unit, clock=lambda: current) == 'fresh_review_requested'
    assert cycle.run_review_cycle(host, unit, clock=lambda: current) == 'dns_policy_review_required'
    assert calls == [None, decision] and cycle._records(host, prefix) == before
    assert cycle._resolve_attempt(host, selected)[0] == prefix + '-refresh-' + 'f' * 64
    assert cycle.run_review_cycle(host, unit, clock=lambda: current) == 'dns_policy_review_required'
    assert calls == [None, decision]
