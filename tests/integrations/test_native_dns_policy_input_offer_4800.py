"""Exact public DNS input offer and explicit provider-owner declaration."""

import json
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS

from scripts.devcontainer import native_dns_policy_input_offer as offer


def basis():
    return dict(
        scope=dict(
            project='kaori-dev-fresh-vscode-' + 'a' * 16,
            cluster='00000000-0000-4000-8000-000000000099',
            source='a' * 40,
            image='sha256:' + 'b' * 64,
            connection_id=2,
            source_review_fingerprint='c' * 64,
            ee_digest='sha256:' + 'd' * 64,
        ),
        registration_fingerprint='1' * 64,
        catalog_fingerprint='2' * 64,
        owner_public_key='3' * 64,
        source_public_key='4' * 64,
        source_authority_ref='5' * 64,
        source_fingerprint='6' * 64,
        custody_fingerprint='7' * 64,
        prior_custody_fingerprint='8' * 64,
        dns_policy_root='9' * 64,
    )


def offer_packet():
    b = basis()
    now = _NOW + timedelta(seconds=1)
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=17,
        checker_id=18,
        cluster_id=b['scope']['cluster'],
        expires_at=_END.isoformat(),
    )
    raw = offer.build_input_offer(
        basis=b,
        deployment=deployment,
        base_context=_context(),
        targets=_TARGETS,
        scope_expires_at=_END,
        issued_at=_NOW,
        expires_at=_END,
        now=now,
    )
    return raw, now


def rows():
    return [dict(asset_id=t.asset_id, name='policy.example.invalid', expected_ipv4='192.0.2.30') for t in _TARGETS]


def test_exact_owner_declaration_is_not_approval_or_observation():
    raw, now = offer_packet()
    parsed = offer.parse_input_offer(raw, now=now)
    declaration = offer.prepare_declaration(
        raw,
        provider_policy_reference='development DNS policy rev 5',
        rows=rows(),
        base_context=_context(),
        targets=_TARGETS,
        scope_expires_at=_END,
        now=now,
    )
    assert declaration.offer_fingerprint == sha256(raw).hexdigest()
    assert declaration.review.fingerprint == sha256(declaration.review.statement).hexdigest()
    payload = json.loads(declaration.review.statement)
    assert payload['provider_policy_ref'] == declaration.provider_policy_ref
    assert parsed['source_owner_id'] == 17 and parsed['checker_id'] == 18
    assert payload['requirements'] == sorted(rows(), key=lambda row: (row['asset_id'], row['name']))
    assert payload['execution_authorized'] is payload['mutation_authorized'] is False
    assert declaration == offer.prepare_declaration(
        raw,
        provider_policy_reference='development DNS policy rev 5',
        rows=list(reversed(rows())),
        base_context=_context(),
        targets=_TARGETS,
        scope_expires_at=_END,
        now=now,
    )


@pytest.mark.parametrize(
    'fault', ('missing', 'foreign', 'loopback', 'default', 'changed-context', 'expired', 'reference')
)
def test_invalid_dns_declaration_never_becomes_review(fault):
    raw, now = offer_packet()
    r = rows()
    ctx = _context()
    ref = 'actual policy reference'
    if fault == 'missing':
        r.pop()
    elif fault == 'foreign':
        r[0]['asset_id'] = 'foreign'
    elif fault == 'loopback':
        r[0]['expected_ipv4'] = '127.0.0.1'
    elif fault == 'default':
        r = []
    elif fault == 'changed-context':
        ctx = replace(ctx, host_access_fingerprint='e' * 64)
    elif fault == 'expired':
        now = _END
    else:
        ref = ''
    with pytest.raises(ValueError):
        offer.prepare_declaration(
            raw,
            provider_policy_reference=ref,
            rows=r,
            base_context=ctx,
            targets=_TARGETS,
            scope_expires_at=_END,
            now=now,
        )


def test_offer_requires_exact_scope_and_false_execution_authority():
    raw, now = offer_packet()
    for change in (
        dict(execution_authorized=True),
        dict(checker_id=17),
        dict(registration_fingerprint='bad'),
        dict(targets=[]),
        dict(intent_fingerprint='b' * 64),
    ):
        body = {**json.loads(raw), **change}
        with pytest.raises(ValueError):
            offer.parse_input_offer(offer.canonical(body), now=now)


@pytest.mark.parametrize('fault', [None, 'late-context', 'late-write', 'identity'])
def test_dns_public_mailbox_stages_before_exact_commit(monkeypatch, tmp_path, fault):
    from scripts.devcontainer import combined_native_review_mailbox as mailbox

    raw, now = offer_packet()
    directory = tmp_path / mailbox.offer.RELATIVE
    directory.mkdir(parents=True)
    writes = []
    reads = []
    monkeypatch.setattr(mailbox.host, '_require_host_context', lambda *args: tmp_path)
    monkeypatch.setattr(mailbox.host, '_locks', lambda *args: None)

    def identity(path, **kw):
        return (1, 2) if fault != 'identity' or not writes else (1, 3)

    monkeypatch.setattr(mailbox, '_identity', identity)

    def current():
        reads.append('current')
        return b'changed' if fault == 'late-context' and writes else raw

    def write(directory, scope, raw, name):
        writes.append(name)
        (directory / name).write_bytes(raw if fault != 'late-write' else b'changed')
        return sha256(raw).hexdigest()

    monkeypatch.setattr(mailbox, '_write_public', write)
    monkeypatch.setattr(mailbox, '_read', lambda directory, name: (directory / name).read_bytes())
    kwargs = dict(checkout=tmp_path, read_current_offer=current, clock=lambda: now)
    if fault:
        with pytest.raises(ValueError):
            mailbox.publish_dns_policy_input_offer(raw, **kwargs)
        assert writes == ['dns-policy-input-staged.json']
    else:
        assert mailbox.publish_dns_policy_input_offer(raw, **kwargs) == sha256(raw).hexdigest()
        assert writes == ['dns-policy-input-staged.json', offer.FILE]
        assert len(reads) >= 3
