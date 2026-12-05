"""Built-in Report defaults, exact committed revision, and no ENV authority."""

import pytest
from flask import Flask

from app.extensions.db import db
from app.models.report import ReportDomainPolicy
from app.reports.domain_policy import get_report_domain_policy, stage_report_domain_policy
from app.reports.schedules.support import get_default_timezone


@pytest.fixture
def policy_app():
    app = Flask(__name__)
    app.config.update(
        SQLALCHEMY_DATABASE_URI='sqlite://',
        REPORT_SCHEDULE_TIMEZONE='Asia/Jakarta',
        REPORT_PDF_CLASSIFICATION='Internal',
    )
    db.init_app(app)
    with app.app_context():
        ReportDomainPolicy.__table__.create(db.engine)
        yield app
        db.session.remove()
        ReportDomainPolicy.__table__.drop(db.engine)


def test_default_and_committed_policy_ignore_environment(policy_app, monkeypatch):
    monkeypatch.setenv('REPORT_SCHEDULE_TIMEZONE', 'UTC')
    monkeypatch.setenv('REPORT_PDF_CLASSIFICATION', 'Changed')
    policy_app.config.update(REPORT_SCHEDULE_TIMEZONE='UTC', REPORT_PDF_CLASSIFICATION='Changed')
    assert get_report_domain_policy() == {
        'source': 'default',
        'revision': 0,
        'schedule_timezone': 'Asia/Jakarta',
        'pdf_classification': 'Internal',
    }
    row = stage_report_domain_policy(
        expected_revision=0,
        schedule_timezone='Europe/London',
        pdf_classification='Restricted',
    )
    assert row.revision == 1
    db.session.commit()
    db.session.remove()
    policy_app.config.update(REPORT_SCHEDULE_TIMEZONE='UTC', REPORT_PDF_CLASSIFICATION='Changed')
    assert get_default_timezone() == 'Europe/London'
    assert get_report_domain_policy()['pdf_classification'] == 'Restricted'
    assert get_report_domain_policy()['source'] == 'committed'


def test_stale_save_cannot_replace_policy(policy_app):
    stage_report_domain_policy(expected_revision=0, schedule_timezone='UTC', pdf_classification='Internal')
    db.session.commit()
    with pytest.raises(ValueError, match='revision changed'):
        stage_report_domain_policy(expected_revision=0, schedule_timezone='Asia/Jakarta', pdf_classification='Public')
    db.session.rollback()
    assert get_report_domain_policy()['schedule_timezone'] == 'UTC'


@pytest.mark.parametrize('timezone,classification', [('Invalid/Zone', 'Internal'), ('UTC', ''), ('UTC', 'a' * 65)])
def test_invalid_policy_does_not_persist(policy_app, timezone, classification):
    with pytest.raises(ValueError):
        stage_report_domain_policy(expected_revision=0, schedule_timezone=timezone, pdf_classification=classification)
    assert get_report_domain_policy()['revision'] == 0


def test_rollback_keeps_builtin_defaults(policy_app):
    stage_report_domain_policy(expected_revision=0, schedule_timezone='UTC', pdf_classification='Restricted')
    db.session.rollback()
    assert get_report_domain_policy()['source'] == 'default'
