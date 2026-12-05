"""Retained-reader content qualification cannot silently admit a new target."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import database_cutover as cutover
from app.artifact_storage import retained_readers as readers


def _row():
    return SimpleNamespace(
        revision='a' * 32,
        endpoint_url='https://storage.example.invalid',
        bucket='report-bucket',
        region='us-east-1',
        prefix='reports',
        force_path_style=True,
        approved_target_digest='approved',
        verified_target_digest='approved',
    )


@pytest.mark.parametrize('field', ['approved_target_digest', 'verified_target_digest'])
def test_unqualified_generation_never_loads_credentials(monkeypatch, field):
    row = _row()
    setattr(row, field, None)
    load = Mock(return_value=row)
    monkeypatch.setattr(cutover, '_row', load)
    monkeypatch.setattr(cutover, 'candidate_qualification_digest', lambda *_: 'approved')
    with pytest.raises(ValueError):
        cutover.require_verified_committed_generation('report', row.revision, secrets=True)
    load.assert_called_once_with('report', row.revision)


@pytest.mark.parametrize('key', ['foreign/file', 'reports/../file', 'reports//file', '/reports/file', 'reports/./file'])
def test_out_of_scope_object_denied(key):
    with pytest.raises(ValueError):
        readers._key(key, 'reports')


@pytest.mark.parametrize(
    'change', [{'s3_bucket': 'foreign'}, {'s3_force_path_style': 1}, {'s3_endpoint_url': 'https://foreign.invalid'}]
)
def test_archive_locator_must_match_exact_typed_target(change):
    expected = readers._locator(_row(), 'archive')
    with pytest.raises(ValueError):
        readers._match_locator({**expected, **change}, expected)


@pytest.mark.parametrize('candidate_content', [b'old content', b'new content'])
def test_report_continuity_requires_actual_content(monkeypatch, candidate_content):
    row = _row()
    inventory = [{'id': 1, 'updated_at': 'old', 'status': 'ready', 'key': 'reports/file', 'size': 11}]
    monkeypatch.setattr(readers, 'require_verified_committed_generation', lambda *_: row)
    monkeypatch.setattr(readers, '_report_inventory', lambda *_: inventory)

    def backend(content, root):
        root.mkdir()
        reader = Mock()
        reader.stat.return_value.size_bytes = 11

        def download(_):
            path = root / 'object'
            path.write_bytes(content)
            return path

        reader.build_download_path.side_effect = download
        return reader

    @contextmanager
    def candidate(_domain, _revision, root):
        yield backend(candidate_content, root / 'candidate')

    monkeypatch.setattr(readers, '_candidate_reader', candidate)
    monkeypatch.setattr(readers, '_legacy_report_reader', lambda _row, root: backend(b'old content', root / 'legacy'))
    if candidate_content == b'old content':
        proof = readers.qualify_retained_s3_references('report', row.revision)
        assert proof['verified_objects'] == 1 and proof['qualification_only'] is True
    else:
        with pytest.raises(ValueError):
            readers.qualify_retained_s3_references('report', row.revision)


def test_estate_change_rejected_even_without_references(monkeypatch):
    row = _row()
    monkeypatch.setattr(readers, 'require_verified_committed_generation', lambda *_: row)
    monkeypatch.setattr(readers, '_report_inventory', Mock(side_effect=[[], [{'id': 2}]]))
    with pytest.raises(ValueError):
        readers.qualify_retained_s3_references('report', row.revision)
