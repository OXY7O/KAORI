"""MFA setup-key errors stay actionable without exposing sensitive details (#3251)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.access.authentication.mfa.service import MfaVerificationError
from app.settings.routes import _mfa_account_error_message


@pytest.mark.parametrize(
    ('reason', 'expected'),
    [
        ('Sign in again before changing MFA.', 'Sign out and sign back in'),
        ('Your current password was not accepted.', 'Verify your password'),
        ('Recent sign-in required before changing MFA.', 'within five minutes'),
        ('Verified provider reauthentication is required.', 'identity provider must verify'),
        ('MFA is already enrolled.', 'recovery section'),
        ('Start MFA enrollment again.', 'Generate a new setup key'),
        ('MFA enrollment expired; start again.', 'Setup key expired'),
        ('Verification code was not accepted.', 'Check your authenticator time'),
    ],
)
def test_mfa_setup_rejection_explains_safe_next_step(reason: str, expected: str) -> None:
    assert expected in _mfa_account_error_message(MfaVerificationError(reason))


def test_unknown_failure_cannot_leak_sensitive_exception_details() -> None:
    secret = 'TOP_SECRET_SAMPLE_DO_NOT_LOG'
    result = _mfa_account_error_message(MfaVerificationError(secret))
    assert secret not in result
    assert 'Verify your session' in result


def test_existing_route_distinguishes_expired_form_and_service_errors() -> None:
    routes = (Path(__file__).resolve().parents[3] / 'app/settings/routes.py').read_text(encoding='utf-8')
    assert "validate_csrf(request.form.get('csrf_token'))" in routes
    assert 'if not login_fresh():' in routes
    assert "if user.auth_source == 'database' else None" in routes
    assert 'user.check_password(password)' not in routes
    assert 'mfa_setup_secret = begin_mfa_enrollment(' in routes
    assert 'expected_generation=generation, current_password=password' in routes
    assert 'except ValidationError:' in routes
    assert 'except MfaVerificationError as exc:' in routes
    rejection = routes.split('except MfaVerificationError as exc:', 1)[1].split(
        'except (CredentialEncryptionError, SQLAlchemyError):', 1
    )[0]
    assert 'message = _mfa_account_error_message(exc)' in rejection
    assert "title = 'MFA request not accepted'" in rejection
    assert "status = 'error'" in routes
    assert 'if committed_audit:' in routes
    assert 'activity_audit_saved=True' in routes
    assert 'notification_deck_visible=False' in routes
    assert 'mfa_toast = create_transient_feedback(status=status, title=title, message=message)' in routes
    assert 'queue_operational_feedback(mfa_toast)' in routes
    assert 'mfa_feedback' not in routes
    assert "response.headers['Cache-Control'] = 'no-store'" in routes


def test_required_mfa_enrollment_and_recovery_responses_are_sensitive() -> None:
    routes = (Path(__file__).resolve().parents[3] / 'app/access/authentication/routes.py').read_text(encoding='utf-8')
    challenge = routes.split('def mfa_challenge():', 1)[1].split('def _session_lifecycle_payload', 1)[0]
    assert "expected_generation=pending['version']" in challenge
    enrollment = (Path(__file__).resolve().parents[3] / 'app/access/authentication/mfa/enrollment_web.py').read_text(
        encoding='utf-8'
    )
    assert 'return pending_enrollment_response(user, pending, form, external_proof)' in challenge
    assert "if decision.gate == MfaGate.ENROLLMENT_REQUIRED:" in challenge
    assert "'access/authentication/mfa_enrollment.html'" in enrollment
    assert "'access/authentication/mfa_recovery_codes.html'" in enrollment
    for header in (
        "response.headers['Cache-Control'] = 'no-store'",
        "response.headers['Pragma'] = 'no-cache'",
        "response.headers['Referrer-Policy'] = 'no-referrer'",
    ):
        assert enrollment.count(header) == 2


def test_required_enrollment_cancellation_does_not_admit_primary_only_login() -> None:
    root = Path(__file__).resolve().parents[3]
    routes = (root / 'app/access/authentication/routes.py').read_text(encoding='utf-8')
    template = (root / 'app/templates/access/authentication/mfa_enrollment.html').read_text(encoding='utf-8')
    enrollment = (root / 'app/access/authentication/mfa/enrollment_web.py').read_text(encoding='utf-8')
    assert 'return pending_enrollment_response(user, pending, form, external_proof)' in routes
    branch = enrollment.split("elif action == 'cancel':", 1)[1].split("elif action == 'confirm'", 1)[0]
    assert "expected_generation=pending['version']" in branch
    assert 'authenticated=False' in branch
    assert 'external_credential_proof=external_proof' in branch
    assert 'session.pop(MFA_PENDING_SESSION_KEY, None)' in branch
    assert "return redirect(url_for('auth.login'))" in branch
    assert 'complete_pending_mfa_login' not in branch
    assert '{% if pending_setup_owned %}' in template
    assert 'name="mfa_action" value="cancel"' in template
