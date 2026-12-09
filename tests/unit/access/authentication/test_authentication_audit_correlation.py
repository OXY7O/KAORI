from types import SimpleNamespace
from typing import cast

import pytest
from flask import Flask, session

from app.access.authentication.audit import _resolve_audit_session_reference
from app.models.user import User

_REFERENCE = 'a' * 32
_NEW_REFERENCE = 'b' * 32


def test_failed_attempt_never_inherits_existing_session_reference() -> None:
    app = Flask(__name__)
    app.secret_key = 'synthetic-test-key'
    with app.test_request_context('/login'):
        session['auth_session_ref'] = _REFERENCE
        assert (
            _resolve_audit_session_reference(
                authenticated_actor=None,
                issued_session_reference=None,
                commit=True,
                action='login',
                success=False,
            )
            is None
        )


def test_committed_admission_uses_issued_reference_not_previous_session() -> None:
    app = Flask(__name__)
    app.secret_key = 'synthetic-test-key'
    actor = cast(User, SimpleNamespace(id=1))
    with app.test_request_context('/login'):
        session['auth_session_ref'] = _REFERENCE
        assert (
            _resolve_audit_session_reference(
                authenticated_actor=actor,
                issued_session_reference=_NEW_REFERENCE,
                commit=False,
                action='login',
                success=True,
            )
            == _NEW_REFERENCE
        )


@pytest.mark.parametrize('violation', ['commit', 'logout', 'failed', 'anonymous', 'invalid_reference'])
def test_issued_reference_requires_staged_successful_login(violation: str) -> None:
    app = Flask(__name__)
    app.secret_key = 'synthetic-test-key'
    actor = cast(User, SimpleNamespace(id=1))
    with (
        app.test_request_context('/login'),
        pytest.raises(ValueError, match='Invalid staged authentication correlation'),
    ):
        _resolve_audit_session_reference(
            authenticated_actor=None if violation == 'anonymous' else actor,
            issued_session_reference='invalid' if violation == 'invalid_reference' else _NEW_REFERENCE,
            commit=violation == 'commit',
            action='logout' if violation == 'logout' else 'login',
            success=violation != 'failed',
        )
