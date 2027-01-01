"""Append-only exact DNS policy adoption after original native registration."""

from dataclasses import asdict, replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_installation_package_4800 import register
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_native_preinstall_dns_policy_signer_4800 import sign_args, transport_fixture
from test_remote_combined_dns_policy_review_4800 import ports as policy_ports
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW

from app.infrastructure_automation import remote_combined_dns_policy as policy
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_source_host_signer as catalog
from scripts.devcontainer import managed_native_dns_policy_adoption as adoption
from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer import native_preinstall_dns_policy_signer as signer
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical


@pytest.fixture
def prepared_adoption(package_fixture, tmp_path, monkeypatch):
    f = package_fixture
    scope = asdict(f['scope'])
    owner = f['deployment']
    pin = owner.public_key().public_bytes_raw()
    identity = scope['project'].removeprefix('kaori-dev-fresh-vscode-') + '0' * 48
    parent = tmp_path / '.kaori-deployment-signers'
    parent.mkdir(mode=0o700)
    directory = parent / identity
    directory.mkdir(mode=0o700)
    (directory / 'root.key').write_bytes(owner.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    (directory / 'root.pub').write_text(pin.hex(), encoding='ascii')
    for name in ('root.key', 'root.pub'):
        (directory / name).chmod(0o600)
    monkeypatch.setattr(catalog, '_home', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_portable_identity', lambda: (identity, scope['source']))
    register(f, 'dns_resolution')
    dns = f['provider_sources']['dns_resolution']
    dns_pin = replace(dns.pin, authority_ref=registration.provider_reference(scope, 'dns_resolution'))
    dns = replace(dns, pin=dns_pin)
    f['provider_sources']['dns_resolution'] = dns
    f['native']['provider:dns_resolution'] = dns_pin
    rows = {purpose: {'state': 'unavailable'} for purpose in registration.PURPOSES}
    rows['dns_resolution'] = dict(
        state='registered',
        public_key=dns_pin.public_key.hex(),
        authority_ref=dns_pin.authority_ref,
        source_fingerprint=dns.source_fingerprint,
    )
    catalog_ports = dict(
        read_scope=lambda: scope,
        read_owner_key=lambda: pin,
        read_sources=lambda: rows,
        read_active_fingerprint=lambda: None,
        clock=f['ports']['clock'],
        issued_at=_NOW,
        expires_at=_END,
    )
    cat_review = catalog.prepare_initial_source_catalog_review(**catalog_ports)
    wire = catalog.issue_initial_source_catalog(
        cat_review, **catalog_ports, read_approval=lambda: cat_review.fingerprint
    )
    service = SimpleNamespace(
        directory=directory,
        pin=pin,
        runtime=lambda: None,
        permit=SimpleNamespace(
            project=scope['project'],
            source_sha=scope['source'],
            cluster_id=scope['cluster'],
            workspace_image=scope['image'],
            job_image=scope['image'],
            connection_id=scope['connection_id'],
            source_owner_id=17,
            checker_id=18,
            evidence_ref='a' * 64,
            deployment_ref='b' * 64,
            expires_at=_END,
        ),
    )
    payload = dict(
        schema=registration.SCHEMA,
        scope=scope,
        permit_evidence_ref=service.permit.evidence_ref,
        catalog_fingerprint=sha256(wire).hexdigest(),
        predecessor_fingerprint=None,
        issued_at=_NOW.isoformat(),
        expires_at=_END.isoformat(),
        readers={
            purpose: (
                {'state': 'registered', 'workload_public_sha256': 'e' * 64}
                if purpose == 'dns_resolution'
                else {'state': 'unavailable'}
            )
            for purpose in rows
        },
        policy_generation=None,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    selected = registration.install_native_owner_registration(
        service,
        payload,
        read_approval=lambda: sha256(canonical(payload)).hexdigest(),
        clock=f['ports']['clock'],
    )
    requirements = policy_ports(clock=f['ports']['clock'])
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
        read_source_catalog_fingerprint=lambda: selected.request['catalog_fingerprint'],
        clock=f['ports']['clock'],
    )
    intent = signer.prepare_native_preinstall_dns_policy_intent(scope=f['scope'], review=review, **read)
    claim = signer.NativeDnsPolicySigningClaim(directory, intent)
    calls = []
    transport_fixture(monkeypatch, f, intent, calls=calls)
    sign = sign_args(intent, read, claim)
    result = signer.sign_preinstall_dns_policy(**sign)
    record_args = {k: v for k, v in sign.items() if k not in ('intent', 'claim_once', 'read_claim')}
    claim.record_signed(result, **record_args)
    inputs = dict(
        read_current_intent=lambda: signer.prepare_native_preinstall_dns_policy_intent(
            scope=intent.scope, review=review, **read
        ),
        read_signed=lambda: claim.read_signed(**record_args),
        read_published_policy=lambda: result.policy,
        read_context=read['read_context'],
        clock=read['clock'],
    )
    return f, service, selected, intent, result, inputs


def test_exact_adoption_commits_without_rewriting_original_registration(prepared_adoption, monkeypatch):
    _, host, selected, intent, result, inputs = prepared_adoption
    before = (host.directory / registration.ACTIVE).read_bytes()
    assert (
        adoption.read_registered_dns_policy_generation(host, selected, read_approval=None, clock=inputs['clock'])
        is None
    )
    review = adoption.prepare_dns_policy_adoption(host, selected, intent, **inputs)
    assert review.fingerprint == sha256(review.statement).hexdigest()
    signatures = []
    original = adoption.issuer.sign_with_existing_host_key

    def sign(*args):
        signatures.append(True)
        return original(*args)

    monkeypatch.setattr(adoption.issuer, 'sign_with_existing_host_key', sign)
    with pytest.raises(AutomationPilotDenied):
        adoption.install_dns_policy_adoption(host, selected, intent, review, read_approval=lambda: None, **inputs)
    assert not signatures

    def approve():
        return review.fingerprint

    adopted = adoption.install_dns_policy_adoption(host, selected, intent, review, read_approval=approve, **inputs)
    assert adopted == result.generation
    assert (
        adoption.read_registered_dns_policy_generation(
            host, selected, read_approval=lambda fingerprint: fingerprint, clock=inputs['clock']
        )
        == result.generation
    )
    assert (
        adoption.install_dns_policy_adoption(host, selected, intent, review, read_approval=approve, **inputs)
        == result.generation
    )
    assert len(signatures) == 1
    assert (host.directory / registration.ACTIVE).read_bytes() == before and selected.payload[
        'policy_generation'
    ] is None
    with pytest.raises(AutomationPilotDenied):
        adoption.read_registered_dns_policy_generation(
            host, selected, read_approval=lambda _: None, clock=inputs['clock']
        )


@pytest.mark.parametrize(
    'change', ('publication', 'generation', 'intent', 'catalog', 'registration', 'owner', 'expired')
)
def test_adoption_refuses_unqualified_source_or_publication(prepared_adoption, change):
    f, host, selected, intent, result, inputs = prepared_adoption
    changed = dict(inputs)
    if change == 'publication':
        changed['read_published_policy'] = lambda: None
    elif change == 'generation':
        changed['read_signed'] = lambda: replace(result, generation='0' * 64)
    elif change == 'intent':
        changed['read_current_intent'] = lambda: None
    elif change == 'catalog':
        intent = replace(intent, catalog_fingerprint='0' * 64)
    elif change == 'registration':
        selected = replace(selected, wire=b'foreign')
    elif change == 'owner':
        host.pin = b'x' * 32
    else:
        f['now'] = _END
    with pytest.raises(AutomationPilotDenied):
        adoption.prepare_dns_policy_adoption(host, selected, intent, **changed)
    assert not list(host.directory.glob('native-dns-policy-adoption-*'))


def test_uncertain_adoption_claim_cannot_retry_or_become_current(prepared_adoption, monkeypatch):
    _, host, selected, intent, _, inputs = prepared_adoption
    review = adoption.prepare_dns_policy_adoption(host, selected, intent, **inputs)
    calls = []

    def fail(*args):
        calls.append(True)
        raise ValueError('uncertain signature')

    monkeypatch.setattr(adoption.issuer, 'sign_with_existing_host_key', fail)
    for _ in range(2):
        with pytest.raises(AutomationPilotDenied):
            adoption.install_dns_policy_adoption(
                host, selected, intent, review, read_approval=lambda: review.fingerprint, **inputs
            )
    assert len(calls) == 1
    with pytest.raises(AutomationPilotDenied):
        adoption.read_registered_dns_policy_generation(
            host, selected, read_approval=lambda fp: fp, clock=inputs['clock']
        )


def test_adoption_late_approval_invalidation_refuses_before_owner_signature(prepared_adoption, monkeypatch):
    _, host, selected, intent, result, inputs = prepared_adoption
    published = [result.policy]
    current = {**inputs, 'read_published_policy': lambda: published[0]}
    review = adoption.prepare_dns_policy_adoption(host, selected, intent, **current)
    signatures = []
    original = adoption.issuer.sign_with_existing_host_key

    def sign(*args):
        signatures.append(True)
        return original(*args)

    def approval():
        if list(host.directory.glob('native-dns-policy-adoption-*.pending')):
            published[0] = None
        return review.fingerprint

    monkeypatch.setattr(adoption.issuer, 'sign_with_existing_host_key', sign)
    with pytest.raises(AutomationPilotDenied):
        adoption.install_dns_policy_adoption(host, selected, intent, review, read_approval=approval, **current)
    assert not signatures
    assert len(list(host.directory.glob('native-dns-policy-adoption-*.pending'))) == 1
