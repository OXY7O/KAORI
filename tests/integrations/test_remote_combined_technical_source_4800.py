"""Offline source-review fixture for the distinct technical observation operation."""

import pytest

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_combined_technical_source as module
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, _raw_blob
from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def source_fixture(tmp_path, monkeypatch):
    for name in module._EXPECTED_BLOBS:
        item = tmp_path / name
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(b'fixture')
    policy = {
        'execution_enabled': False,
        'mutation_authorized': False,
        'full_preflight_verified': False,
        'upstream': {'commit': module.UPSTREAM_COMMIT},
        'scope': {'mode': 'passive_local_observations_only'},
    }
    profile = {'execution_enabled': False, 'mutation_authorized': False, 'upstream': {'commit': module.UPSTREAM_COMMIT}}
    (tmp_path / module.TECHNICAL_POLICY).write_bytes(canonical_statement(policy))
    (tmp_path / module.TECHNICAL_PROFILE).write_bytes(canonical_statement(profile))
    pins = {name: _raw_blob((tmp_path / name).read_bytes()) for name in module._EXPECTED_BLOBS}
    monkeypatch.setattr(module, '_EXPECTED_BLOBS', pins)
    (tmp_path / module.TECHNICAL_MANIFEST).write_bytes(canonical_statement(module._expected_manifest()))
    pins[module.TECHNICAL_MANIFEST] = _raw_blob((tmp_path / module.TECHNICAL_MANIFEST).read_bytes())
    replies = {
        ('rev-parse', '--show-toplevel'): str(tmp_path),
        ('remote', 'get-url', 'origin'): 'https://github.com/OXY7O/kaori-operations.git',
        ('rev-parse', 'HEAD'): module.TECHNICAL_CANDIDATE_SHA,
        ('status', '--porcelain', '--untracked-files=all'): '',
    }
    monkeypatch.setattr(module, '_git', lambda root, *args: replies[args])
    return tmp_path, replies


def test_accepted_source_pin_is_not_facts_v1_and_snapshot_is_allowlisted(source_fixture):
    path, _ = source_fixture
    review = module.review_combined_technical_source_candidate(str(path))
    assert review.revision == '2acdce2bafd68ea8a63e806fa21909251a412aa8'
    assert review.revision != REMOTE_CANDIDATE_SHA
    assert review.execution_authorized is False
    assert review.mutation_authorized is False
    assert review.fingerprint == module.combined_technical_source_fingerprint()
    with module.prepare_combined_technical_source_candidate(str(path)) as snapshot:
        root = snapshot.root
        assert {str(f.relative_to(root)) for f in root.rglob('*') if f.is_file()} == set(module._EXPECTED_BLOBS)
        assert snapshot.review == review
        assert snapshot.execution_authorized is False
        assert root.stat().st_mode & 0o777 == 0o700
        assert all((root / f).stat().st_mode & 0o777 == 0o600 for f in module._EXPECTED_BLOBS)
    assert not root.exists()


@pytest.mark.parametrize(
    ('args', 'value'),
    [
        (('remote', 'get-url', 'origin'), 'https://invalid.example/operations.git'),
        (('rev-parse', 'HEAD'), 'fe075943866c9362d226408dc9001905c6d75e24'),
        (('status', '--porcelain', '--untracked-files=all'), ' M unexpected'),
    ],
)
def test_wrong_origin_revision_or_dirty_source_denies(source_fixture, args, value):
    path, replies = source_fixture
    replies[args] = value
    with pytest.raises(AutomationPilotDenied):
        module.review_combined_technical_source_candidate(str(path))


def test_raw_blob_drift_and_symlink_deny(source_fixture):
    path, _ = source_fixture
    playbook = path / module.TECHNICAL_PLAYBOOK
    original = playbook.read_bytes()
    playbook.write_bytes(b'altered')
    with pytest.raises(AutomationPilotDenied):
        module.review_combined_technical_source_candidate(str(path))
    other = playbook.with_name('alias.yml')
    other.write_bytes(original)
    playbook.unlink()
    playbook.symlink_to(other)
    with pytest.raises(AutomationPilotDenied):
        module.review_combined_technical_source_candidate(str(path))


@pytest.mark.parametrize(
    'changes',
    [
        {'execution_enabled': True},
        {'become': True},
        {'schema_version': True},
        {'coverage': 'full_preflight'},
        {'facts_contract': 'linux.remote_preflight.facts.v9'},
        {'operation': 'linux.remote_preflight.v1'},
    ],
)
def test_manifest_scope_cannot_be_enabled_even_with_modified_blob_fixture(source_fixture, changes):
    path, _ = source_fixture
    body = canonical_statement(module._expected_manifest() | changes)
    (path / module.TECHNICAL_MANIFEST).write_bytes(body)
    module._EXPECTED_BLOBS[module.TECHNICAL_MANIFEST] = _raw_blob(body)
    with pytest.raises(AutomationPilotDenied):
        module.review_combined_technical_source_candidate(str(path))
