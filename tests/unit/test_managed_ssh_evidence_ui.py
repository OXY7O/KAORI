"""Managed SSH UI includes only the next safe action and no manual token/CLI."""

from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader


@pytest.mark.parametrize(
    'state,label,button',
    [
        ('requestable', 'Ready to Prepare', 'Prepare Evidence'),
        ('preparing', 'Preparing Evidence', 'Check Status'),
        ('ready', 'Evidence Ready', ''),
        ('access_required', 'Access Records Required', ''),
        ('unavailable', 'Preparation Unavailable', 'Check Status'),
        ('held', 'Review Required', 'Check Status'),
    ],
)
def test_modal_content_state_has_one_action_and_no_manual_secret_fields(state, label, button):
    root = Path(__file__).resolve().parents[2] / 'app/templates'
    env = Environment(loader=FileSystemLoader(str(root)), autoescape=True)
    env.globals.update(url_for=lambda *a, **kw: '/prepare-evidence', csrf_token=lambda: 'csrf-fixture')
    env.filters['user_datetime'] = str
    html = env.get_template('infrastructure_automation/_managed_ssh_evidence_content.html').render(
        view={'state': state, 'guard': 'a' * 64, 'count': 6, 'expires_at': 'fixture-time'}, connection_id=2
    )
    assert label in html
    assert ('Prepare Evidence' in html) == (state == 'requestable')
    assert ('Check Status' in html) == (button == 'Check Status')
    assert ('name="guard"' in html) == (state == 'requestable')
    assert ('6/6' in html) == (state == 'ready')
    assert 'private key' not in html.lower() and 'terminal' not in html.lower()
    assert 'credential evidence does not grant access' in html.lower()
