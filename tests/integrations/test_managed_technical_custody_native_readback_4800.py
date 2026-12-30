"""Synthetic native custody package + protected one-time filesystem reservation."""

from dataclasses import replace
from datetime import timedelta

import pytest
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _NOW

from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import managed_technical_custody_once as managed
from scripts.devcontainer.portable_technical_witness_install import TechnicalCustodyPreflight


@pytest.fixture
def owner(package_fixture, tmp_path, monkeypatch):
    f = package_fixture
    scope = f['scope']
    complete = f['ports']['read_custody']()
    state = tmp_path / scope.project
    state.mkdir(mode=0o700)
    current = {'result': TechnicalCustodyPreflight('custody_required', complete.prior, None)}
    monkeypatch.setattr(managed, 'PARENT', tmp_path)
    monkeypatch.setattr(managed, '_require_lifecycle_locks', lambda path: None, raising=False)
    monkeypatch.setattr(managed, 'read_technical_custody_preflight', lambda *args: current['result'])
    ports = managed.ManagedCustodyReadPorts(
        f['ports']['read_scope'], lambda: '/home/fixture/KAORI', f['ports']['clock']
    )
    intent = managed.prepare_managed_custody(
        scope=scope, issued_at=_NOW, expires_at=_NOW + timedelta(minutes=15), ports=ports
    )
    approved = {'fingerprint': intent.fingerprint}
    calls = []
    return f, complete, state, current, ports, intent, approved, calls


@pytest.mark.parametrize('fault', [None, 'uncertain', 'partial', 'changed-origin', 'wrong-prior', 'scope-changed'])
def test_one_time_native_port_requires_independent_six_role_readback(owner, fault):
    f, complete, state, current, ports, intent, approved, calls = owner

    def native_provision(exact_intent):
        assert exact_intent == intent
        assert (state / managed.CLAIM).is_file()
        calls.append(exact_intent.fingerprint)
        if fault == 'uncertain':
            raise RuntimeError('synthetic uncertain native response')
        if fault == 'partial':
            return
        if fault == 'changed-origin':
            snapshot = replace(complete, origin=('b' if complete.origin[0] != 'b' else 'c') * 40)
        elif fault == 'wrong-prior':
            snapshot = replace(complete, prior=replace(complete.prior, roots=complete.prior.roots[:3] + ('e' * 64,)))
        else:
            snapshot = complete
        current['result'] = TechnicalCustodyPreflight('qualified', snapshot.prior, snapshot)
        if fault == 'scope-changed':
            f['current_scope'] = replace(f['scope'], connection_id=999)

    args = dict(
        ports=ports,
        read_approval=lambda: approved['fingerprint'],
        provision_exact=native_provision,
        qualify_origin=f['ports']['qualify_custody_origin'],
    )
    if fault:
        with pytest.raises(AutomationPilotDenied):
            managed.run_approved_custody_once(intent, **args)
    else:
        result = managed.run_approved_custody_once(intent, **args)
        assert result['state'] == 'qualified' and result['qualified_count'] == 6
        assert result['execution_authorized'] is result['provider_registration_authorized'] is False
        assert 'fingerprint' not in str(result) and 'public_key' not in str(result)
    assert len(calls) == 1
    before = (state / managed.CLAIM).read_bytes()
    with pytest.raises(AutomationPilotDenied):
        managed.run_approved_custody_once(intent, **args)
    assert (state / managed.CLAIM).read_bytes() == before
    assert len(calls) == 1


@pytest.mark.parametrize('valid', [True, False])
def test_protected_owner_signed_approval_is_consumed_by_managed_installer(owner, monkeypatch, tmp_path, valid):
    from dataclasses import asdict

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import managed_technical_custody_approval as approval

    f, complete, state, current, ports, intent, _, calls = owner
    directory = tmp_path / 'public-approval'
    directory.mkdir()
    monkeypatch.setattr(approval, '_require_mount', lambda actual: directory)
    monkeypatch.setattr(approval, 'read_authority_file', lambda folder, name, **kw: (folder / name).read_bytes())
    key = f['deployment'] if valid else Ed25519PrivateKey.generate()
    payload = {
        'schema': approval.SCHEMA,
        'scope': asdict(intent.scope),
        'intent_fingerprint': intent.fingerprint,
        'prior_fingerprint': intent.prior_fingerprint,
        'purposes': list(intent.purposes),
        'operation': 'prepare_technical_custody',
        'decision': 'approve',
        'issued_at': intent.issued_at.isoformat(),
        'expires_at': intent.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
        'provider_registration_authorized': False,
    }
    (directory / approval.FILE).write_bytes(
        canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})
    )

    def native_provision(exact_intent):
        calls.append(exact_intent.fingerprint)
        current['result'] = TechnicalCustodyPreflight('qualified', complete.prior, complete)

    args = dict(
        ports=ports,
        read_owner_key=lambda: f['deployment'].public_key().public_bytes_raw(),
        provision_exact=native_provision,
        qualify_origin=f['ports']['qualify_custody_origin'],
    )
    if not valid:
        with pytest.raises(AutomationPilotDenied):
            approval.run_protected_managed_custody(intent, **args)
        assert not calls and not (state / managed.CLAIM).exists()
    else:
        assert approval.run_protected_managed_custody(intent, **args)['qualified_count'] == 6
        assert calls == [intent.fingerprint] and (state / managed.CLAIM).is_file()
