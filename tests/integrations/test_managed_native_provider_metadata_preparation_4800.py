"""Protected installer creates one public metadata cohort, not native authority."""

from hashlib import sha256

import pytest
from test_combined_native_source_host_signer_4800 import host as host
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_managed_native_owner_registration_4800 import selected as selected
from test_native_provider_metadata_cohort_4800 import case as case

from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer import managed_native_provider_metadata_preparation as preparation
from scripts.devcontainer import native_provider_metadata_cohort as cohort
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical


def test_preparation_requires_exact_selection_and_reuses_read_only(case, monkeypatch):
    service, payload, packet, clock = case
    selection = dict({k: v for k, v in payload.items() if k != 'readers'}, schema=preparation.SCHEMA)
    calls = []

    def invoke(request, *, ports, clock, metadata_purpose, metadata_read_only):
        assert request == packet['request']
        assert metadata_purpose == 'independent_clock_reference'
        assert ports.read_owner_authorities()[0] == service.pin
        assert ports.read_catalog_approval() == payload['catalog_fingerprint']
        calls.append(metadata_read_only)
        return packet['workloads'][metadata_purpose]

    def plan(host, value, *, now):
        assert value == packet
        return cohort.derive_metadata_cohort(value, now=now).presentation()

    monkeypatch.setattr(preparation.transport, 'invoke_native_setup_operator', invoke)
    monkeypatch.setattr(preparation, '_derive_public', plan)
    with pytest.raises(ValueError):
        preparation.prepare_managed_provider_metadata(service, selection, read_approval=lambda: None, clock=clock)
    assert not calls
    approval = sha256(canonical(selection)).hexdigest()
    first = preparation.prepare_managed_provider_metadata(
        service, selection, read_approval=lambda: approval, clock=clock
    )
    assert first.packet == packet and first.presentation['registered_count'] == 1
    expected_readers = dict(
        payload['readers'],
        independent_clock_reference=dict(
            state='registered',
            workload_public_sha256=packet['workloads']['independent_clock_reference']['workload_public_sha256'],
        ),
    )
    assert first.registration_payload == dict(payload, readers=expected_readers)
    assert calls == [False] and registration.read_registered_native_owner(service, now=clock()) is None
    assert (
        preparation.prepare_managed_provider_metadata(service, selection, read_approval=lambda: approval, clock=clock)
        == first
    )
    assert calls == [False, True]
    changed = dict(selection, policy_generation='f' * 64)
    with pytest.raises(ValueError):
        preparation.prepare_managed_provider_metadata(
            service, changed, read_approval=lambda: sha256(canonical(changed)).hexdigest(), clock=clock
        )
    assert calls == [False, True]


def test_native_admin_claim_signs_only_exact_approved_cohort_once(case, monkeypatch):
    from scripts.devcontainer.native_provider_metadata_cohort_public import (
        admin_approval_payload,
        qualify_admin_approval,
    )

    service, payload, packet, clock = case
    selection = dict({k: v for k, v in payload.items() if k != 'readers'}, schema=preparation.SCHEMA)

    def invoke(request, *, ports, clock, metadata_purpose, metadata_read_only):
        return packet['workloads'][metadata_purpose]

    monkeypatch.setattr(preparation.transport, 'invoke_native_setup_operator', invoke)
    monkeypatch.setattr(
        preparation,
        '_derive_public',
        lambda host, value, now: cohort.derive_metadata_cohort(value, now=now).presentation(),
    )
    selection_approval = sha256(canonical(selection)).hexdigest()
    prepared = preparation.prepare_managed_provider_metadata(
        service, selection, read_approval=lambda: selection_approval, clock=clock
    )
    statement = admin_approval_payload(prepared.packet, prepared.presentation, now=clock())
    admin = sha256(canonical(statement)).hexdigest()
    with pytest.raises(ValueError):
        preparation.claim_metadata_admin_enrollment(
            service,
            prepared,
            read_preparation_approval=lambda: selection_approval,
            read_admin_approval=lambda: None,
            clock=clock,
        )
    wire = preparation.claim_metadata_admin_enrollment(
        service,
        prepared,
        read_preparation_approval=lambda: selection_approval,
        read_admin_approval=lambda: admin,
        clock=clock,
    )
    assert (
        qualify_admin_approval(packet, prepared.presentation, wire, service.pin, now=clock())
        == prepared.presentation['cohort_fingerprint']
    )
    with pytest.raises(ValueError):
        qualify_admin_approval(packet, prepared.presentation, wire, b'0' * 32, now=clock())
    with pytest.raises(ValueError):
        preparation.claim_metadata_admin_enrollment(
            service,
            prepared,
            read_preparation_approval=lambda: selection_approval,
            read_admin_approval=lambda: admin,
            clock=clock,
        )
