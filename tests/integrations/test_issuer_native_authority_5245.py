"""Synthetic provider metadata and independently pinned receipt qualification (#5245)."""

from __future__ import annotations

import base64
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import (
    CredentialVersionSelector,
    ProviderCredentialVersionSelector,
    canonical_statement,
    provider_credential_version_statement,
)
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    TransitIssuerObservation,
    decode_transit_signature,
    qualify_transit_public_key,
)
from app.secrets_pki import issuer_authority
from app.secrets_pki.credential_issuer_resolution import IssuerPossessionChallenge, IssuerResolutionTarget

_NOW = datetime(2026, 11, 27, 6, tzinfo=UTC)
_ROOT = Ed25519PrivateKey.from_private_bytes(b'\x01' * 32)
_ISSUER = Ed25519PrivateKey.from_private_bytes(b'\x02' * 32)
_PUBLIC = _ISSUER.public_key().public_bytes_raw()
_KEY_DIGEST = sha256(_PUBLIC).hexdigest()
_CHALLENGE = 'c' * 64


def _binding(provider='openbao'):
    return TransitIssuerBinding(
        provider, 'https://fixture.invalid', 'cluster-fixture', '', 'transit', 'issuer', 1, _KEY_DIGEST
    )


def _metadata():
    return {
        'name': 'issuer',
        'type': 'ed25519',
        'supports_signing': True,
        'derived': False,
        'exportable': False,
        'allow_plaintext_backup': False,
        'deletion_allowed': False,
        'imported_key': False,
        'auto_rotate_period': 0,
        'latest_version': 1,
        'min_decryption_version': 1,
        'min_encryption_version': 0,
        'keys': {'1': {'public_key': base64.b64encode(_PUBLIC).decode('ascii')}},
    }


@pytest.mark.parametrize('provider', ['openbao', 'vault'])
def test_native_key_metadata_is_provider_version_bound(provider):
    assert qualify_transit_public_key(_metadata(), _binding(provider)) == _PUBLIC


@pytest.mark.parametrize(
    'changes',
    [
        {'type': 'rsa-2048'},
        {'derived': True},
        {'exportable': True},
        {'allow_plaintext_backup': True},
        {'deletion_allowed': True},
        {'imported_key': True},
        {'auto_rotate_period': 3600},
        {'auto_rotate_period': False},
        {'latest_version': 2},
        {'latest_version': True},
        {'min_decryption_version': 2},
        {'min_encryption_version': 2},
        {'supports_signing': False},
        {'name': 'other'},
        {'keys': {}},
        {'keys': {'1': {'public_key': 'not-base64'}}},
        {'keys': {'1': {'public_key': base64.b64encode(b'x' * 32).decode('ascii')}}},
    ],
)
def test_unsafe_missing_or_rotated_native_key_is_denied(changes):
    assert qualify_transit_public_key(_metadata() | changes, _binding()) is None


def test_missing_policy_flag_is_not_safe_default():
    metadata = _metadata()
    del metadata['exportable']
    assert qualify_transit_public_key(metadata, _binding()) is None


def test_signature_decoding_requires_exact_native_version():
    signature = _ISSUER.sign(b'fixture-only')
    encoded = base64.b64encode(signature).decode('ascii')
    assert decode_transit_signature(f'vault:v1:{encoded}', key_version=1) == signature
    for value in (f'vault:v2:{encoded}', f'vault:v01:{encoded}', encoded, f'vault:v1:{encoded} '):
        assert decode_transit_signature(value, key_version=1) is None


def _envelope(payload, key=_ROOT):
    return canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})


def _times():
    return {
        'issued_at': (_NOW - timedelta(minutes=1)).isoformat(),
        'expires_at': (_NOW + timedelta(minutes=4)).isoformat(),
    }


@pytest.fixture
def authority_files(monkeypatch):
    # Synthetic trust root, no real filesystem deployment or provider.
    transit = _binding()
    scope = CredentialIssuerScope(1, 'openbao', '', 'kv', 'a' * 64)
    scope = replace(scope, deployment_ref=issuer_authority.deployment_identity_ref(scope, transit))
    deployment = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': _KEY_DIGEST,
        'source_owner_id': 1,
        'checker_id': 2,
        **_times(),
    }
    deployment_file = f'deployment-{scope.deployment_ref}.json'
    files = {
        'root.pub': _ROOT.public_key().public_bytes_raw().hex().encode('ascii'),
        deployment_file: _envelope(deployment),
    }
    custody = {
        'schema': 'kaori.secrets.issuer_custody.v1',
        'state': 'active',
        'deployment_evidence_ref': sha256(files[deployment_file]).hexdigest(),
        'key_sha256': _KEY_DIGEST,
        'revision_number': 2,
        'challenge_sha256': _CHALLENGE,
        'source_owner_id': 1,
        'checker_id': 2,
        **_times(),
    }
    custody_file = f'custody-{_CHALLENGE}.json'
    files[custody_file] = _envelope(custody)
    monkeypatch.setattr(issuer_authority, '_read_authority_file', files.get)
    expected = IssuerPossessionChallenge(
        IssuerResolutionTarget(1, 'openbao', '', 'kv', scope.deployment_ref, 2),
        _KEY_DIGEST,
        _CHALLENGE,
        1,
        _NOW - timedelta(minutes=2),
        _NOW + timedelta(minutes=8),
    )
    observation = TransitIssuerObservation(transit, _PUBLIC.hex(), _NOW)
    return files, scope, deployment_file, deployment, custody_file, custody, expected, observation


def _resolve(fixture, *, checker=2, observation=None, now=_NOW):
    return issuer_authority.resolve_custody_authority(
        fixture[6], checker_id=checker, observation=observation or fixture[7], now=now
    )


def test_current_independent_deployment_and_custody_receipts(authority_files):
    files, scope, deployment_file, _, custody_file, _, _, _ = authority_files
    deployment = issuer_authority.resolve_deployment_authority(scope, now=_NOW)
    assert deployment is not None
    assert deployment.evidence_ref == sha256(files[deployment_file]).hexdigest()
    custody = _resolve(authority_files)
    assert custody is not None
    assert custody.evidence_ref == sha256(files[custody_file]).hexdigest()
    # Revocation/removal is re-read, not cached.
    del files[custody_file]
    assert _resolve(authority_files) is None


@pytest.mark.parametrize(
    'changes',
    [
        {'state': 'revoked'},
        {'revision_number': 3},
        {'challenge_sha256': 'd' * 64},
        {'checker_id': 1},
        {'source_owner_id': 9},
        {'key_sha256': 'e' * 64},
        {'deployment_evidence_ref': 'f' * 64},
        {'expires_at': _NOW.isoformat()},
        {'issued_at': (_NOW + timedelta(seconds=1)).isoformat()},
        {'extra': 'not-in-schema'},
    ],
)
def test_signed_but_wrong_custody_receipt_denied(authority_files, changes):
    files, _, _, _, custody_file, custody, _, _ = authority_files
    files[custody_file] = _envelope(custody | changes)
    assert _resolve(authority_files) is None


def test_wrong_signing_authority_or_missing_pin_denied(authority_files):
    files, _, _, _, custody_file, custody, _, _ = authority_files
    files[custody_file] = _envelope(custody, _ISSUER)
    assert _resolve(authority_files) is None
    files[custody_file] = _envelope(custody)
    del files['root.pub']
    assert _resolve(authority_files) is None


def test_provider_drift_stale_observation_and_checker_denied(authority_files):
    observation = authority_files[7]
    assert _resolve(authority_files, checker=1) is None
    assert _resolve(authority_files, observation=replace(observation, observed_at=_NOW - timedelta(seconds=61))) is None
    drifted = replace(observation.binding, cluster_id='other-cluster')
    assert _resolve(authority_files, observation=replace(observation, binding=drifted)) is None


def test_current_deployment_revocation_invalidates_custody(authority_files):
    files, _, deployment_file, deployment, _, _, _, _ = authority_files
    files[deployment_file] = _envelope(deployment | {'state': 'revoked'})
    assert _resolve(authority_files) is None


def test_noncanonical_envelope_denied(authority_files):
    files, _, _, _, custody_file, _, _, _ = authority_files
    files[custody_file] = files[custody_file].replace(b'"payload":', b'"payload": ')
    assert _resolve(authority_files) is None


def test_missing_real_authority_directory_denies(monkeypatch, tmp_path):
    monkeypatch.setattr(issuer_authority, '_AUTHORITY_DIR', tmp_path / 'missing')
    assert issuer_authority._read_authority_file('root.pub') is None
    assert issuer_authority._read_authority_file('../root.pub') is None


def test_boolean_source_identity_cannot_match_integer_scope(authority_files):
    files, scope, deployment_file, deployment, _, _, _, _ = authority_files
    altered_scope = dict(deployment['scope'], instance_id=True)
    files[deployment_file] = _envelope(deployment | {'scope': altered_scope})
    assert issuer_authority.resolve_deployment_authority(scope, now=_NOW) is None


@pytest.fixture
def typed_evidence(authority_files):
    files, scope = authority_files[:2]
    deployment = issuer_authority.resolve_deployment_authority(scope, now=_NOW)
    assert deployment is not None
    selector = ProviderCredentialVersionSelector(
        'openbao',
        scope.deployment_ref,
        2,
        '11111111-2222-4333-8444-555555555555',
        7,
        CredentialVersionSelector(
            1, '', 'kv', sha256(b'fixture/ssh').hexdigest(), 2, (_NOW - timedelta(days=1)).isoformat()
        ),
    )
    issued, expires = _NOW, _NOW + timedelta(minutes=3)
    statement = provider_credential_version_statement(selector, issued_at=issued, expires_at=expires)
    assert statement is not None
    payload = {
        'schema': 'kaori.secrets.typed_credential_evidence.v1',
        'state': 'active',
        'deployment_evidence_ref': deployment.evidence_ref,
        'issuer_evidence_ref': 'e' * 64,
        'key_sha256': _KEY_DIGEST,
        'statement_sha256': sha256(statement).hexdigest(),
        'issuer_signature': _ISSUER.sign(statement).hex(),
        'source_owner_id': 1,
        'checker_id': 2,
        'issued_at': issued.isoformat(),
        'expires_at': expires.isoformat(),
    }
    name = issuer_authority.credential_evidence_name(selector)
    files[name] = _envelope(payload)
    return files, selector, deployment, name, payload


def _resolve_typed(fixture, *, selector=None, now=_NOW, issuer_ref='e' * 64):
    _, original, deployment, _, _ = fixture
    return issuer_authority.resolve_typed_credential_evidence(
        selector or original,
        deployment=deployment,
        issuer_evidence_ref=issuer_ref,
        verification_key=_ISSUER.public_key(),
        now=now,
    )


@pytest.mark.parametrize('state', ['active', 'revoked', 'newer', 'wrong_checker'])
def test_publication_issuer_uses_latest_native_revision(typed_evidence, monkeypatch, state):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from app.secrets_pki import credential_evidence_publication as publication

    _, selector, deployment, _, expected = typed_evidence
    scope = deployment.scope
    source = SimpleNamespace(
        id=scope.instance_id,
        integration_type='secrets_pki',
        provider_key='openbao',
        enabled=True,
        lifecycle_status='active',
        readiness_status='ready',
    )
    row = SimpleNamespace(
        integration_instance_id=scope.instance_id,
        provider_key='openbao',
        provider_namespace=scope.provider_namespace,
        mount=scope.mount,
        deployment_ref=scope.deployment_ref,
        revision_number=selector.issuer_revision + (state == 'newer'),
        lifecycle_status='revoked' if state == 'revoked' else 'active',
        algorithm='ed25519',
        public_key_hex=_PUBLIC.hex(),
        key_sha256=_KEY_DIGEST,
        requested_by_user_id=1,
        approved_by_user_id=3 if state == 'wrong_checker' else 2,
        recorded_by_user_id=3 if state == 'wrong_checker' else 2,
        evidence_ref=expected['issuer_evidence_ref'],
        approved_at=_NOW - timedelta(minutes=1),
        recorded_at=_NOW - timedelta(minutes=1),
        effective_from=_NOW - timedelta(minutes=1),
        effective_until=_NOW + timedelta(minutes=4),
    )
    monkeypatch.setattr(publication, 'db', SimpleNamespace(engine=object()))
    monkeypatch.setattr(publication, 'Session', lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(publication, '_latest_issuer', lambda *args: (row, source))
    ref = publication._current_publication_issuer(
        selector, deployment, issued_at=_NOW, expires_at=_NOW + timedelta(minutes=3), now=_NOW
    )
    assert ref == (expected['issuer_evidence_ref'] if state == 'active' else None)


@pytest.mark.parametrize('envelope', ['flat', 'nested', 'mirrored'])
def test_openbao_transit_returns_only_scoped_exact_version_signature(typed_evidence, monkeypatch, envelope):
    from app.secrets_pki import credential_evidence_publication as publication

    files, selector, deployment, _, expected = typed_evidence
    calls = []
    policies = [publication._publication_policy(deployment)]
    capability_override = []
    from cryptography.hazmat.primitives import serialization

    key = (
        Ed25519PrivateKey.generate()
        .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption())
        .decode('ascii')
    )
    created = selector.credential.provider_created_time
    metadata = {'created_time': created, 'deletion_time': '', 'destroyed': False}
    payload = {'schema': 'kaori.secrets.kv2.ssh_private_key.v1', 'username': 'fixture', 'private_key': key}

    class Transport:
        def _request(self, path, **kwargs):
            calls.append((path, kwargs))
            if path == '/v1/kv/metadata/fixture/ssh':
                assert kwargs['token'] == 'fixture-inspection'
                return 200, {
                    'data': {
                        'current_version': 2,
                        'oldest_version': 2,
                        'max_versions': 10,
                        'cas_required': True,
                        'versions': {'2': metadata},
                    }
                }
            if path == '/v1/kv/data/fixture/ssh':
                assert kwargs == {'token': 'fixture-inspection', 'kv2_version': 2}
                return 200, {'data': {'metadata': metadata | {'version': 2}, 'data': payload}}
            if path == '/v1/auth/token/lookup-self':
                return 200, {
                    'data': {
                        'policies': policies,
                        'identity_policies': [],
                        'ttl': 30,
                        'renewable': False,
                    }
                }
            if path == '/v1/sys/capabilities-self':
                if capability_override:
                    return 200, capability_override[-1]
                exact = {
                    'transit/keys/issuer': ['read'],
                    'transit/sign/issuer': ['update'],
                }
                if envelope == 'flat':
                    return 200, exact
                if envelope == 'nested':
                    return 200, {'data': exact}
                # OpenBao 2.7.3 returns both native data and identical top-level mirrors.
                return 200, {'data': exact, **exact}
            if path == '/v1/transit/keys/issuer':
                return 200, {'data': _metadata()}
            assert path == '/v1/transit/sign/issuer'
            assert kwargs['method'] == 'POST'
            sign_payload = kwargs['payload']
            assert sign_payload['key_version'] == 1
            assert base64.b64decode(sign_payload['input']) == provider_credential_version_statement(
                selector, issued_at=_NOW, expires_at=_NOW + timedelta(minutes=3)
            )
            return 200, {
                'data': {
                    'signature': 'vault:v1:'
                    + base64.b64encode(bytes.fromhex(expected['issuer_signature'])).decode('ascii')
                }
            }

    issuer_refs = [expected['issuer_evidence_ref']]
    monkeypatch.setattr(publication, '_current_publication_issuer', lambda *args, **kwargs: issuer_refs[-1])
    monkeypatch.setattr(publication, '_transport', lambda *args, **kwargs: Transport())
    monkeypatch.setattr(publication, '_active_cluster', lambda *args: None)
    monkeypatch.setattr(publication, '_qualify_token', lambda *args, **kwargs: None, raising=False)
    args = dict(
        deployment=deployment,
        token='fixture-token',
        inspection_token='fixture-inspection',
        credential_path='fixture/ssh',
        issued_at=_NOW,
        expires_at=_NOW + timedelta(minutes=3),
    )
    prepared = publication._prepare_with_openbao_transit(selector, **args, clock=lambda: _NOW)
    assert prepared == canonical_statement(expected)
    name = issuer_authority.credential_evidence_name(selector)
    original = files.pop(name)
    finish = dict(
        deployment=deployment,
        verification_key=_ISSUER.public_key(),
        issued_at=_NOW,
        expires_at=_NOW + timedelta(minutes=3),
        now=_NOW,
    )
    artifact = publication.finalize_openbao_credential_evidence(
        selector, payload=prepared, independent_signature=_ROOT.sign(prepared), **finish
    )
    assert artifact == (name, original)
    files[name] = artifact[1]
    assert _resolve_typed(typed_evidence) is not None
    assert (
        publication.finalize_openbao_credential_evidence(
            selector, payload=prepared, independent_signature=_ISSUER.sign(prepared), **finish
        )
        is None
    )
    issuer_refs.append(None)
    assert (
        publication.finalize_openbao_credential_evidence(
            selector, payload=prepared, independent_signature=_ROOT.sign(prepared), **finish
        )
        is None
    )
    issuer_refs.pop()
    assert sum(path == '/v1/transit/sign/issuer' for path, _ in calls) == 1
    paths = [path for path, _ in calls]
    assert paths.index('/v1/kv/data/fixture/ssh') < paths.index('/v1/transit/sign/issuer')
    calls.clear()
    payload['schema'] = 'wrong'
    with pytest.raises(publication.SecretProviderError, match='Credential evidence signing'):
        publication._prepare_with_openbao_transit(selector, **args, clock=lambda: _NOW)
    assert not any(path == '/v1/transit/sign/issuer' for path, _ in calls)
    payload['schema'] = 'kaori.secrets.kv2.ssh_private_key.v1'

    calls.clear()
    policies.append('default')
    with pytest.raises(publication.SecretProviderError, match='Credential evidence signing'):
        publication._prepare_with_openbao_transit(selector, **args, clock=lambda: _NOW)
    assert not any(path == '/v1/transit/sign/issuer' for path, _ in calls)
    policies.pop()
    exact = {'transit/keys/issuer': ['read'], 'transit/sign/issuer': ['update']}
    for invalid in (
        {'data': exact, **exact, 'transit/sign/issuer': ['read', 'update']},
        {'data': exact | {'transit/sign/issuer': ['read', 'update']}, **exact},
        {'data': exact | {'transit/keys/other': ['read']}},
        {'data': {'transit/keys/issuer': ['read']}},
    ):
        capability_override.append(invalid)
        calls.clear()
        with pytest.raises(publication.SecretProviderError, match='Credential evidence signing'):
            publication._prepare_with_openbao_transit(selector, **args, clock=lambda: _NOW)
        assert not any(path.startswith('/v1/transit/') for path, _ in calls)
    capability_override.clear()
    issuer_refs.append(None)
    calls.clear()
    with pytest.raises(publication.SecretProviderError, match='Credential evidence signing'):
        publication._prepare_with_openbao_transit(selector, **args, clock=lambda: _NOW)
    assert calls == []
    issuer_refs.pop()
    files.pop('root.pub')
    calls.clear()
    with pytest.raises(publication.SecretProviderError, match='Credential evidence signing'):
        publication._prepare_with_openbao_transit(selector, **args, clock=lambda: _NOW)
    assert calls == []


def test_install_openbao_credential_evidence_is_idempotent_and_never_overwrites(typed_evidence, tmp_path, monkeypatch):
    from app.secrets_pki import credential_evidence_publication as publication
    from scripts.devcontainer import issuer_receipt

    files, selector, deployment, name, expected = typed_evidence
    monkeypatch.setattr(
        publication,
        '_current_publication_issuer',
        lambda *args, **kwargs: expected['issuer_evidence_ref'],
    )
    deployment_name = 'deployment-' + deployment.scope.deployment_ref + '.json'
    for filename in ('root.pub', deployment_name):
        (tmp_path / filename).write_bytes(files[filename])
    payload = canonical_statement(expected)
    args = dict(
        selector=selector,
        deployment=deployment,
        verification_key=_ISSUER.public_key(),
        payload=payload,
        independent_signature=_ROOT.sign(payload),
        issued_at=_NOW,
        expires_at=_NOW + timedelta(minutes=3),
        now=_NOW,
    )
    with pytest.raises(ValueError):
        issuer_receipt.install_openbao_credential_evidence(tmp_path, **(args | {'independent_signature': b'x' * 64}))
    assert not (tmp_path / name).exists()
    checksum = issuer_receipt.install_openbao_credential_evidence(tmp_path, **args)
    assert checksum == sha256(files[name]).hexdigest()
    assert issuer_receipt.install_openbao_credential_evidence(tmp_path, **args) == checksum
    assert (tmp_path / name).read_bytes() == files[name]
    assert (tmp_path / name).stat().st_mode & 0o777 == 0o444
    (tmp_path / name).chmod(0o644)
    (tmp_path / name).write_bytes(b'previous authority artifact')
    with pytest.raises(ValueError):
        issuer_receipt.install_openbao_credential_evidence(tmp_path, **args)
    assert (tmp_path / name).read_bytes() == b'previous authority artifact'


def test_build_typed_evidence_round_trip(typed_evidence):
    from app.secrets_pki.credential_evidence_publication import (
        assemble_credential_evidence,
        prepare_credential_evidence_payload,
    )

    files, selector, deployment, name, expected = typed_evidence
    original = files.pop(name)
    issuer_signature = bytes.fromhex(expected['issuer_signature'])
    args = dict(
        deployment=deployment,
        issuer_evidence_ref=expected['issuer_evidence_ref'],
        verification_key=_ISSUER.public_key(),
        issued_at=_NOW,
        expires_at=_NOW + timedelta(minutes=3),
        now=_NOW,
    )
    assert prepare_credential_evidence_payload(selector, issuer_signature=b'x' * 64, **args) is None
    payload = prepare_credential_evidence_payload(selector, issuer_signature=issuer_signature, **args)
    assert payload == canonical_statement(expected)
    assert (
        assemble_credential_evidence(
            selector, issuer_signature=issuer_signature, independent_signature=b'x' * 64, **args
        )
        is None
    )
    artifact = assemble_credential_evidence(
        selector, issuer_signature=issuer_signature, independent_signature=_ROOT.sign(payload), **args
    )
    assert artifact == (name, original)
    files[name] = artifact[1]
    assert _resolve_typed(typed_evidence) is not None


def test_exact_typed_evidence_requires_both_signatures_and_current_files(typed_evidence):
    files, _, _, name, payload = typed_evidence
    result = _resolve_typed(typed_evidence)
    assert result is not None
    assert result.evidence_ref == sha256(files[name]).hexdigest()
    files[name] = _envelope(payload, _ISSUER)
    assert _resolve_typed(typed_evidence) is None
    files[name] = _envelope(payload | {'issuer_signature': '0' * 128})
    assert _resolve_typed(typed_evidence) is None
    del files[name]
    assert _resolve_typed(typed_evidence) is None


@pytest.mark.parametrize(
    'changes',
    [
        {'state': 'revoked'},
        {'deployment_evidence_ref': '0' * 64},
        {'issuer_evidence_ref': '0' * 64},
        {'key_sha256': '0' * 64},
        {'statement_sha256': '0' * 64},
        {'source_owner_id': True},
        {'checker_id': 1},
        {'expires_at': _NOW.isoformat()},
        {'extra': 'not-in-schema'},
    ],
)
def test_wrong_independent_typed_receipt_denies_even_with_valid_root_signature(typed_evidence, changes):
    files, _, _, name, payload = typed_evidence
    files[name] = _envelope(payload | changes)
    assert _resolve_typed(typed_evidence) is None


def test_version_issuer_and_deployment_rotation_invalidate_typed_evidence(typed_evidence):
    files, selector, deployment, name, _ = typed_evidence
    for changed in (
        replace(selector, issuer_revision=3),
        replace(selector, representation_id=8),
        replace(selector, credential=replace(selector.credential, version=3)),
    ):
        # Even copying a valid receipt under the new selector's name cannot
        # transfer the provider signature to another version or issuer.
        files[issuer_authority.credential_evidence_name(changed)] = files[name]
        assert _resolve_typed(typed_evidence, selector=changed) is None
    assert _resolve_typed(typed_evidence, issuer_ref='f' * 64) is None
    assert _resolve_typed(typed_evidence, now=_NOW + timedelta(minutes=3)) is None
    del files[f'deployment-{deployment.scope.deployment_ref}.json']
    assert _resolve_typed(typed_evidence) is None


def test_opaque_deployment_reference_resolves_only_current_signed_scope(authority_files):
    files, scope, deployment_file, deployment, _, _, _, _ = authority_files
    result = issuer_authority.resolve_deployment_reference(scope.deployment_ref, now=_NOW)
    assert result == issuer_authority.resolve_deployment_authority(scope, now=_NOW)
    assert result is not None and result.scope == scope
    assert issuer_authority.resolve_deployment_reference('../root.pub', now=_NOW) is None
    changed = dict(deployment, scope=dict(deployment['scope'], mount='other'))
    files[deployment_file] = _envelope(changed)
    assert issuer_authority.resolve_deployment_reference(scope.deployment_ref, now=_NOW) is None
    del files[deployment_file]
    assert issuer_authority.resolve_deployment_reference(scope.deployment_ref, now=_NOW) is None


@pytest.mark.parametrize('receipt_state', ['verified', 'missing', 'expired', 'wrong_signer', 'wrong_scope'])
def test_native_issuer_setup_reports_only_current_exact_signed_receipt(authority_files, monkeypatch, receipt_state):
    from types import SimpleNamespace

    from flask import Flask

    from app.secrets_pki import issuer_web

    files, scope, deployment_file, deployment, *_ = authority_files
    transit = _binding()
    if receipt_state == 'missing':
        del files[deployment_file]
    elif receipt_state == 'expired':
        files[deployment_file] = _envelope(deployment | {'expires_at': _NOW.isoformat()})
    elif receipt_state == 'wrong_signer':
        files[deployment_file] = _envelope(deployment, key=_ISSUER)
    elif receipt_state == 'wrong_scope':
        files[deployment_file] = _envelope(deployment | {'scope': asdict(replace(scope, instance_id=2))})

    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_DEV_VSCODE_NATIVE', '1')
    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: False)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(has_permission=lambda key: True))
    monkeypatch.setattr(issuer_web, '_native_setup_deployment', lambda: (scope, transit.endpoint, transit.cluster_id))
    monkeypatch.setattr(issuer_web, 'datetime', SimpleNamespace(now=lambda tz: _NOW))
    web = Flask(__name__)
    web.config['APP_ENV'] = 'development'
    with web.test_request_context():
        entry = issuer_web.issuer_setup_entry()
    assert entry == {'can_download': True, 'receipt_verified': receipt_state == 'verified'}


def test_split_credential_evidence_installer_requires_live_validator_before_write(
    typed_evidence, tmp_path, monkeypatch
):
    from scripts.devcontainer.issuer_receipt import install_credential_evidence_with_validator

    files, selector, deployment, name, expected = typed_evidence
    payload = canonical_statement(expected)
    signature = _ROOT.sign(payload)
    for filename in ('root.pub', 'deployment-' + deployment.scope.deployment_ref + '.json'):
        (tmp_path / filename).write_bytes(files[filename])
    calls = []

    def refused():
        calls.append('validator')
        return None

    with pytest.raises(ValueError):
        install_credential_evidence_with_validator(
            tmp_path,
            selector=selector,
            deployment=deployment,
            verification_key=_ISSUER.public_key(),
            issuer_evidence_ref=expected['issuer_evidence_ref'],
            payload=payload,
            independent_signature=signature,
            issued_at=_NOW,
            expires_at=_NOW + timedelta(minutes=3),
            clock=lambda: _NOW,
            live_validator=refused,
        )
    assert not (tmp_path / name).exists()
    assert calls
    calls.clear()

    def qualified():
        calls.append('validator')
        return name, files[name]

    digest = install_credential_evidence_with_validator(
        tmp_path,
        selector=selector,
        deployment=deployment,
        verification_key=_ISSUER.public_key(),
        issuer_evidence_ref=expected['issuer_evidence_ref'],
        payload=payload,
        independent_signature=signature,
        issued_at=_NOW,
        expires_at=_NOW + timedelta(minutes=3),
        clock=lambda: _NOW,
        live_validator=qualified,
    )
    assert digest == sha256(files[name]).hexdigest()
    assert len(calls) >= 4
    assert (tmp_path / name).read_bytes() == files[name]
