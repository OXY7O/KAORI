"""Actual existing host signer: first catalog only after exact owner review."""

import json
from datetime import timedelta
from hashlib import sha256

import pytest
from test_combined_native_source_host_signer_4800 import host as host
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture

from scripts.devcontainer.managed_issuer_protocol import canonical_statement


@pytest.fixture
def initial(host):
    signer, _, owner, old, directory, _, _ = host
    source = json.loads(old['read_catalog']())['payload']['sources']
    state = {'sources': source, 'active': None, 'approval': None}
    ports = dict(
        read_scope=old['read_scope'],
        read_owner_key=old['read_owner_key'],
        read_sources=lambda: state['sources'],
        read_active_fingerprint=lambda: state['active'],
        clock=old['clock'],
        issued_at=old['clock'](),
        expires_at=old['clock']() + timedelta(hours=1),
    )
    review = signer.prepare_initial_source_catalog_review(**ports)
    state['approval'] = review.fingerprint
    return signer, owner, directory, ports, review, state


def test_initial_catalog_approval_is_exact_and_recovered_without_resigning(initial, monkeypatch):
    signer, owner, directory, ports, review, state = initial
    assert review.registered_count == 1 and review.unavailable_count == 3
    assert not list(directory.glob('native-source-initial-*'))
    wire = signer.issue_initial_source_catalog(review, **ports, read_approval=lambda: state['approval'])
    row = json.loads(wire)
    assert canonical_statement(row['payload']) == review.statement
    assert (
        review.fingerprint
        == sha256(
            canonical_statement(
                {
                    'schema': 'kaori.automation.native_source_initial_review.v1',
                    'owner_public_key': owner.public_key().public_bytes_raw().hex(),
                    'statement_sha256': sha256(review.statement).hexdigest(),
                }
            )
        ).hexdigest()
    )
    owner.public_key().verify(bytes.fromhex(row['signature']), canonical_statement(row['payload']))
    monkeypatch.setattr(
        signer.host_signer, 'sign_with_existing_host_key', lambda *a: (_ for _ in ()).throw(AssertionError('resign'))
    )
    assert signer.issue_initial_source_catalog(review, **ports, read_approval=lambda: state['approval']) == wire
    assert len(list(directory.glob('native-source-initial-*.verified'))) == 1


@pytest.mark.parametrize('fault', ['approval', 'already-active', 'changed-selection', 'source-drift', 'unknown-active'])
def test_first_catalog_denies_missing_or_drifted_authority_before_signing(initial, fault):
    signer, _, directory, ports, review, state = initial
    if fault == 'approval':
        state['approval'] = None
    elif fault == 'already-active':
        state['active'] = 'a' * 64
    elif fault == 'changed-selection':
        state['sources'] = dict(state['sources'], dns_resolution={'state': 'unavailable'})
    elif fault == 'source-drift':
        ports['read_scope'] = lambda: dict(json.loads(review.statement)['scope'], source='f' * 40)
    elif fault == 'unknown-active':
        ports['read_active_fingerprint'] = lambda: (_ for _ in ()).throw(RuntimeError('unknown'))
    with pytest.raises(ValueError):
        signer.issue_initial_source_catalog(review, **ports, read_approval=lambda: state['approval'])
    assert sorted(p.name for p in directory.iterdir()) == ['root.key', 'root.pub']


def test_initial_uncertain_signature_is_never_retried(initial, monkeypatch):
    signer, _, directory, ports, review, state = initial
    seen = []

    def fault(*args):
        seen.append(True)
        raise RuntimeError('uncertain')

    monkeypatch.setattr(signer.host_signer, 'sign_with_existing_host_key', fault)
    for _ in range(2):
        with pytest.raises(ValueError):
            signer.issue_initial_source_catalog(review, **ports, read_approval=lambda: state['approval'])
    assert seen == [True]
    assert len(list(directory.glob('native-source-initial-*.pending'))) == 1
