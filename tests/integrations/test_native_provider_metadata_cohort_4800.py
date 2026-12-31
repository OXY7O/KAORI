"""Exact previously approved catalog to public metadata plan and protected installer batch."""

from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from test_combined_native_source_host_signer_4800 import host as host
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_managed_native_owner_registration_4800 import selected as selected

from scripts.devcontainer import native_provider_metadata_cohort as cohort


@pytest.fixture
def case(selected):
    service, payload, wire, clock = selected
    request = dict(
        scope=payload['scope'],
        phase='prepare-package',
        catalog_fingerprint=payload['catalog_fingerprint'],
        predecessor_fingerprint=None,
        catalog_wire=wire.hex(),
        predecessor_wire=None,
        issued_at=payload['issued_at'],
        expires_at=payload['expires_at'],
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    public = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    digest = sha256(
        key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()
    packet = dict(
        request=request,
        owner_public_key=service.pin.hex(),
        workloads={'independent_clock_reference': dict(public_key=public, workload_public_sha256=digest)},
    )
    return service, payload, packet, clock


def test_bound_plan_rederives_exact_purpose_and_scope(case):
    service, payload, packet, clock = case
    plan = cohort.derive_metadata_cohort(packet, now=clock())
    assert (
        plan.request == packet['request']
        and plan.presentation()['catalog_fingerprint'] == payload['catalog_fingerprint']
    )
    assert plan.presentation()['registered_count'] == 1 and plan.presentation()['execution_authorized'] is False
    assert (
        plan.presentation()['roles']['independent_clock_reference']['workload_public_sha256']
        == packet['workloads']['independent_clock_reference']['workload_public_sha256']
    )
    assert plan.presentation()['roles']['independent_clock_reference']['authority_ref'] == plan.plans[0].authority_ref
    for bad in (
        dict(packet, workloads={}),
        dict(packet, owner_public_key='f' * 64),
        dict(packet, request=dict(packet['request'], scope=dict(payload['scope'], connection_id=99))),
    ):
        with pytest.raises(ValueError):
            cohort.derive_metadata_cohort(bad, now=clock())


def test_native_admin_requires_exact_cohort_approval_and_no_unauthorized_role(case, monkeypatch):
    service, payload, packet, clock = case
    plan = cohort.derive_metadata_cohort(packet, now=clock())
    calls = []

    def provision(**kw):
        p = kw['plan']
        assert kw['authority_current'](p.fingerprint)
        calls.append(p.purpose)
        return dict(
            purpose=p.purpose,
            workload_public_sha256=p.workload_public_sha256,
            public_key=p.provider_public_key,
            authority_ref=p.authority_ref,
            execution_authorized=False,
            mutation_authorized=False,
        )

    monkeypatch.setattr(cohort, 'provision_provider_metadata', provision)
    with pytest.raises(ValueError):
        cohort.provision_metadata_cohort(
            packet, transport=None, root='fixture', read_approval=lambda: None, clock=clock
        )
    assert not calls
    result = cohort.provision_metadata_cohort(
        packet, transport=None, root='fixture', read_approval=lambda: plan.fingerprint, clock=clock
    )
    assert calls == ['independent_clock_reference']
    assert cohort.qualify_enrollment_receipt(plan.presentation(), result) == result
    with pytest.raises(ValueError):
        cohort.qualify_enrollment_receipt(plan.presentation(), dict(result, execution_authorized=True))
