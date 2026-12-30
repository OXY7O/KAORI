"""Receipt rollover should not require new native proof-role identities."""

from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.secrets_pki.issuer_authority import inspect_signed_authority
from scripts.devcontainer.managed_ssh_evidence_plan import (
    managed_evidence_plan,
    select_role_plan,
    select_role_plan_from_install,
)
from scripts.devcontainer.managed_ssh_receipt_lineage import qualify_receipt_lineage
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


def signed_receipts():
    """Reproduce the X300 mismatch without accessing production keys or hosts."""
    value, now = selection()
    authority = value.native.deployment
    root = Ed25519PrivateKey.generate()
    pin = root.public_key().public_bytes_raw().hex().encode()
    before = now - timedelta(hours=2)
    after = now
    schema = 'kaori.secrets.issuer_deployment.v1'

    def signed(issued, expires, *, signer=root, mutate=None):
        payload = {
            'schema': schema,
            'state': 'active',
            'scope': asdict(authority.scope),
            'transit': asdict(authority.transit),
            'key_sha256': authority.transit.key_sha256,
            'source_owner_id': authority.source_owner_id,
            'checker_id': authority.checker_id,
            'issued_at': issued.isoformat(),
            'expires_at': expires.isoformat(),
        }
        if mutate:
            mutate(payload)
        raw = canonical_statement({'payload': payload, 'signature': signer.sign(canonical_statement(payload)).hex()})
        return raw, inspect_signed_authority(raw, pin, schema=schema, now=issued)

    old_raw, original = signed(before - timedelta(minutes=1), before + timedelta(hours=1))
    new_raw, renewed = signed(after - timedelta(minutes=1), after + timedelta(hours=2))
    assert original is not None and renewed is not None
    assert original[2] < renewed[1] and original[3] != renewed[3]
    assert {k: v for k, v in original[0].items() if k not in ('issued_at', 'expires_at')} == {
        k: v for k, v in renewed[0].items() if k not in ('issued_at', 'expires_at')
    }

    def candidate(record, at):
        deployment = replace(authority, issued_at=record[1], expires_at=record[2], evidence_ref=record[3])
        return replace(
            value,
            native=replace(value.native, deployment=deployment),
            issued_at=at,
            expires_at=at + timedelta(minutes=30),
        )

    return candidate(original, before), candidate(renewed, after), old_raw, new_raw, pin, before, after, signed, root


def test_exact_signed_receipt_renewal_changes_only_receipt_identity_not_native_roles():
    original, renewed, old_raw, new_raw, pin, before, after, _, _ = signed_receipts()
    original_plan = managed_evidence_plan(original, project=PROJECT, connection_id=2, now=before)
    renewed_plan_without_lineage = managed_evidence_plan(renewed, project=PROJECT, connection_id=2, now=after)
    assert original_plan != renewed_plan_without_lineage  # reproduces the previous refusal
    lineage = qualify_receipt_lineage(
        renewed.native.deployment, new_raw, ((sha256(old_raw).hexdigest(), old_raw),), pin, now=after
    )
    renewed_with_lineage = replace(renewed, managed_receipt_lineage=lineage)
    assert lineage.anchor_ref == lineage.current_ref
    renewed_with_lineage = select_role_plan(
        renewed_with_lineage, project=PROJECT, connection_id=2, expected=original_plan.fingerprint, now=after
    )
    renewed_plan = managed_evidence_plan(renewed_with_lineage, project=PROJECT, connection_id=2, now=after)
    assert original_plan == renewed_plan, 'unchanged exact native role scope must survive authenticated receipt renewal'
    assert renewed_with_lineage.native.deployment.evidence_ref != original.native.deployment.evidence_ref
    assert renewed_with_lineage.native.deployment.evidence_ref == lineage.current_ref
    assert renewed_with_lineage.managed_receipt_lineage.anchor_ref == original.native.deployment.evidence_ref
    assert renewed_with_lineage.expires_at == renewed.expires_at


@pytest.mark.parametrize(
    'mutation',
    [
        'bad-hash',
        'wrong-root',
        'owner-drift',
        'overlap',
        'duplicate',
        'current-mismatch',
        'expired-current',
        'key-drift',
    ],
)
def test_unqualified_receipt_history_never_derives_native_role_identity(mutation):
    original, renewed, old_raw, new_raw, pin, before, after, signed, _ = signed_receipts()
    ref = sha256(old_raw).hexdigest()
    archive = ((ref, old_raw),)
    current = renewed.native.deployment
    if mutation == 'bad-hash':
        archive = (('0' * 64, old_raw),)
    elif mutation == 'wrong-root':
        raw, _ = signed(before - timedelta(minutes=1), before + timedelta(hours=1), signer=Ed25519PrivateKey.generate())
        archive = ((sha256(raw).hexdigest(), raw),)
    elif mutation == 'owner-drift':
        raw, _ = signed(
            before - timedelta(minutes=1),
            before + timedelta(hours=1),
            mutate=lambda payload: payload.update(source_owner_id=999),
        )
        archive = ((sha256(raw).hexdigest(), raw),)
    elif mutation == 'key-drift':
        raw, _ = signed(
            before - timedelta(minutes=1),
            before + timedelta(hours=1),
            mutate=lambda payload: payload.update(key_sha256='0' * 64),
        )
        archive = ((sha256(raw).hexdigest(), raw),)
    elif mutation == 'overlap':
        raw, _ = signed(before - timedelta(minutes=1), after + timedelta(minutes=1))
        archive = ((sha256(raw).hexdigest(), raw),)
    elif mutation == 'duplicate':
        archive = (archive[0], archive[0])
    elif mutation == 'current-mismatch':
        current = original.native.deployment
    elif mutation == 'expired-current':
        after = current.expires_at
    with pytest.raises(ValueError, match='receipt renewal lineage'):
        qualify_receipt_lineage(current, new_raw, archive, pin, now=after)


def test_no_archive_keeps_exact_current_plan_and_missing_history_cannot_match_previous_roles():
    original, renewed, _, new_raw, pin, before, after, _, _ = signed_receipts()
    lineage = qualify_receipt_lineage(renewed.native.deployment, new_raw, (), pin, now=after)
    assert lineage.anchor_ref == lineage.current_ref == renewed.native.deployment.evidence_ref
    with_lineage = replace(renewed, managed_receipt_lineage=lineage)
    assert managed_evidence_plan(with_lineage, project=PROJECT, connection_id=2, now=after) == managed_evidence_plan(
        renewed, project=PROJECT, connection_id=2, now=after
    )
    assert managed_evidence_plan(with_lineage, project=PROJECT, connection_id=2, now=after) != managed_evidence_plan(
        original, project=PROJECT, connection_id=2, now=before
    )


def test_binding_rechecks_live_receipt_and_pin_without_serializing_anchor(monkeypatch):
    _, renewed, old_raw, new_raw, pin, _, after, _, _ = signed_receipts()
    from scripts.devcontainer import managed_ssh_receipt_lineage as lineage
    from scripts.ssh_evidence_delegation import serialize_intake

    files = {'root.pub': pin, f'deployment-{renewed.native.deployment.scope.deployment_ref}.json': new_raw}
    archive = ((sha256(old_raw).hexdigest(), old_raw),)
    monkeypatch.setattr(lineage.issuer_authority, '_read_authority_file', lambda name: files.get(name))
    monkeypatch.setattr(lineage, 'read_expired_deployment_receipts', lambda *a: archive)
    bound = lineage.bind_managed_receipt_lineage(renewed, now=after)
    assert bound.managed_receipt_lineage.history == (archive[0][0],)
    assert bound.managed_receipt_lineage.anchor_ref == bound.native.deployment.evidence_ref
    assert serialize_intake(2, bound) == serialize_intake(2, renewed)

    def changed(*args):
        files['root.pub'] = b'not the independently pinned root'
        return archive

    monkeypatch.setattr(lineage, 'read_expired_deployment_receipts', changed)
    with pytest.raises(ValueError, match='receipt renewal lineage'):
        lineage.bind_managed_receipt_lineage(renewed, now=after)


def test_public_archive_reader_does_not_accept_writable_directory(tmp_path):
    from app.security.authority_files import read_expired_deployment_receipts

    ref = 'a' * 64
    path = tmp_path / f'.expired-deployment-{ref}.json-{"b" * 64}'
    path.write_bytes(b'not authority')
    assert read_expired_deployment_receipts(tmp_path, ref) is None
    assert read_expired_deployment_receipts(tmp_path, '../../anything') is None


def test_signed_installed_plan_selects_actual_receipt_not_oldest_archive():
    original, renewed, old_raw, new_raw, pin, before, after, signed, root = signed_receipts()
    # There was already a renewal before SSH roles were first installed.
    earliest_raw, earliest = signed(before - timedelta(hours=3), before - timedelta(hours=2))
    assert earliest is not None
    archive = ((sha256(earliest_raw).hexdigest(), earliest_raw), (sha256(old_raw).hexdigest(), old_raw))
    lineage = qualify_receipt_lineage(renewed.native.deployment, new_raw, archive, pin, now=after)
    fresh = replace(renewed, managed_receipt_lineage=lineage)
    actual_plan = managed_evidence_plan(original, project=PROJECT, connection_id=2, now=before)
    earliest_selection = replace(fresh, managed_receipt_lineage=replace(lineage, anchor_ref=earliest[3]))
    assert managed_evidence_plan(earliest_selection, project=PROJECT, connection_id=2, now=after) != actual_plan
    # A fresh installation, in contrast, always uses the current receipt.
    assert managed_evidence_plan(fresh, project=PROJECT, connection_id=2, now=after) == managed_evidence_plan(
        renewed, project=PROJECT, connection_id=2, now=after
    )
    payload = dict(
        schema='kaori.local.managed_ssh_evidence_install.v1',
        state='active',
        purpose='publish-typed-public-ssh-evidence',
        project=PROJECT,
        connection_id=2,
        plan_fingerprint=actual_plan.fingerprint,
        source_sha='a' * 40,
        job_image='sha256:' + 'b' * 64,
        sign_identity_sha256='d' * 64,
        inspect_identity_sha256='e' * 64,
        key_sha256=original.native.deployment.transit.key_sha256,
        issued_at=before.isoformat(),
        expires_at=(before + timedelta(minutes=30)).isoformat(),
    )
    raw_install = canonical_statement(dict(payload=payload, signature=root.sign(canonical_statement(payload)).hex()))
    selected = select_role_plan_from_install(
        fresh, raw_install, pin, project=PROJECT, connection_id=2, now=after, historical=True
    )
    assert selected.managed_receipt_lineage.anchor_ref == original.native.deployment.evidence_ref
    assert managed_evidence_plan(selected, project=PROJECT, connection_id=2, now=after) == actual_plan
    with pytest.raises(ValueError, match='Managed SSH evidence plan'):
        select_role_plan_from_install(fresh, raw_install, pin, project=PROJECT, connection_id=2, now=after)
    # A differently signed or fabricated plan cannot select an unrelated archived anchor.
    for change in ('plan', 'root'):
        bad = {**payload, 'plan_fingerprint': 'f' * 64} if change == 'plan' else payload
        signer = root if change == 'plan' else Ed25519PrivateKey.generate()
        invalid = canonical_statement(dict(payload=bad, signature=signer.sign(canonical_statement(bad)).hex()))
        with pytest.raises(ValueError, match='Managed SSH evidence plan'):
            select_role_plan_from_install(
                fresh, invalid, pin, project=PROJECT, connection_id=2, now=after, historical=True
            )


def test_archive_change_during_binding_refuses(monkeypatch):
    _, renewed, old_raw, new_raw, pin, _, after, _, _ = signed_receipts()
    from scripts.devcontainer import managed_ssh_receipt_lineage as lineage

    files = {'root.pub': pin, f'deployment-{renewed.native.deployment.scope.deployment_ref}.json': new_raw}
    monkeypatch.setattr(lineage.issuer_authority, '_read_authority_file', lambda name: files.get(name))
    archive = ((sha256(old_raw).hexdigest(), old_raw),)
    reads = iter((archive, ()))
    monkeypatch.setattr(lineage, 'read_expired_deployment_receipts', lambda *args: next(reads))
    with pytest.raises(ValueError, match='receipt renewal lineage'):
        lineage.bind_managed_receipt_lineage(renewed, now=after)
