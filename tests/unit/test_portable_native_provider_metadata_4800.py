"""Local private metadata workload is create-only and reused without manual keys."""

import pytest

from scripts.devcontainer import portable_native_provider_metadata as prepare

SCOPE = dict(
    project='kaori-dev-fresh-vscode-0123456789abcdef',
    cluster='11111111-1111-4111-8111-111111111111',
    source='a' * 40,
    image='sha256:' + 'b' * 64,
    connection_id=2,
    source_review_fingerprint='c' * 64,
    ee_digest='sha256:' + 'd' * 64,
)
PURPOSE = 'independent_clock_reference'


def test_exact_local_workload_reused_and_private_key_never_returned(tmp_path, monkeypatch):
    state = tmp_path / SCOPE['project']
    state.mkdir(mode=0o700)
    (state / 'combined-independent-witness').mkdir(mode=0o700)
    monkeypatch.setattr(prepare.host, '_require_host_context', lambda *a: state)
    monkeypatch.setattr(prepare.host, '_locks', lambda *a: None)
    source = dict(
        state='registered',
        public_key='a' * 64,
        authority_ref=prepare.provider_reference(SCOPE, PURPOSE),
        source_fingerprint='c' * 64,
    )
    expected = dict(scope=SCOPE, purpose=PURPOSE, catalog_fingerprint='e' * 64, source=source)
    result = prepare.prepare_metadata_workload(expected, checkout='/fixture/KAORI', read_approved=lambda: expected)
    assert set(result) == {'public_key', 'workload_public_sha256'} and result['public_key'].startswith(
        '-----BEGIN PUBLIC KEY-----'
    )
    key = state / 'combined-independent-witness/provider-metadata' / PURPOSE / 'identity.pem'
    assert key.is_file() and key.stat().st_mode & 0o777 == 0o600
    old = key.stat().st_ino
    renewed = dict(expected, catalog_fingerprint='f' * 64)
    assert (
        prepare.prepare_metadata_workload(renewed, checkout='/fixture/KAORI', read_approved=lambda: renewed) == result
    )
    assert key.stat().st_ino == old
    foreign = dict(expected, source=dict(source, source_fingerprint='f' * 64))
    with pytest.raises(ValueError):
        prepare.prepare_metadata_workload(foreign, checkout='/fixture/KAORI', read_approved=lambda: foreign)
    with pytest.raises(ValueError):
        prepare.prepare_metadata_workload(expected, checkout='/fixture/KAORI', read_approved=lambda: None)
    marker = key.parent / 'verified'
    marker.unlink()  # test-only interrupted state
    with pytest.raises(ValueError):
        prepare.prepare_metadata_workload(expected, checkout='/fixture/KAORI', read_approved=lambda: expected)


def test_read_only_workload_refuses_missing_role_without_creating(tmp_path, monkeypatch):
    state = tmp_path / SCOPE['project']
    state.mkdir(mode=0o700)
    base = state / 'combined-independent-witness'
    base.mkdir(mode=0o700)
    monkeypatch.setattr(prepare.host, '_require_host_context', lambda *a: state)
    monkeypatch.setattr(prepare.host, '_locks', lambda *a: None)
    source = dict(
        state='registered',
        public_key='a' * 64,
        authority_ref=prepare.provider_reference(SCOPE, PURPOSE),
        source_fingerprint='c' * 64,
    )
    expected = dict(scope=SCOPE, purpose=PURPOSE, catalog_fingerprint='e' * 64, source=source)
    with pytest.raises(ValueError):
        prepare.prepare_metadata_workload(
            expected, checkout='/fixture/KAORI', read_approved=lambda: expected, allow_create=False
        )
    assert not list(base.iterdir())


def test_signer_workload_is_separate_from_metadata_with_same_source(tmp_path, monkeypatch):
    state = tmp_path / SCOPE['project']
    state.mkdir(mode=0o700)
    base = state / 'combined-independent-witness'
    base.mkdir(mode=0o700)
    monkeypatch.setattr(prepare.host, '_require_host_context', lambda *a: state)
    monkeypatch.setattr(prepare.host, '_locks', lambda *a: None)
    source = dict(
        state='registered',
        public_key='a' * 64,
        authority_ref=prepare.provider_reference(SCOPE, PURPOSE),
        source_fingerprint='c' * 64,
    )
    expected = dict(scope=SCOPE, purpose=PURPOSE, catalog_fingerprint='e' * 64, source=source)
    metadata = prepare.prepare_metadata_workload(expected, checkout='/fixture/KAORI', read_approved=lambda: expected)
    signer = prepare.prepare_metadata_workload(
        expected, checkout='/fixture/KAORI', read_approved=lambda: expected, workload_kind='signer'
    )
    assert signer != metadata
    leaf = base / 'provider-signer' / PURPOSE
    assert (leaf / 'identity.pem').stat().st_mode & 0o777 == 0o600
    assert (
        prepare.prepare_metadata_workload(
            expected,
            checkout='/fixture/KAORI',
            read_approved=lambda: expected,
            workload_kind='signer',
            allow_create=False,
        )
        == signer
    )
    assert b'native_provider_signer_workload.v1' in (leaf / 'pending').read_bytes()
    with pytest.raises(ValueError):
        prepare.prepare_metadata_workload(
            expected, checkout='/fixture/KAORI', read_approved=lambda: expected, workload_kind='other'
        )
