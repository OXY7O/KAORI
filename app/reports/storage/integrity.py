"""Bounded Report registry integrity scan with service-owned reader operations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select

from app.extensions.db import db
from app.models.report import Report
from app.reports.storage.errors import ReportStorageReferenceInvalid, ReportStorageUnavailable


def scan_integrity(
    max_items: int,
    *,
    parse_uri: Callable[[str], tuple[str, str]],
    file_exists: Callable[[str], bool],
    probe_record: Callable[[Report], dict[str, Any]],
) -> dict[str, Any]:
    max_items = max(1, min(int(max_items), 500))
    reference_filter = (Report.file_path.is_not(None), Report.file_path != '')
    total_reference_count = int(db.session.scalar(select(func.count(Report.id)).where(*reference_filter)) or 0)
    checked_reports = (
        db.session.execute(
            select(
                Report,
            )
            .where(*reference_filter)
            .order_by(
                Report.updated_at.desc(),
                Report.id.desc(),
            )
            .limit(
                max_items,
            )
        )
        .scalars()
        .all()
    )

    available_count = 0
    missing_count = 0
    error_count = 0
    backend_counts: dict[str, int] = {
        'local': 0,
        's3': 0,
        'unknown': 0,
    }
    missing_samples: list[dict[str, str]] = []
    error_samples: list[dict[str, str]] = []

    for report in checked_reports:
        stored_path = report.file_path or ''

        backend_name, exists, failure = _check_reference(
            report,
            stored_path,
            parse_uri=parse_uri,
            file_exists=file_exists,
            probe_record=probe_record,
        )
        backend_counts[backend_name] = backend_counts.get(backend_name, 0) + 1

        if failure is not None:
            error_count += 1
            if len(error_samples) < 10:
                error_samples.append(
                    {
                        'report_id': str(report.id),
                        'name': report.name,
                        'file_path': stored_path,
                        'backend': backend_name,
                        'error': failure,
                    }
                )
            continue

        if exists:
            available_count += 1
            continue

        missing_count += 1

        if (
            len(
                missing_samples,
            )
            < 10
        ):
            missing_samples.append(
                {
                    'report_id': str(
                        report.id,
                    ),
                    'name': report.name,
                    'file_path': stored_path,
                    'backend': backend_name,
                }
            )

    checked_count = len(
        checked_reports,
    )

    return {
        'checked_count': checked_count,
        'available_count': available_count,
        'missing_count': missing_count,
        'error_count': error_count,
        'backend_counts': backend_counts,
        'missing_samples': missing_samples,
        'error_samples': error_samples,
        'max_items': max_items,
        'total_reference_count': total_reference_count,
        'is_limited': checked_count < total_reference_count,
        'is_healthy': checked_count > 0
        and checked_count == total_reference_count
        and missing_count == 0
        and error_count == 0,
    }


def _check_reference(
    report: Report,
    stored_path: str,
    *,
    parse_uri: Callable[[str], tuple[str, str]],
    file_exists: Callable[[str], bool],
    probe_record: Callable[[Report], dict[str, Any]],
) -> tuple[str, bool, str | None]:
    invalid_reference = 'Stored report artifact reference is invalid.'
    try:
        backend_name, _ = parse_uri(stored_path)
    except ValueError:
        return 'unknown', False, invalid_reference

    try:
        if report.storage_binding is None:
            return backend_name, file_exists(stored_path), None
        probe = probe_record(report)
        if not probe['reachable']:
            raise ReportStorageUnavailable('Historical report storage is unavailable.')
        return backend_name, bool(probe['exists']), None
    except ReportStorageReferenceInvalid:
        return backend_name, False, invalid_reference
    except ReportStorageUnavailable:
        return backend_name, False, 'Storage backend was unavailable during this integrity check.'
