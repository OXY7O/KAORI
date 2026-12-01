"""Independent Archive candidate configuration boundaries (#5609)."""

from flask import Flask

from app.models.archive import ArchiveStorageCandidate
from app.platform_operations.data_lifecycle.storage_candidate import _approved_target
from app.security.credentials import EncryptedText


def test_no_report_default_or_shared_target(monkeypatch) -> None:
    app = Flask(__name__)
    app.config.update(REPORT_S3_ENDPOINT_URL='https://s3.example.invalid', REPORT_S3_BUCKET='reports')
    monkeypatch.delenv('ARCHIVE_S3_ENDPOINT_URL', raising=False)
    monkeypatch.delenv('ARCHIVE_S3_BUCKET', raising=False)
    with app.app_context():
        assert not _approved_target('https://s3.example.invalid', 'reports')
        monkeypatch.setenv('ARCHIVE_S3_ENDPOINT_URL', 'https://s3.example.invalid')
        monkeypatch.setenv('ARCHIVE_S3_BUCKET', 'reports')
        assert not _approved_target('https://s3.example.invalid', 'reports')
        monkeypatch.setenv('ARCHIVE_S3_BUCKET', 'archives')
        assert not _approved_target('https://s3.example.invalid', 'archives')
        app.config.update(ARCHIVE_S3_ENDPOINT_URL='https://s3.example.invalid', ARCHIVE_S3_BUCKET='archives')
        assert _approved_target('https://s3.example.invalid', 'archives')
        assert not _approved_target('https://other.example.invalid', 'archives')


def test_archive_pair_uses_existing_encryption() -> None:
    for field in ('access_key_id', 'secret_access_key'):
        assert isinstance(ArchiveStorageCandidate.__table__.c[field].type, EncryptedText)


def test_candidate_form_is_write_only_and_shared() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    shared = (root / 'app/templates/components/storage_candidate_form.html').read_text()
    assert 'type="password" name="access_key_id"' in shared
    assert 'type="password" name="secret_access_key"' in shared
    assert 'database_candidate.access_key_id' not in shared
    assert 'database_candidate.secret_access_key' not in shared
    for relative in (
        'app/templates/reports/storage/_database_candidate.html',
        'app/templates/platform_operations/data_lifecycle/partials/_storage_candidate.html',
    ):
        assert 'components/storage_candidate_form.html' in (root / relative).read_text()
