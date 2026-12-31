"""Protected owner controller advances exactly one catalog, no automatic retry."""

from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_combined_native_owner_review_offer_4800 import review
from test_combined_native_setup_job_4800 import phase_session as phase_session
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal

from scripts.devcontainer import combined_native_review_offer as offer
from scripts.devcontainer import managed_native_owner_host_review as controller
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer.combined_native_setup_owner_service import NativeSetupOwnerPackageReview
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical


@pytest.fixture
def case(phase_session, tmp_path, monkeypatch):
    request, result, deployment, now = review(phase_session)
    wire = offer.build_review_offer(request, result, deployment, now=now)
    data = offer.parse_review_offer(wire, now=now)
    selected = NativeSetupOwnerPackageReview(
        canonical(request),
        bytes.fromhex(result['intent_wire']),
        result['intent_fingerprint'],
        result['registered_count'],
        result['unavailable_count'],
        wire,
    )
    tmp_path.chmod(0o700)
    host = SimpleNamespace(directory=tmp_path)
    calls = []
    state = dict(approval=None, failure=None)
    ref = sha256(wire).hexdigest()
    approval = dict(
        schema='kaori.automation.native_source_owner_approval.v1',
        purpose=offer.PURPOSE,
        actor_id=data['source_owner_id'],
        state='approved',
        offer_fingerprint=ref,
        **{
            k: data[k]
            for k in (
                'scope',
                'catalog_fingerprint',
                'deployment_ref',
                'deployment_evidence_ref',
                'expires_at',
                'intent_fingerprint',
            )
        },
        **{k: False for k in offer.FLAGS},
    )

    class Workspace:
        def __init__(self, host, *, scope, clock):
            assert scope == request['scope']

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read_deployment(self):
            return deployment

        def read_approval(self, fingerprint):
            assert fingerprint == ref
            return state['approval']

    def prepare(host, request, *, ports, read_catalog, clock):
        calls.append('prepare')
        if state['failure'] == 'prepare':
            raise ValueError('Interrupted')
        journal.persist_owner_review(host.directory, selected, now=clock())
        return selected

    def install(host, value, *, ports, read_catalog, clock):
        calls.append('install')
        assert value == selected
        approval = state['approval']
        journal.claim_owner_installation(host.directory, value, approval, now=clock())
        if state['failure'] == 'install':
            raise ValueError('Interrupted')
        outcome = dict(value.presentation(), state='setup_required')
        journal.record_owner_installation(host.directory, value, approval, outcome, now=clock())
        return outcome

    monkeypatch.setattr(controller, 'ManagedNativeOwnerWorkspaceRead', Workspace)
    monkeypatch.setattr(controller, 'prepare_managed_owner_review', prepare)
    monkeypatch.setattr(controller, 'install_managed_owner_review', install)
    # Native transport is a real separately tested boundary; this test only
    # exercises durable controller scheduling and actual protected journal.
    monkeypatch.setattr(controller.owner, '_current_catalog', lambda *a: bytes.fromhex(request['catalog_wire']))
    return (
        host,
        request,
        dict(ports=None, read_catalog=lambda: bytes.fromhex(request['catalog_wire']), clock=lambda: now),
        calls,
        state,
        approval,
    )


def test_selected_generation_waits_then_installs_once(case):
    host, request, ports, calls, state, approval = case
    assert controller.advance_managed_owner_review(host, request, **ports) == 'approval_required'
    assert controller.advance_managed_owner_review(host, request, **ports) == 'approval_required'
    assert calls == ['prepare']
    state['approval'] = approval
    assert controller.advance_managed_owner_review(host, request, **ports) == 'completed'
    assert controller.advance_managed_owner_review(host, request, **ports) == 'completed'
    assert calls == ['prepare', 'install']


@pytest.mark.parametrize('failure', ('prepare', 'install'))
def test_uncertain_attempt_never_repeats(case, failure):
    host, request, ports, calls, state, approval = case
    state['failure'] = failure
    if failure == 'install':
        assert controller.advance_managed_owner_review(host, request, **ports) == 'approval_required'
        state['approval'] = approval
    with pytest.raises(ValueError):
        controller.advance_managed_owner_review(host, request, **ports)
    state['failure'] = None
    before = list(calls)
    assert controller.advance_managed_owner_review(host, request, **ports) == 'attempt_uncertain'
    assert calls == before


def test_same_catalog_different_request_cannot_reprepare(case):
    host, request, ports, calls, state, approval = case
    assert controller.advance_managed_owner_review(host, request, **ports) == 'approval_required'
    from datetime import datetime, timedelta

    changed = dict(request, issued_at=(datetime.fromisoformat(request['issued_at']) + timedelta(seconds=1)).isoformat())
    with pytest.raises(ValueError):
        controller.advance_managed_owner_review(host, changed, **ports)
    assert calls == ['prepare']
