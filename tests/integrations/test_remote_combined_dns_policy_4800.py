"""Independently approved provider DNS policy, synthetic signatures only."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS, _envelope

from app.infrastructure_automation import remote_combined_dns_policy as service
from app.infrastructure_automation.source import AutomationPilotDenied


def fixture_policy(context, targets, *, issued, expires, change=None):
    root = Ed25519PrivateKey.generate()
    payload = {
        'schema': service._SCHEMA,
        'purpose': 'independently_reviewed_provider_dns_policy',
        'connection_id': context.connection_id,
        'base_context_fingerprint': context.fingerprint(targets),
        'provider_policy_ref': 'b' * 64,
        'requirements': [
            {'asset_id': t.asset_id, 'name': 'fixture.example.invalid', 'expected_ipv4': '192.0.2.10'}
            for t in sorted(targets, key=lambda t: t.asset_id)
        ],
        'issued_at': issued.isoformat(),
        'expires_at': expires.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    if change:
        change(payload)
    wire = _envelope(payload, root)
    return wire, root.public_key().public_bytes_raw(), sha256(wire).hexdigest()


def qualify(context, targets, *, issued, expires, now, change=None):
    wire, root, pin = fixture_policy(context, targets, issued=issued, expires=expires, change=change)
    return service.qualify_combined_dns_policy(
        wire,
        root_public_key=root,
        expected_fingerprint=pin,
        base_context=context,
        targets=targets,
        scope_expires_at=expires,
        now=now,
    )


def test_native_dns_policy_binds_exact_context_and_correlation():
    context = _context()
    result = qualify(context, _TARGETS, issued=_NOW, expires=_END, now=_NOW + timedelta(seconds=1))
    assert result.context.dns_policy_ref == result.policy_fingerprint
    assert result.context.fingerprint(_TARGETS) != context.fingerprint(_TARGETS)
    assert len(result.context.dns_requirements) == 3
    wire = service.encode_combined_dns_correlation(
        result.context.dns_policy_ref, result.context.dns_requirements, _TARGETS
    )
    assert service.decode_combined_dns_correlation(wire, _TARGETS) == (
        result.context.dns_policy_ref,
        result.context.dns_requirements,
    )
    for malformed in (
        {'dns_policy_ref': 'a' * 64},
        {**wire, 'dns_requirements': []},
        {**wire, 'dns_requirements': list(reversed(wire['dns_requirements']))},
    ):
        with pytest.raises(AutomationPilotDenied):
            service.decode_combined_dns_correlation(malformed, _TARGETS)


@pytest.mark.parametrize(
    'change',
    [
        lambda p: p.update(connection_id=99),
        lambda p: p.update(base_context_fingerprint='0' * 64),
        lambda p: p.update(provider_policy_ref='unqualified'),
        lambda p: p.update(purpose='dns_observed'),
        lambda p: p.update(execution_authorized=True),
        lambda p: p.update(mutation_authorized=True),
        lambda p: p['requirements'].pop(),
        lambda p: p['requirements'].append(p['requirements'][0]),
        lambda p: p['requirements'][0].update(asset_id='foreign'),
        lambda p: p['requirements'][0].update(name='invalid'),
        lambda p: p['requirements'][0].update(expected_ipv4='127.0.0.1'),
        lambda p: p['requirements'][0].update(expected_ipv4='0.0.0.0'),
        lambda p: p['requirements'][0].update(expected_ipv4='224.0.0.1'),
        lambda p: p['requirements'][0].update(native_evidence_ref='a' * 64),
        lambda p: p['requirements'].reverse(),
    ],
)
def test_signed_wrong_policy_or_incomplete_requirements_refused(change):
    with pytest.raises(AutomationPilotDenied):
        qualify(_context(), _TARGETS, issued=_NOW, expires=_END, now=_NOW + timedelta(seconds=1), change=change)


def test_policy_expiry_root_digest_and_scope_drift():
    context = _context()
    wire, root, pin = fixture_policy(context, _TARGETS, issued=_NOW, expires=_END)
    args = dict(
        root_public_key=root,
        expected_fingerprint=pin,
        base_context=context,
        targets=_TARGETS,
        scope_expires_at=_END,
        now=_NOW + timedelta(seconds=1),
    )
    for drift in (
        {'root_public_key': b'x' * 32},
        {'expected_fingerprint': '0' * 64},
        {'scope_expires_at': _END - timedelta(seconds=1)},
        {'now': _END},
        {'now': _NOW - timedelta(seconds=1)},
        {'base_context': replace(context, pod_cidr='10.0.0.0/16')},
    ):
        with pytest.raises(AutomationPilotDenied):
            service.qualify_combined_dns_policy(wire, **{**args, **drift})


@pytest.mark.parametrize('fault', [None, 'absent', 'incomplete', 'pin_mismatch', 'changed', 'foreign_policy'])
def test_protected_provider_readback_is_optional_only_when_absent(monkeypatch, fault):
    context = _context()
    prefix = f'connection-{context.connection_id}-'
    wire, root, pin = fixture_policy(context, _TARGETS, issued=_NOW, expires=_END)
    data = {'policy-root.pub': root, prefix + 'pin': pin.encode(), prefix + 'policy.json': wire}
    if fault == 'incomplete':
        data.pop(prefix + 'pin')
    elif fault == 'pin_mismatch':
        data[prefix + 'pin'] = b'0' * 64
    elif fault == 'foreign_policy':
        data[prefix + 'policy.json'] += b'x'
    monkeypatch.setattr(service, '_mount_present', lambda: fault != 'absent')
    monkeypatch.setattr(
        service,
        'list_authority_files',
        lambda path, name, max_matches: tuple(sorted(n for n in data if n.startswith(name))),
    )
    reads = []

    def read(path, name, max_bytes=16384):
        if name == prefix + 'pin':
            reads.append(name)
            if fault == 'changed' and len(reads) > 1:
                return b'0' * 64
        return data.get(name)

    monkeypatch.setattr(service, 'read_authority_file', read)
    args = dict(base_context=context, targets=_TARGETS, scope_expires_at=_END, now=_NOW + timedelta(seconds=1))
    if fault == 'absent':
        assert service.read_protected_combined_dns_policy(**args) is None
    elif fault is None:
        assert service.read_protected_combined_dns_policy(**args).policy_fingerprint == pin
    else:
        with pytest.raises(AutomationPilotDenied):
            service.read_protected_combined_dns_policy(**args)


def test_required_policy_readback_binds_installed_root_and_generation(monkeypatch):
    context = _context()
    prefix = f'connection-{context.connection_id}-'
    wire, root, pin = fixture_policy(context, _TARGETS, issued=_NOW, expires=_END)
    data = {'policy-root.pub': root, prefix + 'pin': pin.encode(), prefix + 'policy.json': wire}
    monkeypatch.setattr(service, '_mount_present', lambda: True)
    monkeypatch.setattr(
        service,
        'list_authority_files',
        lambda path, name, max_matches: tuple(sorted(n for n in data if n.startswith(name))),
    )
    monkeypatch.setattr(service, 'read_authority_file', lambda path, name, **kw: data.get(name))
    args = dict(
        base_context=context,
        targets=_TARGETS,
        scope_expires_at=_END,
        now=_NOW + timedelta(seconds=1),
        expected_root_public_key=root,
        expected_policy_fingerprint=pin,
    )
    assert service.read_protected_combined_dns_policy(**args).policy_fingerprint == pin
    for changed in (
        {'expected_root_public_key': b'x' * 32},
        {'expected_policy_fingerprint': '0' * 64},
        {'expected_root_public_key': None},
        {'expected_policy_fingerprint': None},
    ):
        with pytest.raises(AutomationPilotDenied):
            service.read_protected_combined_dns_policy(**{**args, **changed})
    monkeypatch.setattr(service, '_mount_present', lambda: False)
    with pytest.raises(AutomationPilotDenied):
        service.read_protected_combined_dns_policy(**args)
