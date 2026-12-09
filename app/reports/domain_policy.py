"""Report domain defaults are code-owned until an authorized policy is saved."""

from __future__ import annotations

from typing import TypedDict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import current_app
from sqlalchemy import text

from app.extensions.db import db
from app.models.report import ReportDomainPolicy


class ReportPolicyView(TypedDict):
    source: str
    revision: int
    schedule_timezone: str
    pdf_classification: str


def get_report_domain_policy() -> ReportPolicyView:
    # Bare Flask helpers have no database, but a configured runtime must
    # propagate schema/database failures rather than fall back silently.
    row = (
        db.session.get(ReportDomainPolicy, 1, populate_existing=True)
        if 'sqlalchemy' in current_app.extensions
        else None
    )
    if row is not None:
        return {
            'source': 'committed',
            'revision': row.revision,
            'schedule_timezone': row.schedule_timezone,
            'pdf_classification': row.pdf_classification,
        }
    return {
        'source': 'default',
        'revision': 0,
        'schedule_timezone': 'Asia/Jakarta',
        'pdf_classification': 'Internal',
    }


def stage_report_domain_policy(
    *,
    expected_revision: int,
    schedule_timezone: str,
    pdf_classification: str,
) -> ReportDomainPolicy:
    timezone = schedule_timezone.strip()
    classification = pdf_classification.strip()
    if (
        not timezone
        or len(timezone) > 128
        or not classification
        or len(classification) > 64
        or not classification.isprintable()
    ):
        raise ValueError('Invalid report domain policy.')
    try:
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError('Use a valid IANA timezone.') from exc
    if db.engine.dialect.name == 'postgresql':
        db.session.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key': 'kaori:report-domain-policy'})
    row = db.session.get(ReportDomainPolicy, 1, with_for_update=True, populate_existing=True)
    if expected_revision != (row.revision if row is not None else 0):
        raise ValueError('Report domain policy revision changed.')
    if row is None:
        row = ReportDomainPolicy(id=1, revision=1, schedule_timezone=timezone, pdf_classification=classification)
        db.session.add(row)
    else:
        row.revision += 1
        row.schedule_timezone = timezone
        row.pdf_classification = classification
    db.session.flush()
    return row
