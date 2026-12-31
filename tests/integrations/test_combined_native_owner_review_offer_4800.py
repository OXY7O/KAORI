"""Redacted owner review bound to actual prepared intent, signed deployment and scope."""

from datetime import timedelta

import pytest
from test_combined_native_setup_job_4800 import phase_session as phase_session
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal

from scripts.devcontainer.managed_issuer_protocol import canonical_statement


def review(phase_session):
    native, _, base, _, _, rpc, _, _, _, clock = phase_session
    request = dict(base, phase='prepare-package', intent_fingerprint=None, package_fingerprint=None, package_wire=None)
    result = native.run_native_setup_phase(request, read_host=rpc, clock=clock)
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=17,
        checker_id=18,
        cluster_id=request['scope']['cluster'],
        expires_at=(clock() + timedelta(minutes=15)).isoformat(),
    )
    return request, result, deployment, clock()


def test_offer_derived_from_exact_public_intent_no_key_or_endpoint(phase_session):
    from scripts.devcontainer import combined_native_review_offer as offer

    request, result, deployment, now = review(phase_session)
    raw = offer.build_review_offer(request, result, deployment, now=now)
    data = offer.parse_review_offer(raw, now=now)
    assert data['scope'] == request['scope'] and data['intent_fingerprint'] == result['intent_fingerprint']
    assert data['registered'] == ['dns_resolution'] and len(data['unavailable']) == 3
    assert data['source_owner_id'] == 17 and data['checker_id'] == 18
    assert not any(k in str(data) for k in ('public_key', 'authority_ref', 'pins', 'custody_fingerprint', 'endpoint'))
    assert not data['execution_authorized'] and not data['mutation_authorized'] and not data['full_preflight_verified']


@pytest.mark.parametrize('fault', ['wrong_count', 'scope', 'expired', 'flag', 'actor', 'catalog'])
def test_offer_refuses_unqualified_review_and_deployment(phase_session, fault):
    from scripts.devcontainer import combined_native_review_offer as offer

    request, result, deployment, now = review(phase_session)
    if fault == 'wrong_count':
        result.update(registered_count=4, unavailable_count=0)
    if fault == 'scope':
        deployment['cluster_id'] = '22222222-2222-4222-8222-222222222222'
    if fault == 'expired':
        deployment['expires_at'] = now.isoformat()
    if fault == 'flag':
        result['execution_authorized'] = True
    if fault == 'actor':
        deployment['checker_id'] = deployment['source_owner_id']
    if fault == 'catalog':
        request['catalog_fingerprint'] = '0' * 64
    with pytest.raises(ValueError):
        offer.build_review_offer(request, result, deployment, now=now)


def test_offer_parse_rejects_extra_fields_and_expiry(phase_session):
    from scripts.devcontainer import combined_native_review_offer as offer

    request, result, deployment, now = review(phase_session)
    data = offer.parse_review_offer(offer.build_review_offer(request, result, deployment, now=now), now=now)
    with pytest.raises(ValueError):
        offer.parse_review_offer(canonical_statement(dict(data, key='not public')), now=now)
    from datetime import datetime

    with pytest.raises(ValueError):
        offer.parse_review_offer(canonical_statement(data), now=datetime.fromisoformat(data['expires_at']))


def test_durable_review_and_single_claim(phase_session, tmp_path):
    from hashlib import sha256

    from scripts.devcontainer import combined_native_review_offer as offer
    from scripts.devcontainer import managed_native_owner_review_journal as journal
    from scripts.devcontainer.combined_native_setup_owner_service import NativeSetupOwnerPackageReview

    request, result, deployment, now = review(phase_session)
    wire = offer.build_review_offer(request, result, deployment, now=now)
    data = offer.parse_review_offer(wire, now=now)
    item = NativeSetupOwnerPackageReview(
        canonical_statement(request),
        bytes.fromhex(result['intent_wire']),
        result['intent_fingerprint'],
        result['registered_count'],
        result['unavailable_count'],
        wire,
    )
    tmp_path.chmod(0o700)
    ref = journal.persist_owner_review(tmp_path, item, now=now)
    assert ref == sha256(wire).hexdigest()
    assert journal.persist_owner_review(tmp_path, item, now=now) == ref
    assert journal.read_owner_review(tmp_path, ref, now=now) == item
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
    with pytest.raises(ValueError):
        journal.claim_owner_installation(tmp_path, item, dict(approval, actor_id=999), now=now)
    assert journal.claim_owner_installation(tmp_path, item, approval, now=now) == ref
    with pytest.raises(ValueError):
        journal.claim_owner_installation(tmp_path, item, approval, now=now)
    outcome = dict(item.presentation(), state='setup_required')
    with pytest.raises(ValueError):
        journal.record_owner_installation(tmp_path, item, dict(approval, actor_id=999), outcome, now=now)
    journal.record_owner_installation(tmp_path, item, approval, outcome, now=now)
    with pytest.raises(ValueError):
        journal.record_owner_installation(tmp_path, item, approval, outcome, now=now)
