from __future__ import annotations

from flask import current_app, redirect, render_template, request, session, url_for
from flask_wtf.csrf import validate_csrf
from sqlalchemy.exc import SQLAlchemyError
from wtforms.validators import ValidationError

from app.access.authentication.forms import MfaChallengeForm
from app.access.authentication.mfa.policy import MfaPolicyError
from app.access.authentication.mfa.service import (
    MfaVerificationError,
    PendingMfaAdmission,
    PendingMfaWindow,
    begin_mfa_enrollment,
    cancel_mfa_enrollment,
    complete_pending_mfa_login,
    has_owned_pending_setup,
)
from app.access.authentication.results import ExternalCredentialProof
from app.access.authentication.services import rollback_authentication_attempt
from app.access.authentication.session import (
    AuthSessionError,
    clear_authenticated_session,
    establish_authenticated_session,
)
from app.models import User
from app.security.credentials import CredentialEncryptionError

MFA_PENDING_SESSION_KEY = 'kaori_mfa_pending'


def _establish_pending_mfa_session(user: User, admission: PendingMfaAdmission, *, source: str) -> None:
    """Publish only the generation and audit reference returned by the committed transaction."""
    establish_authenticated_session(
        user,
        source=source,
        remember_requested=admission.remember_requested,
        issued_session_version=admission.generation,
        issued_session_reference=admission.session_reference,
    )


def pending_enrollment_response(
    user: User,
    pending: dict,
    form: MfaChallengeForm,
    external_proof: ExternalCredentialProof | None,
):
    """Handle pending enrollment only after the route qualifies the pending authentication."""
    setup_secret = None
    admission: PendingMfaAdmission | None = None
    enrollment_error = None
    if request.method == 'POST':
        pending['attempts'] += 1
        session[MFA_PENDING_SESSION_KEY] = pending
        action = str(request.form.get('mfa_action') or '')
        try:
            validate_csrf(request.form.get('csrf_token'))
            if action == 'begin':
                setup_secret = begin_mfa_enrollment(
                    user,
                    expected_generation=pending['version'],
                    authenticated=False,
                    external_credential_proof=external_proof,
                )
            elif action == 'cancel':
                cancel_mfa_enrollment(
                    user,
                    expected_generation=pending['version'],
                    authenticated=False,
                    external_credential_proof=external_proof,
                )
                session.pop(MFA_PENDING_SESSION_KEY, None)
                return redirect(url_for('auth.login'))
            elif action == 'confirm' and form.validate_on_submit():
                admission = complete_pending_mfa_login(
                    user,
                    str(form.verification_code.data or ''),
                    source=str(pending['source']),
                    window=PendingMfaWindow(
                        expected_generation=pending['version'], expires_at=pending['expires_at']
                    ),
                    enrollment=True,
                    remember_requested=bool(pending.get('remember')),
                    client_ip=request.remote_addr,
                    external_credential_proof=external_proof,
                )
            else:
                raise MfaVerificationError('Invalid enrollment request.')
        except (ValidationError, MfaVerificationError):
            enrollment_error = 'Enrollment could not be verified. Check your code or start again.'
        except (SQLAlchemyError, CredentialEncryptionError, AuthSessionError, MfaPolicyError):
            enrollment_error = 'Authentication is temporarily unavailable.'
        if admission is not None:
            try:
                _establish_pending_mfa_session(user, admission, source=str(pending['source']))
            except (SQLAlchemyError, AuthSessionError):
                clear_authenticated_session()
                return redirect(url_for('auth.login'))
            response = current_app.make_response(
                render_template('access/authentication/mfa_recovery_codes.html', codes=admission.recovery_codes)
            )
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Pragma'] = 'no-cache'
            response.headers['Referrer-Policy'] = 'no-referrer'
            return response
    pending_setup_owned = setup_secret is not None
    if not pending_setup_owned:
        try:
            pending_setup_owned = has_owned_pending_setup(user.id, pending['version'], authenticated=False)
        except SQLAlchemyError:
            rollback_authentication_attempt()
            enrollment_error = 'Authentication is temporarily unavailable.'
    response = current_app.make_response(
        render_template(
            'access/authentication/mfa_enrollment.html',
            form=form,
            setup_secret=setup_secret,
            pending_setup_owned=pending_setup_owned,
            error=enrollment_error,
        )
    )
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response
