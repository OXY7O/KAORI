"""Fixed stock operator operation prepares only an approved public metadata workload."""

import json

import pytest
from test_combined_native_source_host_signer_4800 import host as host
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_managed_native_owner_registration_4800 import selected as selected

from scripts.devcontainer import combined_native_setup_operator as operator
from scripts.devcontainer import combined_native_setup_owner_transport as transport
from scripts.devcontainer import portable_native_provider_metadata as workload


def test_exact_catalog_role_stock_dispatch_and_reuse(selected, tmp_path, monkeypatch):
    service, payload, wire, clock = selected
    scope = payload['scope']
    purpose = 'independent_clock_reference'
    request = dict(
        scope=scope,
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
    state = tmp_path / scope['project']
    state.mkdir(mode=0o700)
    (state / 'combined-independent-witness').mkdir(mode=0o700)
    monkeypatch.setattr(operator, '_locks', lambda *a: None)
    monkeypatch.setattr(workload.host, '_locks', lambda *a: None)
    monkeypatch.setattr(workload.host, '_require_host_context', lambda *a: state)
    approval = [request['catalog_fingerprint']]

    def read(op, arg):
        assert arg is None and op in ('scope', 'catalog_fingerprint', 'catalog_approval', 'owner')
        return {
            'scope': scope,
            'catalog_fingerprint': request['catalog_fingerprint'],
            'catalog_approval': approval[0],
            'owner': [service.pin.hex(), []],
        }[op]

    def run(p):
        return operator.run_metadata_workload_request(
            request, p, project=scope['project'], checkout='/fixture/KAORI', read_owner=read, clock=clock
        )

    result = run(purpose)
    assert transport.qualify_metadata_workload_result(result) == result
    assert run(purpose) == result
    assert (state / 'combined-independent-witness/provider-metadata' / purpose / 'identity.pem').is_file()
    with pytest.raises(ValueError):
        run('dns_resolution')  # unavailable in exact catalog
    approval[0] = None
    with pytest.raises(ValueError):
        run(purpose)
    assert json.loads(wire)['payload']['sources']['dns_resolution'] == {'state': 'unavailable'}


def test_metadata_transport_public_result_rejects_unbound_or_extra_fields():
    with pytest.raises(ValueError):
        transport.qualify_metadata_workload_result(dict(public_key='private', workload_public_sha256='a' * 64))
    with pytest.raises(ValueError):
        transport.qualify_metadata_workload_result(
            dict(public_key='public', workload_public_sha256='a' * 64, token='not-public')
        )


def test_source_generation_dispatch_never_accepts_unsigned_or_unapproved_catalog(selected, monkeypatch):
    from scripts.devcontainer import combined_native_setup_host_mounts as mounts

    service, payload, wire, clock = selected
    scope = payload['scope']
    request = dict(
        scope=scope,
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
    monkeypatch.setattr(operator, '_locks', lambda *a: None)
    allowed = [request['catalog_fingerprint']]
    calls = []

    def read(op, arg):
        assert arg is None and op in ('scope', 'catalog_fingerprint', 'catalog_approval', 'owner')
        return {
            'scope': scope,
            'catalog_fingerprint': request['catalog_fingerprint'],
            'catalog_approval': allowed[0],
            'owner': [service.pin.hex(), []],
        }[op]

    def prepare(req, *, checkout, ports, clock):
        assert ports.read_scope() == scope and ports.read_catalog_approval() == request['catalog_fingerprint']
        calls.append(True)
        return dict(
            state='generation_directories_prepared',
            catalog_fingerprint=request['catalog_fingerprint'],
            leaf_count=len(mounts.source_generation_leaves(req)),
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )

    monkeypatch.setattr(mounts, 'prepare_source_generation_directories_stock', prepare)
    assert (
        operator.run_source_generation_request(
            request, project=scope['project'], checkout='/fixture/KAORI', read_owner=read, clock=clock
        )['leaf_count']
        == 6
    )
    allowed[0] = None
    with pytest.raises(ValueError):
        operator.run_source_generation_request(
            request, project=scope['project'], checkout='/fixture/KAORI', read_owner=read, clock=clock
        )
    assert calls == [True]
