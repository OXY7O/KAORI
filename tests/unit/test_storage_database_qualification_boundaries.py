"""Database storage metadata qualification must not hide implementation defects."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.artifact_storage import database_cutover as cutover
from app.artifact_storage.report_operations import ReportStorageOperationsUnavailable


@pytest.mark.parametrize('domain', ('report', 'archive'))
@pytest.mark.parametrize('operation', ('candidate', 'active'))
@pytest.mark.parametrize(
    'fault_type',
    (ValueError, OSError, SQLAlchemyError, ReportStorageOperationsUnavailable, AttributeError),
)
def test_metadata_qualification_classifies_failures(
    monkeypatch: pytest.MonkeyPatch, domain: str, operation: str, fault_type: type[Exception]
) -> None:
    fault = fault_type('synthetic qualification failure')
    lookup = Mock(side_effect=fault)
    row = SimpleNamespace(verified_target_digest='fixture-digest')
    monkeypatch.setattr(
        cutover, 'candidate_qualification_digest' if operation == 'candidate' else '_selected_row', lookup
    )

    def qualify() -> bool:
        if operation == 'candidate':
            return cutover.generation_verified(domain, row)
        return cutover.database_configuration_ready(domain)

    if fault_type is AttributeError:
        with pytest.raises(AttributeError) as raised:
            qualify()
        assert raised.value is fault
    else:
        assert qualify() is False

    if operation == 'candidate':
        lookup.assert_called_once_with(domain, row)
    else:
        lookup.assert_called_once_with(domain)


def test_candidate_verification_still_rejects_mismatched_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    qualification = Mock(return_value='current-digest')
    monkeypatch.setattr(cutover, 'candidate_qualification_digest', qualification)
    row = SimpleNamespace(verified_target_digest='current-digest')
    assert cutover.generation_verified('report', row)
    row.verified_target_digest = 'obsolete-digest'
    assert not cutover.generation_verified('report', row)
