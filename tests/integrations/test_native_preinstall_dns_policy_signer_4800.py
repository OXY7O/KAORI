"""Only independently approved DNS policy may reach existing native custody."""

import base64
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_installation_package_4800 import register
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_dns_policy_review_4800 import ports
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW

from app.infrastructure_automation import remote_combined_dns_policy as policy
from app.infrastructure_automation.source import AutomationPilotDenied
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    worker_custody_contract,
)
from scripts.devcontainer import native_preinstall_dns_policy_signer as signer


@pytest.fixture
def candidate(package_fixture, tmp_path):
    f = package_fixture
    register(f, 'dns_resolution')
    requirements = ports(clock=f['ports']['clock'])
    review = policy.prepare_combined_dns_policy_review(**requirements)
    read = {
        k: f['ports'][k]
        for k in (
            'read_scope',
            'read_custody',
            'qualify_custody_origin',
            'read_owner_authorities',
            'read_native_pin',
            'read_provider_source',
        )
    }
    read.update(
        read_context=requirements['read_context'],
        read_provider_policy=requirements['read_provider_policy'],
        read_source_catalog_fingerprint=lambda: '9' * 64,
        clock=f['ports']['clock'],
    )
    intent = signer.prepare_native_preinstall_dns_policy_intent(scope=f['scope'], review=review, **read)
    host = tmp_path / 'owner'
    host.mkdir(mode=0o700)
    claim = signer.NativeDnsPolicySigningClaim(host, intent)
    return f, intent, read, claim


def transport_fixture(monkeypatch, f, intent, *, calls, late=None, wrong_pin=False, wrong_signature=False):
    _, _, mount, key = worker_custody_contract(f['scope'].project, 'technical-dns-policy')

    class Transport:
        def _request(self, path, **kw):
            calls.append(path)
            if path.endswith('/keys/' + key):
                root = b'x' * 32 if wrong_pin else intent.pin.public_key
                return 200, {
                    'data': {
                        'name': key,
                        'type': 'ed25519',
                        'supports_signing': True,
                        'derived': False,
                        'exportable': False,
                        'allow_plaintext_backup': False,
                        'deletion_allowed': False,
                        'auto_rotate_period': 0,
                        'latest_version': 1,
                        'min_decryption_version': 1,
                        'min_encryption_version': 0,
                        'keys': {'1': {'public_key': base64.b64encode(root).decode()}},
                    }
                }
            assert path == f'/v1/{mount}/sign/{key}'
            assert base64.b64decode(kw['payload']['input']) == intent.review.statement
            assert kw['payload']['key_version'] == 1
            if late:
                late()
            sig = b'x' * 64 if wrong_signature else f['keys']['dns-policy'].sign(intent.review.statement)
            return 200, {'data': {'signature': 'vault:v1:' + base64.b64encode(sig).decode()}}

    def acquire(**kw):
        assert kw == dict(
            project=f['scope'].project,
            cluster_id=f['scope'].cluster,
            purpose='technical-dns-policy',
            expected_public_sha256=intent.workload_public_sha256,
        )
        calls.append('login')
        return Transport(), 'fixture-token'

    monkeypatch.setattr(signer, 'acquire_worker_custody_token', acquire)
    monkeypatch.setattr(signer, '_require_current_cluster', lambda *a, **kw: None)


def sign_args(intent, read, claim):
    return dict(
        intent=intent,
        read_policy_approval=lambda: intent.review.fingerprint,
        read_signing_approval=lambda: intent.fingerprint,
        claim_once=claim.claim_once,
        read_claim=claim.read_claim,
        **read,
    )


def test_existing_preinstall_dns_role_signs_exact_review_once(candidate, monkeypatch):
    f, intent, read, claim = candidate
    calls = []
    transport_fixture(monkeypatch, f, intent, calls=calls)
    result = signer.sign_preinstall_dns_policy(**sign_args(intent, read, claim))
    assert result.generation == sha256(result.wire).hexdigest()
    assert result.intent_fingerprint == intent.fingerprint
    assert result.policy.context.dns_policy_ref == result.generation
    assert len([p for p in calls if '/sign/' in p]) == 1
    assert claim.read_claim() == intent.fingerprint
    with pytest.raises(AutomationPilotDenied):
        signer.sign_preinstall_dns_policy(**sign_args(intent, read, claim))
    assert len([p for p in calls if '/sign/' in p]) == 1


@pytest.mark.parametrize(
    'change',
    ('policy-approval', 'signing-approval', 'scope', 'catalog', 'pin', 'source', 'expired', 'owner', 'custody'),
)
def test_stale_input_refused_before_claim_or_native_login(candidate, monkeypatch, change):
    f, intent, read, claim = candidate
    calls = []
    transport_fixture(monkeypatch, f, intent, calls=calls)
    args = sign_args(intent, read, claim)
    changes = {
        'policy-approval': dict(read_policy_approval=lambda: None),
        'signing-approval': dict(read_signing_approval=lambda: '0' * 64),
        'scope': dict(read_scope=lambda: replace(f['scope'], source='e' * 40)),
        'catalog': dict(read_source_catalog_fingerprint=lambda: '0' * 64),
        'pin': dict(read_native_pin=lambda _: None),
        'source': dict(read_provider_source=lambda _: None),
        'expired': dict(clock=lambda: _END),
        'owner': dict(read_owner_authorities=lambda: (b'x' * 32, ())),
        'custody': dict(read_custody=lambda: None),
    }
    with pytest.raises(AutomationPilotDenied):
        signer.sign_preinstall_dns_policy(**{**args, **changes[change]})
    assert calls == []
    assert claim.read_claim() is None


@pytest.mark.parametrize('change', ('withdrawal', 'expiry', 'wrong-pin', 'bad-signature'))
def test_after_claim_native_refusal_never_retries_or_returns_policy(candidate, monkeypatch, change):
    f, intent, read, claim = candidate
    calls = []
    approve = [intent.fingerprint]
    late = None
    if change == 'withdrawal':

        def late():
            approve[0] = None
    elif change == 'expiry':

        def late():
            f['now'] = _END + timedelta(seconds=1)

    transport_fixture(
        monkeypatch,
        f,
        intent,
        calls=calls,
        late=late,
        wrong_pin=change == 'wrong-pin',
        wrong_signature=change == 'bad-signature',
    )
    args = {**sign_args(intent, read, claim), 'read_signing_approval': lambda: approve[0]}
    with pytest.raises(AutomationPilotDenied):
        signer.sign_preinstall_dns_policy(**args)
    assert claim.read_claim() == intent.fingerprint
    assert len([p for p in calls if '/sign/' in p]) == (0 if change == 'wrong-pin' else 1)
    approve[0] = intent.fingerprint
    f['now'] = _NOW + timedelta(seconds=1)
    before = list(calls)
    with pytest.raises(AutomationPilotDenied):
        signer.sign_preinstall_dns_policy(**args)
    assert calls == before


def test_signed_generation_can_be_read_back_without_replaying_native_signature(candidate, monkeypatch):
    f, intent, read, claim = candidate
    calls = []
    transport_fixture(monkeypatch, f, intent, calls=calls)
    args = sign_args(intent, read, claim)
    result = signer.sign_preinstall_dns_policy(**args)
    # Persist by protected host after independent final requalification.
    record_args = {k: v for k, v in args.items() if k not in ('intent', 'claim_once', 'read_claim')}
    claim.record_signed(result, **record_args)
    assert claim.read_signed(**record_args) == result
    assert claim.read_signed(**record_args) == result
    assert len([p for p in calls if '/sign/' in p]) == 1
    with pytest.raises(AutomationPilotDenied):
        claim.record_signed(replace(result, generation='0' * 64), **record_args)
    with pytest.raises(AutomationPilotDenied):
        claim.read_signed(**{**record_args, 'read_signing_approval': lambda: None})


def test_pending_claim_has_no_recoverable_signed_generation(candidate):
    _, intent, _, claim = candidate
    claim.claim_once(intent.fingerprint)
    with pytest.raises(AutomationPilotDenied):
        claim.read_signed()


@pytest.fixture
def signed_candidate(candidate, monkeypatch, tmp_path):
    import os

    from scripts.devcontainer import combined_native_witness_installer as installer

    f, intent, read, claim = candidate
    calls = []
    transport_fixture(monkeypatch, f, intent, calls=calls)
    args = sign_args(intent, read, claim)
    result = signer.sign_preinstall_dns_policy(**args)
    record_args = {k: v for k, v in args.items() if k not in ('intent', 'claim_once', 'read_claim')}
    claim.record_signed(result, **record_args)
    directory = tmp_path / 'policy'
    directory.mkdir(mode=0o700)
    monkeypatch.setattr(
        installer,
        '_open_writer',
        lambda project, role, generation: (
            os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            if (project, role, generation) == (intent.scope.project, 'policy', result.generation)
            else (_ for _ in ()).throw(AutomationPilotDenied('Fixture mount mismatch'))
        ),
    )
    active = [None]
    writer = dict(
        intent=intent,
        expected_generation=result.generation,
        read_current_intent=lambda: signer.prepare_native_preinstall_dns_policy_intent(
            scope=intent.scope, review=intent.review, **read
        ),
        read_signed=lambda: claim.read_signed(**record_args),
        read_context=read['read_context'],
        read_active_generation=lambda: active[0],
        clock=read['clock'],
    )
    return installer, result, directory, active, writer, calls


def test_preinstall_policy_writer_publishes_exact_immutable_generation(signed_candidate):
    installer, result, directory, active, writer, calls = signed_candidate
    assert installer.publish_preinstall_native_dns_policy(**writer) == 'published'
    assert set(p.name for p in directory.iterdir()) == {
        'policy-root.pub',
        'connection-2-policy.json',
        'connection-2-pin',
    }
    assert (directory / 'connection-2-policy.json').read_bytes() == result.wire
    assert (directory / 'connection-2-pin').read_text() == result.generation
    assert (directory / 'policy-root.pub').read_bytes() == writer['intent'].pin.public_key
    active[0] = result.generation
    assert installer.publish_preinstall_native_dns_policy(**writer) == 'already-recorded'
    assert len([p for p in calls if '/sign/' in p]) == 1


@pytest.mark.parametrize('change', ('partial', 'active', 'foreign', 'wrong-generation', 'changed-intent', 'withdrawn'))
def test_preinstall_policy_writer_refuses_unqualified_or_partial_generation(signed_candidate, change):
    installer, result, directory, active, writer, _calls = signed_candidate
    if change == 'partial':
        (directory / 'policy-root.pub').write_bytes(writer['intent'].pin.public_key)
    if change == 'active':
        active[0] = result.generation
    if change == 'foreign':
        (directory / 'unrelated').write_bytes(b'preserve')
    if change == 'wrong-generation':
        writer['expected_generation'] = '0' * 64
    if change == 'changed-intent':
        writer['read_current_intent'] = lambda: None
    if change == 'withdrawn':
        writer['read_signed'] = lambda: None
    with pytest.raises(AutomationPilotDenied):
        installer.publish_preinstall_native_dns_policy(**writer)
    assert not (directory / 'connection-2-policy.json').exists()


def test_completion_readback_refuses_changed_journal_during_requalification(candidate, monkeypatch):
    f, intent, read, claim = candidate
    calls = []
    transport_fixture(monkeypatch, f, intent, calls=calls)
    args = sign_args(intent, read, claim)
    result = signer.sign_preinstall_dns_policy(**args)
    record_args = {k: v for k, v in args.items() if k not in ('intent', 'claim_once', 'read_claim')}
    claim.record_signed(result, **record_args)
    completed = claim.custody / signer.journal.DIRECTORY / (claim.name.removesuffix('.pending') + '.completed')

    def changed():
        completed.write_bytes(b'changed after read')
        return intent.review.fingerprint

    with pytest.raises(AutomationPilotDenied):
        claim.read_signed(**{**record_args, 'read_policy_approval': changed})


def test_native_signed_policy_generation_binds_all_four_package(signed_candidate, candidate):
    from test_combined_native_installation_package_4800 import compose, draft

    from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
    from scripts.devcontainer import combined_native_installation_package as package

    installer, result, _directory, _active, writer, _calls = signed_candidate
    f, intent, _read, _claim = candidate
    assert installer.publish_preinstall_native_dns_policy(**writer) == 'published'
    for purpose in PURPOSES:
        register(f, purpose)
    f['dns'] = result.generation
    selected = draft(f)
    f['approved'] = selected.fingerprint
    composed = compose(f, selected)
    assert composed.intent.policy_generation == result.generation
    assert dict(composed.installation.pins)['dns-policy'] == intent.pin
    assert tuple(sorted(row.purpose for row in composed.registry.registrations)) == tuple(sorted(PURPOSES))
    assert result.generation in dict(composed.topology.roles)['policy-reader'][0]
    assert package.public_package_wire(composed)


def test_pre_sign_late_policy_read_invalidates_catalog_before_transit(candidate, monkeypatch):
    f, intent, read, claim = candidate
    calls = []
    current_catalog = ['9' * 64]
    transport_fixture(monkeypatch, f, intent, calls=calls)
    original_policy = read['read_provider_policy']

    pre_sign_policy_reads = []

    def late_policy():
        if any('/keys/' in path for path in calls) and not any('/sign/' in path for path in calls):
            pre_sign_policy_reads.append(True)
            if len(pre_sign_policy_reads) == 3:
                current_catalog[0] = '0' * 64
        return original_policy()

    args = sign_args(intent, read, claim)
    with pytest.raises(AutomationPilotDenied):
        signer.sign_preinstall_dns_policy(
            **{
                **args,
                'read_provider_policy': late_policy,
                'read_source_catalog_fingerprint': lambda: current_catalog[0],
            }
        )
    assert claim.read_claim() == intent.fingerprint
    assert not any('/sign/' in path for path in calls)


def test_lost_final_completion_authority_never_exposes_unverified_record(candidate, monkeypatch):
    f, intent, read, claim = candidate
    calls = []
    transport_fixture(monkeypatch, f, intent, calls=calls)
    args = sign_args(intent, read, claim)
    result = signer.sign_preinstall_dns_policy(**args)
    record_args = {k: v for k, v in args.items() if k not in ('intent', 'claim_once', 'read_claim')}
    completed = claim.custody / signer.journal.DIRECTORY / (claim.name.removesuffix('.pending') + '.completed')

    def lost_after_create():
        return None if completed.exists() else intent.fingerprint

    with pytest.raises(AutomationPilotDenied):
        claim.record_signed(result, **{**record_args, 'read_signing_approval': lost_after_create})
    assert completed.exists()
    with pytest.raises(AutomationPilotDenied):
        claim.read_signed(**record_args)
    with pytest.raises(AutomationPilotDenied):
        claim.record_signed(result, **record_args)
    assert len([p for p in calls if '/sign/' in p]) == 1
