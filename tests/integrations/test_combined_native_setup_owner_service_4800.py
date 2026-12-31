"""Managed host owner package review, exact approval, and fixed operator dispatch."""

import json
from hashlib import sha256

import pytest
from test_combined_native_host_package_signer_4800 import package_host as package_host
from test_combined_native_source_host_signer_4800 import host as host
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal

from scripts.devcontainer import combined_native_setup_host_job as host_job


def test_owner_review_then_real_sign_then_fixed_package_dispatch(package_host, monkeypatch):
    from scripts.devcontainer import combined_native_setup_owner_service as service

    _, _, _, directory, intent, native, state, call = package_host
    catalog = call['read_catalog']()
    req = dict(
        scope=call['read_scope'](),
        phase='prepare-package',
        catalog_fingerprint=sha256(catalog).hexdigest(),
        predecessor_fingerprint=None,
        catalog_wire=catalog.hex(),
        predecessor_wire=None,
        issued_at=intent.issued_at.isoformat(),
        expires_at=intent.expires_at.isoformat(),
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    reads = host_job.ProtectedNativeSetupHostPorts(
        read_scope=call['read_scope'],
        read_owner_authorities=lambda: (call['read_owner_key'](), ()),
        read_native_pin=lambda role: None,
        read_policy_generation=lambda: None,
        read_catalog_fingerprint=call['read_catalog_fingerprint'],
        read_catalog_approval=call['read_catalog_fingerprint'],
        read_intent_approval=call['read_approval'],
        read_package_fingerprint=lambda: None,
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: {},
    )
    called = []

    def invoke(request, *, ports, clock):
        called.append(request['phase'])
        common = dict(
            registered_count=1,
            unavailable_count=3,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )
        if request['phase'] == 'prepare-package':
            return dict(
                common,
                state='approval_required',
                intent_fingerprint=intent.fingerprint,
                intent_wire=call['read_intent']().hex(),
            )
        assert (
            request['intent_fingerprint'] == intent.fingerprint
            and ports.read_package_fingerprint() == request['package_fingerprint']
        )
        wire = bytes.fromhex(request['package_wire'])
        assert sha256(wire).hexdigest() == request['package_fingerprint']
        assert json.loads(wire)['intent_fingerprint'] == intent.fingerprint
        return dict(common, state='setup_required')

    monkeypatch.setattr(service.transport, 'invoke_native_setup_operator', invoke)
    state['approval'] = None
    review = service.prepare_owner_package_review(
        req, ports=reads, read_catalog=call['read_catalog'], clock=call['clock']
    )
    assert review.presentation()['registered_count'] == 1 and called == ['prepare-package']
    with pytest.raises(ValueError):
        service.install_owner_approved_package(
            review, ports=reads, read_catalog=call['read_catalog'], clock=call['clock']
        )
    assert sorted(p.name for p in directory.iterdir()) == ['root.key', 'root.pub']
    state['approval'] = intent.fingerprint
    result = service.install_owner_approved_package(
        review, ports=reads, read_catalog=call['read_catalog'], clock=call['clock']
    )
    assert result['state'] == 'setup_required' and result['execution_authorized'] is False
    assert called == ['prepare-package', 'publish-package']


def test_published_review_requires_exact_app_owner_record_before_real_signing(package_host, monkeypatch):
    from scripts.devcontainer import combined_native_review_offer as offer
    from scripts.devcontainer import combined_native_setup_owner_service as service

    _, _, _, directory, intent, _, state, call = package_host
    catalog = call['read_catalog']()
    req = dict(
        scope=call['read_scope'](),
        phase='prepare-package',
        catalog_fingerprint=sha256(catalog).hexdigest(),
        predecessor_fingerprint=None,
        catalog_wire=catalog.hex(),
        predecessor_wire=None,
        issued_at=intent.issued_at.isoformat(),
        expires_at=intent.expires_at.isoformat(),
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    reads = host_job.ProtectedNativeSetupHostPorts(
        read_scope=call['read_scope'],
        read_owner_authorities=lambda: (call['read_owner_key'](), ()),
        read_native_pin=lambda role: None,
        read_policy_generation=lambda: None,
        read_catalog_fingerprint=call['read_catalog_fingerprint'],
        read_catalog_approval=call['read_catalog_fingerprint'],
        read_intent_approval=lambda: None,
        read_package_fingerprint=lambda: None,
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: {},
    )
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=17,
        checker_id=18,
        cluster_id=req['scope']['cluster'],
        expires_at=req['expires_at'],
    )
    called = []

    def invoke(request, *, ports, clock, read_deployment=None):
        called.append(request['phase'])
        common = dict(
            registered_count=1,
            unavailable_count=3,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )
        if request['phase'] == 'prepare-package':
            result = dict(
                common,
                state='approval_required',
                intent_fingerprint=intent.fingerprint,
                intent_wire=call['read_intent']().hex(),
            )
            raw = offer.build_review_offer(request, result, read_deployment(), now=clock())
            return dict(result, offer_fingerprint=sha256(raw).hexdigest())
        assert ports.read_intent_approval() == intent.fingerprint
        assert ports.read_package_fingerprint() == request['package_fingerprint']
        return dict(common, state='setup_required')

    monkeypatch.setattr(service.transport, 'invoke_native_setup_operator', invoke)
    prepared = service.prepare_owner_package_review(
        req, ports=reads, read_catalog=call['read_catalog'], clock=call['clock'], read_deployment=lambda: deployment
    )
    data = offer.parse_review_offer(prepared.offer_wire, now=call['clock']())
    fingerprint = sha256(prepared.offer_wire).hexdigest()
    record = dict(
        schema='kaori.automation.native_source_owner_approval.v1',
        purpose=offer.PURPOSE,
        state='approved',
        actor_id=17,
        offer_fingerprint=fingerprint,
        intent_fingerprint=intent.fingerprint,
        catalog_fingerprint=req['catalog_fingerprint'],
        scope=req['scope'],
        deployment_ref=data['deployment_ref'],
        deployment_evidence_ref=data['deployment_evidence_ref'],
        expires_at=data['expires_at'],
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    for value in (None, dict(record, offer_fingerprint='0' * 64), dict(record, actor_id=18)):
        with pytest.raises(ValueError):
            service.install_owner_approved_package(
                prepared,
                ports=reads,
                read_catalog=call['read_catalog'],
                clock=call['clock'],
                read_owner_approval=lambda _: value,
            )
    assert sorted(p.name for p in directory.iterdir()) == ['root.key', 'root.pub']
    result = service.install_owner_approved_package(
        prepared,
        ports=reads,
        read_catalog=call['read_catalog'],
        clock=call['clock'],
        read_owner_approval=lambda fp: record if fp == fingerprint else None,
    )
    assert result['state'] == 'setup_required' and called == ['prepare-package', 'publish-package']
