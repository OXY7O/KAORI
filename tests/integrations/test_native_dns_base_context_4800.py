"""Fixed public base context: exact source/deployment, no observed DNS or material."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest
from test_native_dns_policy_input_offer_4800 import basis, offer_packet
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _END, _TARGETS

from scripts.devcontainer import native_dns_base_context as base
from scripts.devcontainer import native_dns_policy_input_offer as offer


def packet():
    raw, now = offer_packet()
    data = offer.parse_input_offer(raw, now=now)
    deployment = dict(
        deployment_ref=data['deployment_ref'],
        deployment_evidence_ref=data['deployment_evidence_ref'],
        source_owner_id=data['source_owner_id'],
        checker_id=data['checker_id'],
        cluster_id=data['scope']['cluster'],
        expires_at=_END.isoformat(),
    )
    value = base.build_base_context(
        scope=data['scope'], deployment=deployment, context=_context(), targets=_TARGETS, expires_at=_END, now=now
    )
    return value, deployment, now


def test_exact_base_context_public_packet_and_stable_offer_window():
    value, deployment, now = packet()
    parsed = base.qualify_base_context(value, scope=basis()['scope'], deployment=deployment, now=now)
    assert base.typed_base_context(parsed) == (_context(), _TARGETS, _END)
    assert base.freeze_base_context(parsed, until=_END, now=now) == parsed
    newer = deepcopy(parsed)
    newer['expires_at'] = (_END + timedelta(seconds=1)).isoformat()
    assert base.freeze_base_context(newer, until=_END, now=now) == parsed
    raw = offer.build_input_offer_from_base_packet(
        basis=basis(), packet=parsed, issued_at=now, expires_at=_END, now=now
    )
    data = offer.parse_input_offer(raw, now=now)
    assert data['base_context_fingerprint'] == _context().fingerprint(_TARGETS)
    assert all(data[k] is False for k in offer.FLAGS)


@pytest.mark.parametrize(
    'fault', ['actor', 'scope', 'endpoint', 'private', 'dns', 'target', 'fingerprint', 'expiry', 'address', 'extra']
)
def test_invalid_base_input_never_reaches_policy_review(fault):
    value, deployment, now = packet()
    if fault == 'actor':
        value['deployment']['checker_id'] = value['deployment']['source_owner_id']
    elif fault == 'scope':
        value['scope']['source'] = 'f' * 40
    elif fault == 'endpoint':
        value['context']['connection_id'] += 1
    elif fault == 'private':
        value['context']['credential'] = 'fixture'
    elif fault == 'dns':
        value['context']['dns_policy_ref'] = 'a' * 64
    elif fault == 'target':
        value['targets'][0]['asset_id'] = value['targets'][1]['asset_id']
    elif fault == 'fingerprint':
        value['fingerprint'] = 'a' * 64
    elif fault == 'expiry':
        value['expires_at'] = now.isoformat()
    elif fault == 'address':
        value['context']['members'][0]['address'] = 'not-ip'
    else:
        value['execution_authorized'] = True
    with pytest.raises(ValueError):
        checked = base.qualify_base_context(value, scope=basis()['scope'], deployment=deployment, now=now)
        base.typed_base_context(checked)


def test_context_drift_refuses_fixed_window():
    value, deployment, now = packet()
    frozen = base.freeze_base_context(value, until=_END, now=now)
    drift = base.build_base_context(
        scope=basis()['scope'],
        deployment=deployment,
        context=replace(_context(), host_access_fingerprint='f' * 64),
        targets=_TARGETS,
        expires_at=_END,
        now=now,
    )
    assert base.freeze_base_context(drift, until=_END, now=now) != frozen
    with pytest.raises(ValueError):
        base.freeze_base_context(value, until=_END + timedelta(seconds=1), now=now)


@pytest.mark.parametrize('fault', [None, 'changed-source', 'changed-context', 'late-expiry', 'shrunk-window'])
def test_app_protected_base_reader_requalifies_source_and_window(monkeypatch, fault):
    from types import SimpleNamespace

    from app.infrastructure_automation import managed_native_dns_policy_review as review
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui

    value, deployment, now = packet()
    reads = []
    source = object()
    monkeypatch.setattr(review, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(review, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: None)))
    monkeypatch.setattr(
        ui, 'read_combined_review_source', lambda: object() if fault == 'changed-source' and reads else source
    )

    def read_context(*args):
        reads.append(1)
        result = deepcopy(value)
        if len(reads) > 1:
            if fault == 'changed-context':
                result['context']['host_access_fingerprint'] = 'f' * 64
            if fault == 'shrunk-window':
                result['expires_at'] = (_END - timedelta(seconds=1)).isoformat()
        return result, {}

    monkeypatch.setattr(review, '_base_context', read_context, raising=False)
    clock_reads = []

    def clock():
        clock_reads.append(1)
        return _END if fault == 'late-expiry' and len(clock_reads) >= 3 else now

    actual = review.read_dns_base_context(scope=value['scope'], now=now, clock=clock)
    assert actual == (value if fault is None else None)
