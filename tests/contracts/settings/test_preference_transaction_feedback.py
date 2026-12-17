from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.settings.general import actions


@pytest.mark.parametrize(
    ('preference', 'failure_point', 'is_htmx'),
    [
        ('timezone', 'refresh', True),
        ('timezone', 'commit', False),
        ('regional', 'commit', True),
        ('regional', 'commit', False),
        ('timezone', None, True),
        ('regional', None, False),
    ],
)
def test_preference_transaction_controls_save_feedback(monkeypatch, preference, failure_point, is_htmx):
    session = Mock()
    if failure_point:
        getattr(session, failure_point).side_effect = SQLAlchemyError('Synthetic write failure')
    monkeypatch.setattr(actions, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(actions, 'current_app', SimpleNamespace(logger=Mock()), raising=False)
    monkeypatch.setattr(actions, 'url_for', lambda endpoint, tab: '/settings/general?tab=' + tab)
    transient = Mock(return_value={'status': 'error'})
    audit = Mock(return_value={'status': 'success'})
    monkeypatch.setattr(actions, 'create_transient_feedback', transient)
    monkeypatch.setattr(actions, 'record_operational_activity', audit)
    user = SimpleNamespace(id=1, timezone_mode='manual', timezone='UTC')
    if preference == 'timezone':
        form = SimpleNamespace(
            validate_on_submit=lambda: True,
            timezone_mode=SimpleNamespace(data='manual'),
            timezone=SimpleNamespace(data='Asia/Jakarta'),
        )
        save = actions.save_timezone_preference
    else:
        form = SimpleNamespace(
            validate_on_submit=lambda: True,
            locale=SimpleNamespace(data='id-ID'),
            date_format=SimpleNamespace(data='year_month_day'),
            time_format=SimpleNamespace(data='24h'),
        )
        save = actions.save_regional_format_preference

    result = save(user=user, form=form, is_htmx=is_htmx)

    if failure_point:
        assert not result.saved
        assert not result.notification_changed
        assert result.feedback == {'status': 'error'}
        session.rollback.assert_called_once_with()
        audit.assert_not_called()
        assert transient.call_args.kwargs['queue_feedback'] is not is_htmx
    else:
        assert result.saved
        assert result.feedback == {'status': 'success'}
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        transient.assert_not_called()
        assert audit.call_args.kwargs['status'] == 'success'
