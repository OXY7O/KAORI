from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from werkzeug.datastructures import MultiDict

from app.reports.generate import service


@pytest.fixture
def deterministic_report_form(monkeypatch):
    monkeypatch.setattr(service, 'normalize_report_type', lambda value: value)
    monkeypatch.setattr(service, '_get_report_type_context', lambda value: {'family': 'analytics'})
    monkeypatch.setattr(service, '_get_default_sections', lambda value: ['summary'])
    monkeypatch.setattr(service, '_get_allowed_sections_for_report_type', lambda value: ['summary'])
    monkeypatch.setattr(service, '_get_default_period', lambda value: '30d')
    monkeypatch.setattr(service, 'get_report_primary_output_format', lambda value: 'pdf')


@pytest.mark.parametrize(
    ('submitted', 'expected'), [(' cluster-1 ', 'cluster-1'), ('   ', ''), ('cluster-1', 'cluster-1')]
)
def test_report_builder_reads_the_canonical_cluster_id(deterministic_report_form, submitted, expected):
    state = service.get_form_state_from_form(MultiDict({'report_type': 'example', 'cluster_id': submitted}))
    assert state['cluster_id'] == expected


def test_report_uses_the_same_cluster_id_for_validation_and_persistence(monkeypatch, deterministic_report_form):
    validator = Mock(return_value=[])
    session = Mock()
    session.get.return_value = SimpleNamespace(name='Example Cluster')
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(service, 'Report', SimpleNamespace)
    monkeypatch.setattr(service, 'validate_form_state', validator)
    monkeypatch.setattr(service, 'get_report_storage_backend_status', lambda: {'write_available': True})
    monkeypatch.setattr(
        service,
        'get_report_type_spec',
        lambda value: SimpleNamespace(
            requires_cluster=True,
            domain='kubernetes',
            source_kind='kubernetes',
            scope_asset_type=service.KUBERNETES_CLUSTER_ASSET_TYPE,
        ),
    )
    success, errors, report = service.create_report_request(
        MultiDict({'report_type': 'example', 'cluster_id': ' cluster-1 ', 'name': 'Example Report'}),
        None,
    )

    assert success
    assert not errors
    assert validator.call_args.args[0]['cluster_id'] == 'cluster-1'
    assert report.cluster_id == report.scope_asset_id == 'cluster-1'
    assert report.scope_asset_label_snapshot == 'Example Cluster'
    session.get.assert_called_once_with(service.Cluster, 'cluster-1')
    session.add.assert_called_once_with(report)
    session.commit.assert_called_once_with()
