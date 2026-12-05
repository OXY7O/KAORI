"""Database Report readiness profile and trust boundary (#5800)."""

import hashlib
import json
from unittest.mock import Mock

import pytest
from flask import Flask

from app.reports.storage import service, state

REVISION = 'a' * 32


@pytest.fixture
def app(monkeypatch):
    app = Flask(__name__)
    app.config.update(
        REPORT_STORAGE_BACKEND='s3',
        REPORT_LOCAL_STORAGE_DIR='instance',
        REPORT_S3_CREDENTIAL_SOURCE='database',
        REPORT_S3_DATABASE_REVISION=REVISION,
        REPORT_S3_BUCKET='fixture-reports',
        REPORT_S3_ENDPOINT_URL='https://fixture-s3',
        REPORT_S3_REGION='us-east-1',
        REPORT_S3_PREFIX='reports',
        REPORT_S3_FORCE_PATH_STYLE=False,
        REPORT_S3_CA_BUNDLE='',
    )
    monkeypatch.setenv('REPORT_S3_CREDENTIAL_SOURCE', 'database')
    monkeypatch.setenv('REPORT_S3_DATABASE_REVISION', REVISION)
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    monkeypatch.delenv('KAORI_REPORT_NATIVE_ACTIVE', raising=False)
    return app


def test_database_profile_separates_both_backend_keys(app):
    with app.app_context():
        forward = tuple(state.get_storage_config_fingerprint(name) for name in ('local', 's3'))
        app.config['REPORT_STORAGE_BACKEND'] = 'local'
        retained = tuple(state.get_storage_config_fingerprint(name) for name in ('local', 's3'))
        assert len(set(forward + retained)) == 4
        app.config['REPORT_S3_CREDENTIAL_SOURCE'] = 'env'
        app.config['REPORT_S3_DATABASE_REVISION'] = ''
        assert state.get_storage_config_fingerprint('local') != retained[0]


def test_exact_ca_content_and_missing_file_change_identity(app, tmp_path):
    ca = tmp_path / 'ca.crt'
    app.config['REPORT_S3_CA_BUNDLE'] = str(ca)
    with app.app_context():
        missing = state.get_storage_config_fingerprint('s3')
        ca.write_bytes(b'synthetic-ca-a')
        first = state.get_storage_config_fingerprint('s3')
        ca.write_bytes(b'synthetic-ca-b')
        second = state.get_storage_config_fingerprint('s3')
        ca.write_bytes(b'')
        assert state.get_storage_config_fingerprint('s3') == missing
        assert len({first, second, missing}) == 3
        ca.write_bytes(b'synthetic-ca-a')
        assert state.get_storage_config_fingerprint('s3') == first


def test_legacy_fingerprints_unchanged(app, monkeypatch):
    app.config.update(REPORT_S3_CREDENTIAL_SOURCE='env', REPORT_S3_DATABASE_REVISION='')
    monkeypatch.delenv('REPORT_S3_CREDENTIAL_SOURCE')
    monkeypatch.delenv('REPORT_S3_DATABASE_REVISION')
    with app.app_context():
        expected = hashlib.sha256(
            '\x1f'.join(
                (
                    's3',
                    'fixture-reports',
                    'https://fixture-s3',
                    'us-east-1',
                    'reports',
                    '',
                    '',
                    'False',
                )
            ).encode()
        ).hexdigest()[:16]
        assert state.get_storage_config_fingerprint('s3') == expected
        expected_local = hashlib.sha256(b'local\x1finstance').hexdigest()[:16]
        assert state.get_storage_config_fingerprint('local') == expected_local
        app.config.update(
            REPORT_S3_CREDENTIAL_SOURCE='openbao',
            REPORT_OPENBAO_PROVIDER_ID=1,
            REPORT_OPENBAO_VERSION=2,
            REPORT_OPENBAO_ROLE_ID='synthetic-role',
        )
        monkeypatch.setenv('KAORI_REPORT_NATIVE_ACTIVE', 'true')
        monkeypatch.setenv('KAORI_REPORT_NATIVE_S3_CA', 'synthetic-trust')
        expected_native = hashlib.sha256(
            '\x1f'.join(
                (
                    's3',
                    'fixture-reports',
                    'https://fixture-s3',
                    'us-east-1',
                    'reports',
                    'False',
                    'openbao',
                    '1',
                    '2',
                    'synthetic-role',
                    '',
                    '',
                    'synthetic-trust',
                )
            ).encode()
        ).hexdigest()[:16]
        assert state.get_storage_config_fingerprint('s3') == expected_native


def test_database_source_disagreement_cannot_reuse_qualified_identity(app, monkeypatch):
    with app.app_context():
        before = state.get_storage_config_fingerprint('s3')
        monkeypatch.setenv('REPORT_S3_DATABASE_REVISION', 'b' * 32)
        assert state.get_storage_config_fingerprint('s3') != before


def test_shared_publish_uses_one_identity_and_denies_old_probe(app, monkeypatch):
    redis = Mock()
    monkeypatch.setattr(state, '_redis_client', lambda: redis)
    with app.app_context():
        before = state.get_storage_config_fingerprint('s3')
        status = {'backend': 's3', 'available': True, 'write_available': True}
        result = state.publish_shared_report_storage_status(status, source='direct', expected_fingerprint=before)
        key, raw = redis.set.call_args.args
        assert key.endswith(':' + result['config_fingerprint'])
        assert json.loads(raw)['config_fingerprint'] == before
        redis.reset_mock()
        app.config['REPORT_STORAGE_BACKEND'] = 'local'
        result = state.publish_shared_report_storage_status(status, source='direct', expected_fingerprint=before)
        assert not result['available'] and not result['read_available'] and not result['write_available']
        assert result['state'] == 'misconfigured'
        redis.set.assert_not_called()


def test_shared_reader_rejects_old_payload_under_new_key(app, monkeypatch):
    redis = Mock()
    monkeypatch.setattr(state, '_redis_client', lambda: redis)
    with app.app_context():
        old = state.decorate_storage_readiness({'backend': 's3', 'available': True}, source='direct')
        app.config['REPORT_STORAGE_BACKEND'] = 'local'
        redis.get.return_value = json.dumps(old)
        assert state.get_shared_report_storage_status('s3') is None


def test_request_cache_rejects_old_local_write_profile(app, monkeypatch):
    monkeypatch.setattr(service, 'get_shared_report_storage_status', lambda name: None)
    monkeypatch.setattr(service, '_get_process_cached_storage_status', lambda name: None)
    monkeypatch.setattr(
        service,
        'build_local_storage_health',
        lambda **kw: {
            'root_exists': True,
            'root_writable': False,
        },
    )
    with app.app_context():
        old = state.decorate_storage_readiness({'backend': 'local', 'available': True}, source='direct')
        service._get_storage_status_cache()['local'] = old
        app.config['REPORT_STORAGE_BACKEND'] = 'local'
        status = service.get_report_storage_backend_status('local')
        assert not status['available']
        assert status['config_fingerprint'] != old['config_fingerprint']


def test_strict_invalidation_deletes_only_selected_profile(app, monkeypatch):
    redis = Mock()
    redis.exists.return_value = 0
    monkeypatch.setattr(state, '_redis_client', lambda: redis)
    with app.app_context():
        keys = [state._state_key(name) for name in ('local', 's3')]
        state.invalidate_database_profile_readiness()
        redis.delete.assert_called_once_with(*keys)
        redis.exists.assert_called_once_with(*keys)


@pytest.mark.parametrize('failure', ['absent', 'remaining', 'redis-error', 'changed-source'])
def test_strict_invalidation_denies_unqualified_state(app, monkeypatch, failure):
    from redis.exceptions import RedisError

    redis = Mock()
    redis.exists.return_value = int(failure == 'remaining')
    if failure == 'redis-error':
        redis.delete.side_effect = RedisError('synthetic')
    if failure == 'changed-source':
        monkeypatch.setenv('REPORT_S3_DATABASE_REVISION', 'b' * 32)
    monkeypatch.setattr(state, '_redis_client', lambda: None if failure == 'absent' else redis)
    with app.app_context(), pytest.raises((RuntimeError, ValueError)):
        state.invalidate_database_profile_readiness()


@pytest.mark.parametrize('failure', [None, 'missing', 'old', 'wrong-source', 'not-ready', 'changed-profile'])
def test_strict_publication_requires_exact_fresh_manual_snapshot(app, monkeypatch, failure):
    with app.app_context():
        status = state.decorate_storage_readiness(
            {
                'backend': 's3',
                'state': 'ready',
                'available': True,
                'read_available': True,
                'write_available': True,
            },
            source='manual_verification',
        )
        fingerprint = status['config_fingerprint']
        observed = {**status, 'age_seconds': 1}
        if failure == 'old':
            observed['checked_at'] = '2020-01-01T00:00:00+00:00'
        elif failure == 'wrong-source':
            observed['source'] = 'periodic'
        elif failure == 'not-ready':
            observed['write_available'] = False
        elif failure == 'changed-profile':
            app.config['REPORT_STORAGE_BACKEND'] = 'local'
        monkeypatch.setattr(
            state,
            'get_shared_report_storage_status',
            Mock(
                return_value=None if failure == 'missing' else observed,
            ),
        )
        if failure is None:
            state.require_published_report_storage_status(status, expected_fingerprint=fingerprint)
        else:
            with pytest.raises(RuntimeError):
                state.require_published_report_storage_status(status, expected_fingerprint=fingerprint)


def test_local_strong_readback_preserves_artifact_until_adapter_cleanup(tmp_path):
    from app.artifact_storage.local import LocalArtifactStorage

    class ObservedLocal(LocalArtifactStorage):
        def delete(self, object_key):
            assert self.exists(object_key)
            super().delete(object_key)

    root = tmp_path / 'local'
    result = service.verify_report_storage_backend(ObservedLocal(root), 'local', require_readback=True)
    assert result['verified'] is True and result['readback_verified'] is True
    assert result['cleanup_confirmed'] is True
    assert not list(root.rglob('*.txt'))
