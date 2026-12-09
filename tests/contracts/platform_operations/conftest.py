"""Isolated Archive contract context; preserve the actual storage runtime fence."""

import pytest
from flask import Flask

from app.extensions.db import db


@pytest.fixture
def archive_runtime_context():
    """Exercise real SQLite-local storage locking without any operational database."""
    app = Flask(__name__)
    app.config.update(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
    )
    db.init_app(app)
    with app.app_context():
        yield
