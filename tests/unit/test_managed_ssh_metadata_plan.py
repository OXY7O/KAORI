"""Metadata-only authority independent of stale collection and proof roles."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer.managed_issuer_host_controller import InstallPermit
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import Receipt


@pytest.fixture
def authority():
    now = datetime(2026, 12, 29, 13, 0, tzinfo=UTC)
    root = Ed25519PrivateKey.generate()
    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    cluster = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'
    record = 'bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb'
    issuer = InstallPermit(
        project,
        'a' * 40,
        'sha256:' + 'b' * 64,
        'sha256:' + 'c' * 64,
        'sha256:' + 'd' * 64,
        cluster,
        2,
        1,
        1,
        'e' * 64,
        'f' * 64,
        1,
        2,
        project + '-issuer-authority',
        now - timedelta(hours=1),
        now + timedelta(hours=12),
        '1' * 64,
    )
    receipt = Receipt(
        'local-ssh-enrollment-' + record + '-' + '2' * 64 + '.verified',
        '3' * 64,
        '4' * 40,
        'sha256:' + '5' * 64,
        cluster,
        record,
        '2026-12-01T00:00:00.000000Z',
    )
    return issuer, receipt, now, root


def test_metadata_plan_is_stable_across_source_upgrade_and_exact_existing_policy(authority):
    from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import enrolled_metadata_policy
    from scripts.devcontainer.managed_ssh_metadata_plan import metadata_plan

    issuer, receipt, now, _ = authority
    plan = metadata_plan(issuer, receipt, now=now)
    assert (plan.child_policy, plan.child_acl) == enrolled_metadata_policy()
    assert plan.child_role['orphan'] is False and plan.child_role['token_explicit_max_ttl'] == 120
    assert 'kaori-automation/data' not in plan.child_acl and '/sign/' not in plan.child_acl
    assert 'auth/token/create/' in plan.parent_acl and 'kaori-automation/metadata' not in plan.parent_acl
    new = replace(issuer, source_sha='6' * 40, job_image='sha256:' + '7' * 64, evidence_ref='8' * 64)
    assert metadata_plan(new, receipt, now=now) == plan
    assert metadata_plan(issuer, replace(receipt, ref='9' * 64), now=now) != plan


@pytest.mark.parametrize(
    'variant', ['valid', 'wrong-source', 'wrong-public-pin', 'wrong-receipt', 'extra', 'expired', 'tampered']
)
def test_signed_metadata_permit_requires_exact_current_scope(authority, variant):
    from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload, metadata_plan, verify_metadata_permit

    issuer, receipt, now, root = authority
    pin = root.public_key().public_bytes_raw()
    plan = metadata_plan(issuer, receipt, now=now)
    payload = metadata_payload(issuer, receipt, '0' * 64, now=now)
    if variant == 'wrong-source':
        payload['source_sha'] = '9' * 40
    if variant == 'extra':
        payload['root'] = 'forbidden'
    signature = root.sign(canonical_statement(payload)).hex()
    if variant == 'tampered':
        signature = '0' * 128
    raw = canonical_statement({'payload': payload, 'signature': signature})
    if variant == 'wrong-public-pin':
        expected_pin = '9' * 64
    else:
        expected_pin = '0' * 64
    if variant == 'wrong-receipt':
        receipt = replace(receipt, ref='9' * 64)
    if variant == 'expired':
        now = issuer.expires_at
    if variant == 'valid':
        verified = verify_metadata_permit(raw, pin, issuer, receipt, expected_pin, now=now)
        assert verified.plan == plan and verified.evidence_ref == sha256(raw).hexdigest()
    else:
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            verify_metadata_permit(raw, pin, issuer, receipt, expected_pin, now=now)
