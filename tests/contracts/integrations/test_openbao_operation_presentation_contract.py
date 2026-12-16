import re
from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

TEMPLATES = Path(__file__).resolve().parents[3] / 'app' / 'templates'


@pytest.fixture
def detail_template():
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(TEMPLATES),
            ]
        ),
        autoescape=True,
    )
    env.globals.update(
        url_for=lambda endpoint, **kwargs: f'/{kwargs.get("operation", endpoint)}', csrf_token=lambda: 'fixture'
    )
    env.filters['user_datetime'] = str
    return env.get_template('integrations/secrets_management/openbao/detail.html')


def render(detail_template, *, validate=False, refresh=False, health='degraded', readiness='validation_required'):
    return detail_template.render(
        row={
            'id': 1,
            'name': 'Local fixture',
            'enabled': True,
            'ownership': 'internal',
            'integration_instance': {'health_status': health, 'readiness_status': readiness},
        },
        active={'full_validation': validate, 'runtime_refresh': refresh},
        history=[],
        inventory={'status': 'not_collected', 'observed_count': None},
    )


@pytest.mark.parametrize(
    ('health', 'readiness', 'health_label', 'readiness_label'),
    [
        ('degraded', 'validation_required', 'Degraded', 'Validation Required'),
        (None, None, 'Unknown', 'Validation Required'),
    ],
)
def test_committed_posture_is_human_readable(detail_template, health, readiness, health_label, readiness_label):
    html = render(detail_template, health=health, readiness=readiness)
    for field, label in [('Health', health_label), ('Readiness', readiness_label)]:
        assert re.search(rf'>{field}</dt>\s*<dd[^>]*>\s*{label}\s*</dd>', html)


@pytest.mark.parametrize(('validate', 'refresh'), [(False, False), (True, False), (False, True), (True, True)])
def test_status_announces_only_committed_active_operations(detail_template, validate, refresh):
    html = render(detail_template, validate=validate, refresh=refresh)
    region = re.search(r'role="status"[^>]*>(.*?)</p>', html, re.S)
    assert bool(region) == (validate or refresh)
    if region:
        assert ('Full Validation in progress.' in region[1]) == validate
        assert ('Runtime Refresh in progress.' in region[1]) == refresh
    for operation in ('validate', 'refresh'):
        button = re.search(rf'action="/{operation}">.*?<button([^>]*)>', html, re.S)[1]
        assert ('disabled' in button.split()) == (validate or refresh)
