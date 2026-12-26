"""Deployment-side publication: only the reviewed snapshot and exact OpenBao ACL."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.bootstrap import inventory_publisher_operator as operator
from app.common.secret_provider_contracts import SecretProviderError
from app.infrastructure_automation.kubernetes.inventory_document import digest
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference, stored_document
from app.infrastructure_automation.kubernetes.inventory_publication_review import (
    InventoryPublisherEnrollment,
    approve_inventory_publication_request,
    inventory_publisher_policy_name,
    make_inventory_publication_request,
)

NOW = datetime(2026, 12, 19, 5, tzinfo=UTC)
INVENTORY = {'connection_id': 3, 'execution_authorized': False}
BASE = InventoryStoreReference(12, 'openbao', 'c4aaae88-0a9c-49d8-95a3-a38b48f46763', 'kaori-automation', 3, '')
REF = replace(BASE, fingerprint=digest(stored_document(BASE, INVENTORY)))
NAME = inventory_publisher_policy_name(REF)
REQUEST = make_inventory_publication_request(REF, requester_id=2, now=NOW)
REVIEW = approve_inventory_publication_request(
    REQUEST, current_reference=REF, reviewer_id=1, reviewer_is_super_admin=True, now=NOW + timedelta(seconds=1)
)


class Provider:
    endpoint = operator.native.ENDPOINT
    namespace = ''

    def __init__(self):
        self.calls = []
        self.writes = []
        self.version = 0
        self.policies = [NAME]
        self.identity_policies = []
        self.policy = {
            'policy': 'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
            f'path "{REF.path.removeprefix("/v1/").removesuffix(REF.fingerprint) + "+"}" {{ capabilities = ["create", "read"] }}\n'
            f'path "sys/policies/acl/{NAME}" {{ capabilities = ["read"] }}\n'
            'path "auth/token/revoke-self" { capabilities = ["update"] }'
        }
        self.on_missing = lambda: None
        self.readback = stored_document(REF, INVENTORY)

    def _request(self, path, *, token='', method='GET', payload=None):
        self.calls.append(path)
        if path == '/v1/auth/token/lookup-self':
            return 200, {'data': {'ttl': 60, 'policies': self.policies, 'identity_policies': self.identity_policies}}
        if path == '/v1/sys/policies/acl/' + NAME:
            return 200, {'data': self.policy}
        assert path == REF.path
        if method == 'POST':
            self.writes.append(payload)
            self.version = 1
            return 200, {'data': {'version': 1}}
        if self.version == 0:
            self.on_missing()
            return 404, {}
        return 200, {
            'data': {
                'data': {'document': self.readback},
                'metadata': {'version': 1, 'destroyed': False, 'deletion_time': ''},
            }
        }


@pytest.fixture
def provider(monkeypatch):
    server = Provider()
    monkeypatch.setattr(operator.native, '_require_current_cluster', lambda transport, *, cluster_id: None)
    monkeypatch.setattr(operator, '_publication_now', lambda: NOW + timedelta(seconds=30), raising=False)
    return server


def publish(provider, **overrides):
    kwargs = {
        'request': REQUEST,
        'review': REVIEW,
        'current_reference': REF,
        'requester_id': 2,
        'enrollment': InventoryPublisherEnrollment(REF, NAME, NOW + timedelta(minutes=5)),
        'inventory': INVENTORY,
        'token': 'test-publisher-token',
        'transport': provider,
    }
    return operator.publish_enrolled_inventory(**(kwargs | overrides))


def test_publication_uses_cas_zero_and_replay_only_reads(provider):
    for _ in range(2):
        receipt = publish(provider)
        assert receipt.version == 1
        assert receipt.fingerprint == REF.fingerprint
        assert receipt.execution_authorized is False
    assert provider.writes == [{'options': {'cas': 0}, 'data': {'document': stored_document(REF, INVENTORY)}}]


@pytest.mark.parametrize('kind', ['root', 'additional_identity', 'acl_drift', 'no_enrollment', 'inventory_drift'])
def test_no_write_without_exact_approval_and_openbao_authority(provider, kind):
    overrides = {}
    if kind == 'root':
        provider.policies = ['root']
    elif kind == 'additional_identity':
        provider.identity_policies = ['extra']
    elif kind == 'acl_drift':
        provider.policy['policy'] += '\npath "*" { capabilities = ["read"] }'
    elif kind == 'no_enrollment':
        overrides['enrollment'] = None
    else:
        overrides['inventory'] = INVENTORY | {'connection_id': 5}
    with pytest.raises(SecretProviderError):
        publish(provider, **overrides)
    assert provider.writes == []


def test_rechecks_approval_before_cas_after_initial_read(provider, monkeypatch):
    def expire():
        monkeypatch.setattr(operator, '_publication_now', lambda: NOW + timedelta(minutes=6))

    provider.on_missing = expire
    with pytest.raises(SecretProviderError):
        publish(provider)
    assert provider.writes == []


def test_wrong_readback_never_returns_a_receipt(provider):
    provider.readback = {'different': True}
    with pytest.raises(SecretProviderError):
        publish(provider)
    assert len(provider.writes) == 1


@pytest.mark.parametrize('change', [None, 'revoked', 'superseded', 'stale', 'wrong_original'])
def test_rehydrate_only_current_distinct_maker_checker(provider, monkeypatch, change):
    from types import SimpleNamespace

    from app.infrastructure_automation.kubernetes import inventory_publication_audit as audit

    maker = SimpleNamespace(role_id=5, auth_source='database', is_super_admin=False)
    reviewer = SimpleNamespace(role_id=1, auth_source='database', is_super_admin=True)
    pending = {
        'state': 'pending',
        'requester_id': 2,
        'requester_access': [5, 'database', False],
        'assigned_reviewer_id': 1,
        'reviewer_access': [1, 'database', True],
        'request_fingerprint': REQUEST.fingerprint,
        'inventory_fingerprint': REF.fingerprint,
        'requested_at': REQUEST.requested_at.isoformat(),
        'expires_at': REQUEST.expires_at.isoformat(),
        'publication_authorized': False,
        'execution_authorized': False,
    }
    original = SimpleNamespace(
        id=22, target_type=audit._TARGET, target_id='3', action=audit._REQUESTED, actor_user_id=2, metadata_json=pending
    )
    reviewed = SimpleNamespace(
        id=23,
        target_type=audit._TARGET,
        target_id='3',
        action=audit._REVIEWED,
        actor_user_id=1,
        metadata_json=pending
        | {
            'state': 'reviewed',
            'reviewer_id': 1,
            'request_event_id': 22,
            'reviewed_at': REVIEW.reviewed_at.isoformat(),
        },
    )
    if change == 'revoked':
        reviewer.is_super_admin = False
    if change == 'superseded':
        reviewed.id = 24
    if change == 'wrong_original':
        original.target_id = '4'
    now = NOW + timedelta(minutes=20) if change == 'stale' else NOW + timedelta(seconds=30)
    monkeypatch.setattr(audit, '_latest', lambda connection_id: reviewed)
    monkeypatch.setattr(audit, '_current_actor', {1: reviewer, 2: maker}.__getitem__)
    monkeypatch.setattr(audit, 'db', SimpleNamespace(session=SimpleNamespace(get=lambda *a, **k: original)))

    def execute():
        return operator.publish_recorded_inventory(
            current_reference=REF,
            requester_id=2,
            expected_review_id=23,
            enrollment=InventoryPublisherEnrollment(REF, NAME, NOW + timedelta(minutes=5)),
            inventory=INVENTORY,
            token='test-publisher-token',
            transport=provider,
        )

    monkeypatch.setattr(operator, '_publication_now', lambda: now)
    if change is None:
        assert execute().fingerprint == REF.fingerprint
        assert len(provider.writes) == 1
    else:
        with pytest.raises(SecretProviderError):
            execute()
        assert provider.calls == []
