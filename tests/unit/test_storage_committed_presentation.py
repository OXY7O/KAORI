"""Normal storage presentation uses exact committed state, never legacy probes."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage import database_cutover, local_profile, runtime_lock
from app.artifact_storage.runtime_state import RuntimeSelection
from app.artifact_storage.service import build_active_storage_profile, selected_database_revision
from app.platform_operations.data_lifecycle.retention import storage_presentation


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_committed_local_uses_qualified_root(monkeypatch, tmp_path, domain):
    app = Flask(__name__)
    app.config[f'{domain.upper()}_LOCAL_STORAGE_DIR'] = '/legacy'
    root = tmp_path / domain
    monkeypatch.setattr(
        runtime_lock,
        'runtime_status_selection',
        Mock(
            return_value=RuntimeSelection('committed', 'local', None, 2, 'digest'),
        ),
    )
    monkeypatch.setattr(
        local_profile,
        'require_local_profile',
        Mock(
            return_value=SimpleNamespace(
                root_dir=str(root),
                revision='local-revision',
                verified_digest='digest',
            )
        ),
    )
    with app.app_context():
        profile = build_active_storage_profile(domain)
        assert profile.local_root == root
        assert profile.s3_access_key_id is None
        assert selected_database_revision(domain) == ''


def test_fenced_archive_does_not_probe_or_display_legacy(monkeypatch):
    app = Flask(__name__)
    app.config['ARCHIVE_S3_BUCKET'] = 'legacy'
    monkeypatch.setattr(
        runtime_lock,
        'runtime_status_selection',
        Mock(
            return_value=RuntimeSelection('fenced', 's3', 'old', 3),
        ),
    )
    probe = Mock()
    monkeypatch.setattr(storage_presentation, '_probe_storage_endpoint', probe)
    with app.app_context():
        profile = build_active_storage_profile('archive')
        context = storage_presentation.build_storage_context(profile, None)
        assert context['status_label'] == 'Transition Fenced'
        assert context['bucket'] is None
        assert selected_database_revision('archive') == ''
    probe.assert_not_called()


def test_committed_s3_metadata_is_exact_and_old_binding_is_not_readiness(monkeypatch):
    app = Flask(__name__)
    app.config['ARCHIVE_S3_BUCKET'] = 'legacy'
    monkeypatch.setattr(
        runtime_lock,
        'runtime_status_selection',
        Mock(
            return_value=RuntimeSelection('committed', 's3', 'new', 4, 'digest'),
        ),
    )
    generation = SimpleNamespace(
        revision='new',
        approved_target_digest='digest',
        bucket='active',
        region='us-east-1',
        endpoint_url='https://storage.example.test',
        prefix='archive',
        force_path_style=True,
    )
    monkeypatch.setattr(database_cutover, 'require_custodied_generation', Mock(return_value=generation))
    probe = Mock()
    monkeypatch.setattr(storage_presentation, '_probe_storage_endpoint', probe)
    with app.app_context():
        profile = build_active_storage_profile('archive')
        artifact = SimpleNamespace(
            storage_backend='s3',
            verified_at='previous',
            storage_binding={'domain': 'archive', 'backend': 's3', 'revision': 'old', 'target_digest': 'old'},
            metadata_json={
                'storage_locator': {
                    'profile_name': 'archive',
                    'backend': 's3',
                    's3_bucket': 'active',
                    's3_endpoint_url': generation.endpoint_url,
                    's3_region': generation.region,
                    's3_prefix': generation.prefix,
                    's3_force_path_style': True,
                }
            },
        )
        assert selected_database_revision('archive') == 'new'
        assert profile.s3_bucket == 'active'
        assert profile.s3_access_key_id is None
        assert storage_presentation.build_storage_context(profile, artifact)['status'] == 'configured'
        artifact.storage_binding.update(revision='new', target_digest='digest')
        assert storage_presentation.build_storage_context(profile, artifact)['status'] == 'verified'
    probe.assert_not_called()


def test_mismatched_committed_identity_does_not_fall_back(monkeypatch):
    app = Flask(__name__)
    monkeypatch.setattr(
        runtime_lock,
        'runtime_status_selection',
        Mock(
            return_value=RuntimeSelection('committed', 's3', 'new', 4, 'digest'),
        ),
    )
    monkeypatch.setattr(
        database_cutover,
        'require_custodied_generation',
        Mock(
            return_value=SimpleNamespace(approved_target_digest='different'),
        ),
    )
    with app.app_context(), pytest.raises(ValueError, match='identity differs'):
        build_active_storage_profile('archive')
