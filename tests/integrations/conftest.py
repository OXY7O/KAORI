"""Opt-in committed origin approval fixture for offline Vault provider tests."""

from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
from flask import Flask

from app.extensions.db import db
from app.models.integration import IntegrationOriginApproval


@pytest.fixture
def vault_origin_approval(monkeypatch):
    """Seed exactly one synthetic origin; use the real approval query, never an ENV bypass."""
    monkeypatch.delenv('INTEGRATION_VAULT_ALLOWED_ORIGINS', raising=False)

    @contextmanager
    def approved(origin: str):
        app = Flask(__name__)
        app.config.update(
            TESTING=True,
            SECRET_KEY='test-only',
            WTF_CSRF_ENABLED=False,
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        db.init_app(app)
        with app.app_context():
            table = IntegrationOriginApproval.__table__
            table.create(db.engine)
            try:
                db.session.add(
                    IntegrationOriginApproval(
                        provider_key='vault',
                        origin=origin,
                        approved=True,
                        revision=1,
                        actor_id=1,
                        evidence_reference='synthetic-test-origin-approval',
                        updated_at=datetime.now(UTC),
                    )
                )
                db.session.commit()
                yield app
            finally:
                db.session.remove()
                table.drop(db.engine)

    return approved
