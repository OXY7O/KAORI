"""Metadata-only initial Report S3 compatibility preflight (#5778)."""

import pytest

from app.reports.storage.database_candidate import initial_activation_posture


@pytest.mark.parametrize(
    'backend,total,local,s3,expected',
    [
        ('local', 0, 0, 0, 'local_estate_only'),
        ('local', 7, 7, 0, 'local_estate_only'),
        ('local', 7, 6, 1, 'historical_review_required'),
        ('local', 7, 6, 0, 'historical_review_required'),
        ('local', 7, 4, 2, 'historical_review_required'),
        ('s3', 0, 0, 0, 'transition_review_required'),
        ('unsupported', 0, 0, 0, 'transition_review_required'),
        (None, 0, 0, 0, 'transition_review_required'),
    ],
)
def test_initial_activation_classifies_retained_references(backend, total, local, s3, expected):
    result = initial_activation_posture(
        backend, {'reports_with_files': total, 'local_reports': local, 's3_reports': s3}
    )
    assert result == {
        'state': expected,
        'local_reports': local,
        's3_reports': s3,
        'unclassified_reports': total - local - s3,
    }


@pytest.mark.parametrize(
    'summary',
    [
        None,
        {},
        {'reports_with_files': 0, 'local_reports': 0},
        {'reports_with_files': 1, 'local_reports': 1, 's3_reports': 1},
        {'reports_with_files': -1, 'local_reports': 0, 's3_reports': 0},
        {'reports_with_files': 0, 'local_reports': False, 's3_reports': 0},
        {'reports_with_files': '0', 'local_reports': 0, 's3_reports': 0},
        {'reports_with_files': 0, 'local_reports': 0, 's3_reports': -1},
    ],
)
def test_unknown_inventory_never_qualifies_as_empty(summary):
    assert initial_activation_posture('local', summary) == {'state': 'unknown'}
