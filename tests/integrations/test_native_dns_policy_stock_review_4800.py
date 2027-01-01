"""Stock public DNS offer under native readback lease, no signer/execution."""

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


def test_stock_offer_binds_exact_registration_custody_native_pin_and_base_context(prepared_adoption, monkeypatch):
    f, host, selected, intent, result, inputs = prepared_adoption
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
    assert stock.qualify_request(req, now=now) == req
    signed = stock.qualify_selection(req['selection'], scope=scope, now=now)
    custody = f['ports']['read_custody']()
    source = selected.catalog['sources']['dns_resolution']
    actual_pin = {k: source[k] for k in ('public_key', 'authority_ref')}
    basis = stock.derive_offer_basis(req, signed, custody, dns_metadata=actual_pin)
    assert basis['registration_fingerprint'] == sha256(selected.wire).hexdigest()
    assert basis['dns_policy_root'] == intent.pin.public_key.hex()
    assert basis['custody_fingerprint'] == intent.custody_fingerprint
    assert basis['source_fingerprint'] == intent.source_fingerprint
    raw = offer.build_input_offer_from_base_packet(basis=basis, packet=packet, issued_at=now, expires_at=_END, now=now)
    assert offer.parse_input_offer(raw, now=now)['catalog_fingerprint'] == selected.request['catalog_fingerprint']
    for defect in ('wire', 'scope', 'source', 'pin'):
        changed = deepcopy(req)
        if defect == 'wire':
            changed['selection']['registration_wire'] = '00'
        elif defect == 'scope':
            changed['scope']['connection_id'] += 1
        elif defect == 'source':
            changed['selection']['native_request']['catalog_wire'] = '00'
        else:
            changed['selection']['owner_public_key'] = 'f' * 64
        with pytest.raises(ValueError):
            stock.qualify_request(changed, now=now)
    with pytest.raises(ValueError):
        stock.derive_offer_basis(req, signed, custody, dns_metadata={**actual_pin, 'public_key': 'f' * 64})


def test_stock_offer_lease_rechecks_actual_sources_before_publication(prepared_adoption, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from scripts.devcontainer import combined_native_setup_operator as operator

    f, host, selected, intent, result, inputs = prepared_adoption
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
    custody = f['ports']['read_custody']()
    monkeypatch.setattr(stock.phase, '_require_host_context', lambda *args: tmp_path)
    monkeypatch.setattr(stock.phase, '_locks', lambda *args: None)
    closes = []
    monkeypatch.setattr(
        operator,
        'StockTechnicalMetadata',
        lambda *args: SimpleNamespace(current=lambda: custody, close=lambda: closes.append(True)),
    )
    calls = []
    fault = None

    def read(op, arg):
        if op == 'selection':
            return req['selection']
        if op == 'base':
            if fault == 'base' and calls:
                return {**packet, 'fingerprint': 'f' * 64}
            return packet
        if op == 'pin':
            row = selected.catalog['sources'][arg[9:]]
            return None if row['state'] == 'unavailable' else {k: row[k] for k in ('public_key', 'authority_ref')}
        raise AssertionError(op)

    def phase_read(request, *, checkout, ports):
        assert request['phase'] == 'read-enrollment'
        assert ports.read_scope() == scope
        calls.append('enrollment')
        return dict(
            state='enrollment_recorded',
            registered_count=0 if fault == 'receipt' else 1,
            unavailable_count=3,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )

    monkeypatch.setattr(stock.phase, 'launch_native_setup_phase', phase_read)
    writes = []

    def publish(raw, *, checkout, read_current_offer, clock):
        assert read_current_offer() == raw
        writes.append('staged')
        assert read_current_offer() == raw
        writes.append('canonical')
        assert read_current_offer() == raw
        return sha256(raw).hexdigest()

    monkeypatch.setattr(stock.mailbox, 'publish_dns_policy_input_offer', publish)
    output = stock.run_stock_offer(req, checkout='fixture', read_owner=read, clock=lambda: now)
    assert stock.qualify_result(req, output, now=now) == output
    assert calls == ['enrollment'] * 4 and writes == ['staged', 'canonical'] and closes == [True]
    for fault in ('base', 'receipt'):
        calls.clear()
        writes.clear()
        with pytest.raises(ValueError):
            stock.run_stock_offer(req, checkout='fixture', read_owner=read, clock=lambda: now)
        assert not writes
    assert len(closes) == 3
