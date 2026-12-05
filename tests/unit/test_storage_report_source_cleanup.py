"""Bound source cleanup proof cannot substitute a different report copy."""

import gzip
import json
from types import SimpleNamespace

import pytest

from app.platform_operations.data_lifecycle.retention import report_source_cleanup as cleanup


def _record(record_id=1):
    return {
        'domain': 'generated_report',
        'source': {'model': 'reports', 'record_id': record_id},
        'report': {'file_path': 's3:reports/example.pdf', 'file_size_bytes': 7},
    }


def test_exact_record_set(tmp_path):
    path = tmp_path / 'records.gz'
    with gzip.open(path, 'wt', encoding='utf-8') as stream:
        stream.write(json.dumps(_record()) + '\n')
    assert cleanup._records(path, 1) == {1: _record()}
    with pytest.raises(ValueError):
        cleanup._records(path, 2)


def test_duplicate_record_denied(tmp_path):
    path = tmp_path / 'records.gz'
    with gzip.open(path, 'wt', encoding='utf-8') as stream:
        stream.write((json.dumps(_record()) + '\n') * 2)
    with pytest.raises(ValueError):
        cleanup._records(path, 2)


@pytest.mark.parametrize('change', [{'record_id': 2}, {'size_bytes': 8}, {'metadata': {'original-uri': 'local:other'}}])
def test_archive_copy_must_correlate_exact_report(change):
    item = {'record_id': 1, 'size_bytes': 7, 'metadata': {'original-uri': 's3:reports/example.pdf'}}
    artifact = SimpleNamespace(metadata_json={'supplemental_artifacts': [{**item, **change}]})
    with pytest.raises(ValueError):
        cleanup._supplements(artifact, {1: _record()})


def test_archive_copy_accepted_only_for_matching_record():
    item = {'record_id': 1, 'size_bytes': 7, 'metadata': {'original-uri': 's3:reports/example.pdf'}}
    artifact = SimpleNamespace(metadata_json={'supplemental_artifacts': [item]})
    assert cleanup._supplements(artifact, {1: _record()}) == {1: item}
