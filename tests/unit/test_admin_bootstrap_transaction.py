"""First-admin transaction boundaries with a local database and simulated fences."""

from asyncio import CancelledError
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from flask import Flask
from sqlalchemy import text

from app.artifact_storage import configuration, runtime_lock
from app.commands import admin
from app.extensions.db import db
from app.models import Role, User


@pytest.mark.parametrize('outcome', ['interrupted', 'committed'])
@pytest.mark.parametrize('protected', [False, True])
def test_first_admin_and_storage_initialization_are_atomic(monkeypatch, outcome, protected):
    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    app.cli.add_command(admin.bootstrap_admin)
    db.init_app(app)
    with app.app_context():
        db.Model.metadata.create_all(bind=db.engine, tables=[Role.__table__, User.__table__])
        session = db.session()
        session.execute(text('CREATE TABLE fixture_storage_selection (domain TEXT PRIMARY KEY)'))
        session.commit()
        monkeypatch.setenv('ADMIN_USERNAME', 'fixture-admin')
        monkeypatch.setenv('ADMIN_EMAIL', 'fixture-admin@example.test')
        monkeypatch.setenv('ADMIN_PASSWORD', 'Synthetic-fixture-not-used-7!')
        args = ['bootstrap-admin']
        if protected:
            monkeypatch.delenv('ADMIN_PASSWORD')
            monkeypatch.setenv('APP_ENV', 'development')
            monkeypatch.setenv('DATABASE_URL_SOURCE', 'protected-file')
            monkeypatch.setenv('KAORI_NATIVE_FRESH_BOOTSTRAP', '1')
            monkeypatch.setattr(admin, '_protected_installer_password', lambda _: 'Synthetic-fixture-not-used-7!')
            args.append('--protected-installer-stdin')
        seed_calls = []
        monkeypatch.setattr(admin, 'seed_default_rbac', lambda **kwargs: seed_calls.append(kwargs))
        # Exercise existing PostgreSQL-only orchestration with local SQLite writes.
        monkeypatch.setattr(
            admin,
            'db',
            SimpleNamespace(engine=SimpleNamespace(dialect=SimpleNamespace(name='postgresql')), session=session),
        )

        interruption = CancelledError('synthetic interruption after staging both selectors')
        at_release = []

        @contextmanager
        def paired_fence():
            try:
                yield
            finally:
                at_release.append(session.in_transaction())

        def stage(*, actor_id):
            assert session.scalar(text('SELECT COUNT(*) FROM users WHERE id = :id'), {'id': actor_id}) == 1
            session.execute(text("INSERT INTO fixture_storage_selection VALUES ('report'), ('archive')"))
            assert session.scalar(text('SELECT COUNT(*) FROM fixture_storage_selection')) == 2
            if outcome == 'interrupted':
                raise interruption

        monkeypatch.setattr(runtime_lock, 'storage_runtime_pair_lock', paired_fence)
        monkeypatch.setattr(configuration, 'stage_fresh_local_storage', stage)
        runner = app.test_cli_runner()
        if outcome == 'interrupted':
            with pytest.raises(CancelledError) as raised:
                runner.invoke(args=args, catch_exceptions=False)
            assert raised.value is interruption
        else:
            result = runner.invoke(args=args, catch_exceptions=False)
            assert result.exit_code == 0
        assert seed_calls == ([{'commit': False}] if protected else [{}])
        assert at_release == [False]
        assert not session.in_transaction()
        expected = int(outcome == 'committed')
        assert session.scalar(text('SELECT COUNT(*) FROM users')) == expected
        assert session.scalar(text('SELECT COUNT(*) FROM fixture_storage_selection')) == expected * 2
