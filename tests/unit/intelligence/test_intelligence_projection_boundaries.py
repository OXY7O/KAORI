"""Characterize Intelligence presentation and committed source boundaries."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.intelligence.alert_intelligence import recommendation_source_support, route_utils
from app.intelligence.finding_presentation import _catalog_table_summary


def test_catalog_summary_keeps_definition_fallback_and_first_sentence():
    assert _catalog_table_summary(None) == 'Catalog evidence is available in View Rule.'
    assert _catalog_table_summary('A committed source provides evidence. Examples: stale data.') == (
        'A committed source provides evidence.'
    )


@pytest.mark.parametrize(
    'enabled,fresh,expected',
    [
        (False, True, (False, 'source_unavailable')),
        (True, False, (False, 'source_unavailable')),
        (True, True, (True, '')),
    ],
)
def test_registry_collection_posture_requires_enabled_identity_and_fresh_observation(
    monkeypatch, enabled, fresh, expected
):
    cutoff = datetime.now(UTC) - timedelta(hours=24)
    identity = SimpleNamespace(
        integration_type='registry', enabled=enabled, lifecycle_status='active', readiness_status='ready', id=7
    )
    collection = SimpleNamespace(
        status='ready',
        last_committed_at=cutoff + timedelta(seconds=1 if fresh else -1),
    )
    session = Mock()
    session.get.side_effect = [identity, collection]
    monkeypatch.setattr(recommendation_source_support, 'db', SimpleNamespace(session=session))

    assert recommendation_source_support._registry_collection_posture('7', cutoff) == expected


def test_registry_collection_posture_distinguishes_deleted_identity(monkeypatch):
    session = Mock()
    session.get.return_value = None
    monkeypatch.setattr(recommendation_source_support, 'db', SimpleNamespace(session=session))

    assert recommendation_source_support._registry_collection_posture('7', datetime.now(UTC)) == (
        False,
        'source_deleted',
    )


def test_revoked_provider_scope_replaces_stale_htmx_fragment(monkeypatch):
    app = Flask(__name__)
    payload = {
        'provider_case_mode': True,
        'provider_case_status': 'unavailable',
        'domain': 'registry',
        'selected_provider': 'harbor',
        'selected_asset_key': '7',
        'tab': 'active',
    }
    monkeypatch.setattr(route_utils, 'get_alert_intelligence_payload', lambda _args: payload)
    monkeypatch.setattr(route_utils, 'url_for', lambda *_args, **_kwargs: '/intelligence/alerts')
    renderer = Mock()
    monkeypatch.setattr(route_utils, 'render_template', renderer)

    with app.test_request_context(
        '/?tab=active',
        headers={'HX-Request': 'true', 'HX-Target': 'alert-operations-active-records'},
    ):
        response = route_utils.index_response()

    assert response.headers['HX-Redirect'] == '/intelligence/alerts'
    renderer.assert_not_called()
