"""Regression: shared disposable public receipt must verify and reject drift."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta

import pytest

from app.secrets_pki import issuer_authority
from tests.integrations.native_fixture_issuer_5562 import select_fixture_issuer, signed_fixture_issuer


def test_fixture_public_issuer_exact_scope_signature_and_expiry(monkeypatch):
    now = datetime.now(UTC)
    files, scope, public = signed_fixture_issuer(
        instance_id=8, namespace='', mount='kv', owner_id=1, checker_id=2, now=now
    )
    value = {
        'issuer_files': {k: v.hex() for k, v in files.items()},
        'issuer_scope': asdict(scope),
        'issuer_public_key': public.hex(),
    }
    monkeypatch.setattr(issuer_authority, '_read_authority_file', files.get)
    expected = issuer_authority.resolve_deployment_authority(scope, now=now)
    assert expected is not None
    assert select_fixture_issuer(value, now=now)[1] == expected
    assert issuer_authority.resolve_deployment_authority(replace(scope, instance_id=9), now=now) is None
    assert issuer_authority.resolve_deployment_authority(scope, now=now + timedelta(minutes=11)) is None
    tampered = dict(files)
    tampered['root.pub'] = b'0' * 64
    monkeypatch.setattr(issuer_authority, '_read_authority_file', tampered.get)
    assert issuer_authority.resolve_deployment_authority(scope, now=now) is None
    with pytest.raises(AssertionError):
        select_fixture_issuer(value, now=now)


def test_fixture_shared_typed_file_name_and_signature(monkeypatch):
    from tests.integrations.native_fixture_issuer_5562 import signed_fixture_typed_issuer

    now = datetime.now(UTC)
    files, scope, public, selector, revision, proof = signed_fixture_typed_issuer(
        instance_id=8,
        namespace='',
        mount='kv',
        owner_id=1,
        checker_id=2,
        identity='11111111-2222-4333-8444-555555555555',
        representation_id=2,
        path_sha256='a' * 64,
        version=1,
        now=now,
        expires_at=now + timedelta(minutes=5),
    )
    value = {
        'issuer_files': {k: v.hex() for k, v in files.items()},
        'issuer_scope': asdict(scope),
        'issuer_public_key': public.hex(),
    }
    monkeypatch.setattr(issuer_authority, '_read_authority_file', files.get)
    monkeypatch.setattr(
        issuer_authority, '_credential_names', lambda expected: (issuer_authority.credential_evidence_name(expected),)
    )
    _scope, deployment, key = select_fixture_issuer(value, now=now)
    actual = issuer_authority.resolve_typed_credential_evidence(
        selector,
        deployment=deployment,
        issuer_evidence_ref=revision['evidence_ref'],
        verification_key=key,
        now=now,
    )
    assert actual == proof


def test_fixture_typed_history_current_generation_and_gap_denial(monkeypatch):
    from tests.integrations.native_fixture_issuer_5562 import signed_fixture_typed_issuer

    now = datetime.now(UTC)
    files, scope, public, selector, revision, proof = signed_fixture_typed_issuer(
        instance_id=8,
        namespace='',
        mount='kv',
        owner_id=1,
        checker_id=2,
        identity='11111111-2222-4333-8444-555555555555',
        representation_id=2,
        path_sha256='a' * 64,
        version=1,
        now=now,
        expires_at=now + timedelta(minutes=5),
        history_count=12,
    )
    assert len(files) == 15
    value = {
        'issuer_files': {k: v.hex() for k, v in files.items()},
        'issuer_scope': asdict(scope),
        'issuer_public_key': public.hex(),
    }
    monkeypatch.setattr(issuer_authority, '_read_authority_file', files.get)
    monkeypatch.setattr(
        issuer_authority,
        '_credential_names',
        lambda expected: tuple(
            name
            for name in files
            if name.startswith(issuer_authority.credential_evidence_name(expected).removesuffix('.json'))
        ),
    )
    _, deployment, key = select_fixture_issuer(value, now=now)

    def resolve():
        return issuer_authority.resolve_typed_credential_evidence(
            selector, deployment=deployment, issuer_evidence_ref=revision['evidence_ref'], verification_key=key, now=now
        )

    assert resolve() == proof
    del files[issuer_authority.credential_evidence_name(selector, 5)]
    assert resolve() is None
