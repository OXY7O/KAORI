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
    monkeypatch.setattr(
        ui, 'read_native_setup_status', lambda **kw: pytest.fail('No target-bound status read without current access')
    )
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


def test_pre_access_projection_uses_locked_exact_connection_without_grant(monkeypatch):
    from app.infrastructure_automation.remote_combined_technical_source import (
        TECHNICAL_CANDIDATE_SHA,
        CombinedTechnicalSourceReview,
        combined_technical_source_fingerprint,
        combined_technical_source_policy_blobs,
    )

    profile, policy = combined_technical_source_policy_blobs()
    source = CombinedTechnicalSourceReview(
        TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
    )
    connection = SimpleNamespace(
        id=2,
        environment='development',
        enabled=False,
        integration_type='configuration_automation',
        provider_key='ansible',
        lifecycle_status='active',
        readiness_status='validation_required',
        metadata_json={
            'execution_enabled': False,
            'mutation_authorized': False,
            'execution_environment_digest': 'sha256:' + 'a' * 64,
        },
    )
    monkeypatch.setattr(ui.ledger, '_transaction', lambda: True)
    monkeypatch.setattr(ui, '_discover', lambda cid: None)
    monkeypatch.setattr(ui.ledger, '_eligible_maker', lambda actor: actor == 10)
    monkeypatch.setattr(ui, '_target', lambda *args: None)
    calls = []

    def read_connection(model, cid, **kw):
        assert cid == 2 and kw == {'populate_existing': True, 'with_for_update': True}
        return connection

    from flask import Flask

    from app.extensions.db import db

    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)

    def read_status(**kw):
        calls.append(kw)
        return status.NativeSetupPosture('pre_access_recorded', 'Setup Incomplete', 'attention', 'Access pending.', 1)

    monkeypatch.setattr(
        'app.infrastructure_automation.remote_combined_setup_pre_access.read_pre_access_setup_status', read_status
    )
    with app.app_context():
        monkeypatch.setattr(db.session, 'get', read_connection)
        args = dict(source=source, connection_id=2, viewer_id=10, now=datetime.now(UTC))
        assert ui.review_combined_request(**args).source_setup is None and not calls
        displayed = ui.review_combined_request(**args, include_setup=True)
        assert displayed.source_setup.registered_count == 1
        assert displayed.guard is None and not displayed.may_request and not displayed.may_acknowledge
        assert len(calls) == 1 and calls[0]['ee_digest'] == connection.metadata_json['execution_environment_digest']
        connection.enabled = True
        assert ui.review_combined_request(**args, include_setup=True).source_setup.registered_count is None
        assert len(calls) == 1
