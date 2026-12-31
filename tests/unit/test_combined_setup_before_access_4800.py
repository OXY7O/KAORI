"""Source setup guidance remains visible before expiring access review."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import remote_combined_setup_status as status
from app.infrastructure_automation import remote_combined_technical_review_ui as ui


@pytest.mark.parametrize('mount_present', [False, True])
def test_missing_target_keeps_setup_visible_for_authorized_local_reviewer(monkeypatch, tmp_path, mount_present):
    directory = tmp_path / 'installed'
    if mount_present:
        directory.mkdir()
    monkeypatch.setattr(status, 'READER', directory)
    monkeypatch.setattr(ui, 'read_native_setup_status', lambda **kw: pytest.fail('No target-bound status read without current access'))
    monkeypatch.setattr(ui.ledger, '_transaction', lambda: True)
    monkeypatch.setattr(ui, '_discover', lambda cid: None)
    monkeypatch.setattr(ui.ledger, '_eligible_maker', lambda actor: actor == 10)
    monkeypatch.setattr(ui, '_target', lambda *args: None)
    args = dict(source=object(), connection_id=2, viewer_id=10, now=datetime.now(UTC))
    baseline = ui.review_combined_request(**args)
    display = ui.review_combined_request(**args, include_setup=True)
    assert baseline.source_setup is None
    assert display.state == baseline.state == 'unavailable'
    assert display.guard is None and not display.may_request and not display.may_acknowledge
    assert display.execution_authorized is False
    assert display.source_setup.state == 'pre_access_unverified'
    assert display.source_setup.registered_count is None
    assert display.source_setup.remaining == ()


def test_missing_target_does_not_expose_setup_to_outsider(monkeypatch, tmp_path):
    monkeypatch.setattr(status, 'READER', tmp_path / 'absent')
    monkeypatch.setattr(ui.ledger, '_transaction', lambda: True)
    monkeypatch.setattr(ui, '_discover', lambda cid: object())
    monkeypatch.setattr(ui.ledger, '_historical', lambda *args: SimpleNamespace(actor_id=10))
    monkeypatch.setattr(ui.ledger, '_eligible_maker', lambda actor: actor == 10)
    monkeypatch.setattr(ui.ledger, '_eligible_checker', lambda actor: actor == 11)
    monkeypatch.setattr(ui, '_target', lambda *args: None)
    args = dict(source=object(), connection_id=2, now=datetime.now(UTC), include_setup=True)
    assert ui.review_combined_request(**args, viewer_id=80).source_setup is None
    checker = ui.review_combined_request(**args, viewer_id=11)
    assert checker.source_setup.state == 'pre_access_unverified'
    assert not checker.may_acknowledge and checker.guard is None
