"""Local authenticated internal OpenBao issuer preparation; no provider mutation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from flask import abort, make_response, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_fresh
from flask_wtf import FlaskForm
from wtforms import HiddenField, IntegerField, PasswordField, StringField
from wtforms.validators import AnyOf, InputRequired, Length, NumberRange, Optional, Regexp

from app.access.authentication.mfa.service import has_recent_kaori_admission
from app.access.scoped_grants import ScopedGrantRejected, ScopeGrantValidity
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.models.user import User
from app.secrets_pki.issuer_authority import resolve_deployment_reference
from app.secrets_pki.issuer_grants import IssuerGrantIntent, approve_issuer_grant, request_issuer_grant
from app.secrets_pki.issuer_lifecycle import (
    IssuerApprovalIntent,
    IssuerEnrollmentIntent,
    IssuerLifecycleDenied,
    approve_issuer_enrollment,
    begin_issuer_transaction,
    request_issuer_enrollment,
    require_local_issuer_preparation,
    revoke_issuer_enrollment,
    rollback_issuer_transaction,
)
from app.secrets_pki.issuer_preparation import (
    _ADMIN,
    _APPROVE,
    _REQUEST,
    _REVOKE,
    IssuerPreparationConflict,
    IssuerPreparationUnavailable,
    project_issuer_preparation,
)


class IssuerPreparationForm(FlaskForm):
    deployment_ref = HiddenField(validators=[InputRequired(), Regexp(r'[a-f0-9]{64}\Z')])
    operation = HiddenField(
        validators=[
            InputRequired(),
            AnyOf(('grant_owner', 'grant_checker', 'grant_revoker', 'grant_approve', 'enroll', 'approve', 'revoke')),
        ]
    )
    policy_id = HiddenField(validators=[Optional(), Regexp(r'[a-f0-9-]{36}\Z')])
    revision = IntegerField(validators=[Optional(), NumberRange(min=0)])
    challenge = HiddenField(validators=[Optional(), Regexp(r'[a-f0-9]{64}\Z')])
    inspection_token = PasswordField(validators=[Optional(), Length(max=4096)])
    signature = StringField(validators=[Optional(), Length(max=512)])


def local_issuer_workflow_available() -> bool:
    return local_security_review_enabled() and (
        all(current_user.has_permission(key) for key in _ADMIN)
        or any(current_user.has_permission(key) for key in (_REQUEST, _APPROVE, _REVOKE))
    )


def _page(*, deployment_ref: str = '', projection: dict[str, Any] | None = None, message: str = ''):
    response = make_response(
        render_template(
            'secrets_pki/issuer_preparation.html',
            form=IssuerPreparationForm(),
            deployment_ref=deployment_ref,
            projection=projection,
            message=message,
            fresh=login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)),
            secure=request.is_secure,
        )
    )
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


def _validate_issuer_submission(operation: str | None, form: IssuerPreparationForm, projection: dict) -> None:
    if not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)):
        abort(403)
    if operation in ('enroll', 'approve') and not request.is_secure:
        abort(403)
    # Current user and signed authority, never submitted subject IDs.
    if operation in ('grant_owner', 'grant_checker', 'grant_revoker', 'grant_approve') and not projection['admin']:
        abort(403)
    if operation == 'enroll' and not projection['owner']:
        abort(403)
    if operation == 'approve' and not projection['checker']:
        abort(403)
    if operation == 'revoke' and not projection['revoker']:
        abort(403)
    _validate_issuer_revision(operation, form, projection)


def _validate_issuer_revision(operation: str | None, form: IssuerPreparationForm, projection: dict) -> None:
    if operation in ('enroll', 'approve') and not form.inspection_token.data:
        abort(400)
    if operation == 'approve' and not form.signature.data:
        abort(400)
    if operation == 'grant_approve' and not any(
        row['id'] == form.policy_id.data and row['revision'] == form.revision.data and row['approve']
        for row in projection['grants']
    ):
        abort(409)
    if operation in ('enroll', 'approve', 'revoke') and (
        form.revision.data is None or form.revision.data != projection['revision']
    ):
        abort(409)
    if operation == 'enroll' and projection['state'] not in ('not_recorded', 'revoked'):
        abort(409)
    if operation == 'revoke' and projection['state'] not in ('draft', 'active'):
        abort(409)
    challenge = projection['challenge']
    if operation == 'approve' and (challenge is None or form.challenge.data != challenge['digest']):
        abort(409)


def issuer_preparation_response() -> ResponseReturnValue:
    if not local_issuer_workflow_available():
        abort(404)
    actor_id = int(current_user.id)
    form = IssuerPreparationForm()
    deployment_ref = request.args.get('deployment_ref', '') if request.method == 'GET' else form.deployment_ref.data
    if request.method == 'GET' and not deployment_ref:
        return _page()
    if request.method == 'POST' and not form.validate_on_submit():
        abort(400)
    authority = resolve_deployment_reference(str(deployment_ref or ''), now=datetime.now(UTC))
    if authority is None:
        abort(404)
    rollback_issuer_transaction()
    try:
        begin_issuer_transaction()
        require_local_issuer_preparation(authority.scope)
        projection = project_issuer_preparation(authority, actor_id)
    except (IssuerLifecycleDenied, IssuerPreparationUnavailable):
        abort(404)
    except IssuerPreparationConflict:
        abort(409)
    finally:
        rollback_issuer_transaction()
    if request.method == 'GET':
        return _page(deployment_ref=authority.scope.deployment_ref, projection=projection)
    operation = form.operation.data
    _validate_issuer_submission(operation, form, projection)
    # Login/metadata reads may have opened a transaction; canonical writers own their transactions.
    rollback_issuer_transaction()
    try:
        if operation in ('grant_owner', 'grant_checker', 'grant_revoker'):
            principal = authority.source_owner_id if operation == 'grant_owner' else authority.checker_id
            permission = {'grant_owner': _REQUEST, 'grant_checker': _APPROVE, 'grant_revoker': _REVOKE}[operation]
            request_issuer_grant(
                actor_user_id=actor_id,
                intent=IssuerGrantIntent(
                    authority.scope,
                    principal,
                    permission,
                    ScopeGrantValidity(datetime.now(UTC), authority.expires_at),
                    'operational_access',
                ),
                local_preparation=True,
            )
        elif operation == 'grant_approve':
            if form.revision.data is None:
                abort(400)
            approve_issuer_grant(
                actor_user_id=actor_id,
                policy_id=str(form.policy_id.data),
                expected_revision=int(form.revision.data),
                local_preparation=True,
            )
        elif operation == 'enroll':
            if form.revision.data is None:
                abort(400)
            request_issuer_enrollment(
                actor_id=actor_id,
                intent=IssuerEnrollmentIntent(authority.scope, int(form.revision.data), authority.expires_at),
                inspection_token=str(form.inspection_token.data or ''),
                local_preparation=True,
            )
        elif operation == 'approve':
            if form.revision.data is None:
                abort(400)
            approve_issuer_enrollment(
                actor_id=actor_id,
                intent=IssuerApprovalIntent(
                    authority.scope, str(form.challenge.data), int(form.revision.data), str(form.signature.data or '')
                ),
                inspection_token=str(form.inspection_token.data or ''),
                local_preparation=True,
            )
        elif operation == 'revoke':
            if form.revision.data is None:
                abort(400)
            revoke_issuer_enrollment(
                actor_id=actor_id,
                scope=authority.scope,
                expected_revision=form.revision.data,
                local_preparation=True,
            )
    except (IssuerLifecycleDenied, ScopedGrantRejected):
        rollback_issuer_transaction()
        return _page(
            deployment_ref=authority.scope.deployment_ref,
            message='Issuer action denied. Review independent authority, exact scoped grants and current challenge.',
        ), 409
    response = redirect(url_for('secrets_pki.issuer_preparation', deployment_ref=authority.scope.deployment_ref))
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response
