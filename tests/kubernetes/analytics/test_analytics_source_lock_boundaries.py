"""Provider-lock identity resolution preserves expected dependency fallback."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from sqlalchemy.exc import SQLAlchemyError

from app.kubernetes.analytics.materialization import source_lock


@pytest.mark.parametrize(
    ('dataset_key', 'resolver', 'fallback'),
    [
        ('analytics.storage', 'resolve_metrics_sources', 'analytics-source:metrics_source:fixture-cluster'),
        ('analytics.alerts', 'resolve_alertmanager_sources', 'analytics-source:alert:fixture-cluster'),
    ],
)
def test_database_failure_retains_cluster_lock(monkeypatch, dataset_key, resolver, fallback):
    monkeypatch.setattr(source_lock, resolver, Mock(side_effect=SQLAlchemyError('fixture database failure')))
    with Flask(__name__).app_context():
        names = source_lock._provider_lock_names(
            dataset_key=dataset_key,
            cluster_id='fixture-cluster',
            parameters=None,
        )
    assert names == (fallback,)


@pytest.mark.parametrize(
    ('dataset_key', 'resolver'),
    [
        ('analytics.storage', 'resolve_metrics_sources'),
        ('analytics.alerts', 'resolve_alertmanager_sources'),
    ],
)
def test_unexpected_resolver_failure_reaches_worker(monkeypatch, dataset_key, resolver):
    monkeypatch.setattr(source_lock, resolver, Mock(side_effect=LookupError('fixture defect')))
    with Flask(__name__).app_context(), pytest.raises(LookupError, match='fixture defect'):
        source_lock._provider_lock_names(
            dataset_key=dataset_key,
            cluster_id='fixture-cluster',
            parameters=None,
        )


def test_no_eligible_metrics_source_retains_cluster_lock(monkeypatch):
    monkeypatch.setattr(source_lock, 'resolve_metrics_sources', Mock(return_value=SimpleNamespace(selected=None)))
    names = source_lock._provider_lock_names(
        dataset_key='analytics.storage',
        cluster_id='fixture-cluster',
        parameters=None,
    )
    assert names == ('analytics-source:metrics_source:fixture-cluster',)


def test_alert_provider_locks_are_sorted(monkeypatch):
    monkeypatch.setattr(
        source_lock,
        'resolve_alertmanager_sources',
        Mock(return_value=SimpleNamespace(selected=SimpleNamespace(instance=SimpleNamespace(id=17)))),
    )
    monkeypatch.setattr(
        source_lock,
        'resolve_metrics_sources',
        Mock(return_value=SimpleNamespace(selected=SimpleNamespace(instance=SimpleNamespace(id=3)))),
    )
    names = source_lock._provider_lock_names(
        dataset_key='analytics.alerts',
        cluster_id='fixture-cluster',
        parameters={'source': 'auto'},
    )
    assert names == ('analytics-source:alertmanager:17', 'analytics-source:metrics_source:3')


def test_second_resolver_database_failure_preserves_first_provider_lock(monkeypatch):
    monkeypatch.setattr(
        source_lock,
        'resolve_alertmanager_sources',
        Mock(return_value=SimpleNamespace(selected=SimpleNamespace(instance=SimpleNamespace(id=17)))),
    )
    monkeypatch.setattr(
        source_lock,
        'resolve_metrics_sources',
        Mock(side_effect=SQLAlchemyError('fixture database failure')),
    )
    with Flask(__name__).app_context():
        names = source_lock._provider_lock_names(
            dataset_key='analytics.alerts',
            cluster_id='fixture-cluster',
            parameters={'source': 'auto'},
        )
    assert names == ('analytics-source:alertmanager:17',)
