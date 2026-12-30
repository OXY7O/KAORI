"""Render the existing Violet Checker renewal status without approval authority."""

from pathlib import Path

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape


def test_pending_console_evidence_status_does_not_claim_approval_or_expand_queue():
    from datetime import UTC, datetime, timedelta

    from app.infrastructure_automation.host_routes import _checker_registry

    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'),
            ]
        ),
        autoescape=select_autoescape(),
    )
    env.globals.update(url_for=lambda view, **kw: '/' + view, csrf_token=lambda: 'fixture')
    env.filters.update(user_datetime=lambda _: 'fixture-time', environment_name=lambda value, **kw: value)
    rows = [
        dict(
            host='node',
            principal='maker',
            assignment_id=8,
            state='trust_only',
            revision=0,
            expires=None,
            trust_revision=2,
            trust_available=True,
            trust_expired=False,
            trust_expires=None,
            renewal_status='awaiting_evidence',
            renewal_expires=datetime.now(UTC) + timedelta(minutes=10),
            approval_ready=False,
            trust_ready=False,
            renewal_ready=False,
        )
    ]
    html = env.get_template('infrastructure_automation/access_checker.html').render(
        connection={'id': 2, 'name': 'Fixture'},
        metadata_rows=[],
        rows=rows,
        fresh=True,
        form={'csrf_token': 'fixture'},
        metadata_registry=_checker_registry([], 'metadata', ('username',), args={}),
        credential_registry=_checker_registry(rows, 'credential', ('host', 'principal', 'state'), args={}),
    )
    assert 'Awaiting Independent Evidence' in html
    assert 'Proof does not authorize access.' in html
    assert 'data-dialog-target="expired-console-renewal-8"' not in html
    assert 'name="operation" value="trust"' not in html
