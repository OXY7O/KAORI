"""Installed host signs only the exact approved native package, never generic statements."""

import json
from hashlib import sha256

import pytest
from test_combined_native_source_host_signer_4800 import host as host
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal

from scripts.devcontainer.managed_issuer_protocol import canonical_statement


@pytest.fixture
def package_host(host, renewal):
    signer, _, _, _, directory, _, _ = host
    cycle, ports, _, f, _, _, _, _ = renewal
    from scripts.devcontainer import combined_native_host_package_signer as host_package
    from scripts.devcontainer import combined_native_installation_package as package

    intent = ports['package_read_ports']['intent']
    intent_wire = package.public_installation_intent_wire(intent)
    assert sha256(intent_wire).hexdigest() == intent.fingerprint
    state = {'intent': intent_wire, 'approval': intent.fingerprint}
    call = dict(
        read_scope=lambda: json.loads(state['intent'])['scope'],
        read_owner_key=ports['read_owner_key'],
        read_intent=lambda: state['intent'],
        read_approval=lambda: state['approval'],
        read_catalog=ports['read_catalog'],
        read_catalog_fingerprint=ports['read_expected_fingerprint'],
        clock=ports['clock'],
    )
    return host_package, signer, package, directory, intent, ports, state, call


def test_actual_host_package_signatures_qualify_in_native_package_and_recover(package_host, monkeypatch):
    host_package, signer, package, directory, intent, ports, _, call = package_host
    wire = host_package.sign_approved_native_installation_package(**call)
    result = package.qualify_public_package(
        wire, **dict(ports['package_read_ports'], expected_fingerprint=sha256(wire).hexdigest())
    )
    assert result.intent == intent and len(result.registry.registrations) == 1
    assert not result.installation.scope != intent.scope
    monkeypatch.setattr(
        signer.host_signer, 'sign_with_existing_host_key', lambda *a: (_ for _ in ()).throw(AssertionError('resign'))
    )
    assert host_package.sign_approved_native_installation_package(**call) == wire
    assert len(list(directory.glob('native-source-package-*.verified'))) == 1


@pytest.mark.parametrize('fault', ['approval', 'foreign-catalog', 'source-change', 'execution', 'key-reuse'])
def test_host_package_signer_refuses_changed_or_unapproved_review(package_host, fault):
    host_package, _, _, directory, _, _, state, call = package_host
    data = json.loads(state['intent'])
    if fault == 'approval':
        state['approval'] = None
    elif fault == 'foreign-catalog':
        data['source_catalog_fingerprint'] = 'f' * 64
    elif fault == 'source-change':
        data['sources']['dns_resolution']['source_fingerprint'] = 'f' * 64
    elif fault == 'execution':
        data['execution_authorized'] = True
    else:
        data['pins']['appointment'] = data['pins']['dns-policy']
    if fault != 'approval':
        state['intent'] = canonical_statement(data)
        state['approval'] = sha256(state['intent']).hexdigest()
    with pytest.raises(ValueError):
        host_package.sign_approved_native_installation_package(**call)
    assert sorted(p.name for p in directory.iterdir()) == ['root.key', 'root.pub']


def test_host_package_uncertain_second_signature_keeps_first_and_never_retries(package_host, monkeypatch):
    host_package, signer, _, directory, _, _, _, call = package_host
    actual = signer.host_signer.sign_with_existing_host_key
    calls = []

    def fail_second(*args):
        calls.append(True)
        if len(calls) == 2:
            raise RuntimeError('uncertain registry')
        return actual(*args)

    monkeypatch.setattr(signer.host_signer, 'sign_with_existing_host_key', fail_second)
    for _ in range(2):
        with pytest.raises(ValueError):
            host_package.sign_approved_native_installation_package(**call)
    assert len(calls) == 2
    assert len(list(directory.glob('native-source-package-*.pending'))) == 1
    assert len(list(directory.glob('native-source-package-*.installation.json'))) == 1
    assert not list(directory.glob('native-source-package-*.verified'))


def test_verified_package_read_port_cannot_sign_missing_or_changed_record(package_host, monkeypatch):
    module, signer, _, directory, intent, _, state, call = package_host
    with pytest.raises(ValueError):
        module.read_verified_native_installation_package(**call)
    assert sorted(p.name for p in directory.iterdir()) == ['root.key', 'root.pub']
    wire = module.sign_approved_native_installation_package(**call)
    monkeypatch.setattr(
        signer.host_signer, 'sign_with_existing_host_key', lambda *a: (_ for _ in ()).throw(AssertionError('resign'))
    )
    assert module.read_verified_native_installation_package(**call) == wire
    current = module.bind_verified_native_package_fingerprint(wire, **call)
    assert current() == sha256(wire).hexdigest()
    state['approval'] = None
    with pytest.raises(ValueError):
        current()
    state['approval'] = intent.fingerprint
    path = directory / ('native-source-package-' + intent.fingerprint + '.verified')
    path.write_text('0' * 64, encoding='ascii')
    with pytest.raises(ValueError):
        current()
