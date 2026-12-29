"""Local authenticated internal OpenBao issuer preparation; no provider mutation."""

from __future__ import annotations

import os
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from flask import abort, current_app, make_response, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_fresh
from flask_wtf import FlaskForm
from sqlalchemy import select
from wtforms import HiddenField, IntegerField, PasswordField, StringField
from wtforms.validators import AnyOf, InputRequired, Length, NumberRange, Optional, Regexp

from app.access.authentication.mfa.service import has_recent_kaori_admission
from app.access.scope_policy import CredentialIssuerScope, lock_explicit_permissions
from app.access.scoped_grants import ScopedGrantRejected, ScopeGrantValidity
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.secrets_pki import SecretCredentialIssuerChallenge, SecretCredentialIssuerRevision
from app.models.user import User
from app.platform_operations.notifications.service import queue_transient_feedback
from app.secrets_pki.credential_issuer_resolution import issuer_possession_statement
from app.secrets_pki.issuer_authority import (
    DeploymentAuthority,
    possession_delivery_present,
    resolve_deployment_authority,
    resolve_deployment_reference,
)
from app.secrets_pki.issuer_grants import (
    IssuerGrantIntent,
    approve_issuer_grant,
    cancel_issuer_grant_draft,
    request_issuer_grant,
)
from app.secrets_pki.issuer_lifecycle import (
    IssuerApprovalIntent,
    IssuerEnrollmentIntent,
    IssuerLifecycleDenied,
    _challenge,
    approve_issuer_enrollment,
    begin_issuer_transaction,
    expired_renewal_challenge,
    request_issuer_enrollment,
    require_issuer_source,
    require_local_issuer_preparation,
    revoke_issuer_enrollment,
)
from app.secrets_pki.issuer_setup_scope import native_setup_deployment
from app.secrets_pki.issuer_setup_scope import read_configured_deployment as _read_configured_deployment
from app.secrets_pki.managed_issuer_status import managed_controller_projection

_REQUEST = 'secrets_pki.request_credential_issuer'
_APPROVE = 'secrets_pki.approve_credential_issuer'
_REVOKE = 'secrets_pki.revoke_credential_issuer'
_ADMIN = {'roles.manage', 'users.manage', 'secrets_pki.view'}


class IssuerPreparationForm(FlaskForm):
    deployment_ref = HiddenField(validators=[InputRequired(), Regexp(r'[a-f0-9]{64}\Z')])
    operation = HiddenField(
        validators=[
            InputRequired(),
            AnyOf(
                (
                    'grant_owner',
                    'grant_checker',
                    'grant_revoker',
                    'grant_approve',
                    'grant_cancel',
                    'enroll',
                    'approve',
                    'revoke',
                )
            ),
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


def _grant_display_state(state, starts, expires, now) -> tuple[str, bool]:
    """Presentation only: unexpired active/draft records block repeat requests."""
    blocks = state in ('draft', 'active') and expires > now
    if state in ('active', 'draft') and expires <= now:
        return 'expired', False
    if state == 'active' and starts > now:
        return 'scheduled', True
    return state, blocks


def _projection(authority: DeploymentAuthority, actor_id: int) -> dict[str, Any]:
    """Bounded canonical metadata; independent receipt and local source already checked."""
    scope = authority.scope
    # Installer-owned opt-in only after the separate native purpose identities,
    # protected publisher and same-journey UAT have been qualified. The writer
    # independently revalidates identity, exact scope, native metadata and proof.
    managed_development = (
        os.getenv('APP_ENV') == 'development'
        and os.getenv('KAORI_DEV_VSCODE_NATIVE') == '1'
        and scope.provider_key == 'openbao'
    )
    installed, controller_state = (
        managed_controller_projection(authority, now=datetime.now(UTC))
        if managed_development
        else (False, 'unavailable')
    )
    managed_workflow = managed_development and (installed or os.getenv('KAORI_MANAGED_ISSUER_WORKFLOW') == '1')
    admin = lock_explicit_permissions(actor_id, _ADMIN)
    owner = actor_id == authority.source_owner_id and lock_explicit_permissions(
        actor_id, {_REQUEST, 'secrets_pki.view'}
    )
    checker = actor_id == authority.checker_id and lock_explicit_permissions(actor_id, {_APPROVE, 'secrets_pki.view'})
    revoker = actor_id == authority.checker_id and lock_explicit_permissions(actor_id, {_REVOKE, 'secrets_pki.view'})
    if not (admin or owner or checker or revoker):
        abort(404)
    p, v = ScopeAccessPolicy, ScopeAccessPolicyRevision
    query = (
        select(p, v)
        .select_from(p)
        .join(v, (v.policy_id == p.id) & (v.revision_number == p.current_revision))
        .where(
            p.scope_level == 'credential_issuer',
            p.integration_instance_id == scope.instance_id,
            p.provider_namespace == scope.provider_namespace,
            p.mount == scope.mount,
            p.issuer_deployment_ref == scope.deployment_ref,
            p.permission_key.in_((_REQUEST, _APPROVE, _REVOKE)),
        )
        .order_by(p.id)
        .limit(33)
    )
    if not admin:
        query = query.where(p.principal_user_id == actor_id)
    records = db.session.execute(query).all()
    if len(records) > 32:
        abort(409)
    now = datetime.now(UTC)
    principals = {policy.principal_user_id for policy, _ in records}
    labels = (
        dict(db.session.execute(select(User.id, User.username).where(User.id.in_(principals))).all())
        if principals
        else {}
    )
    rows = []
    for policy, rev in records:
        display_state, blocks_request = _grant_display_state(
            rev.lifecycle_status, rev.effective_from, rev.effective_until, now
        )
        designated = authority.source_owner_id if policy.permission_key == _REQUEST else authority.checker_id
        rows.append(
            {
                'id': policy.id,
                'principal': policy.principal_user_id,
                'principal_label': labels.get(policy.principal_user_id) or 'Account unavailable',
                'permission': {_REQUEST: 'Owner', _APPROVE: 'Checker', _REVOKE: 'Revoker'}[policy.permission_key],
                'state': rev.lifecycle_status,
                'display_state': display_state,
                'blocks_request': blocks_request and policy.principal_user_id == designated,
                'revision': rev.revision_number,
                'expires': rev.effective_until,
                'expires_label': rev.effective_until.astimezone(UTC).strftime('%d %b %Y %H:%M UTC'),
                'approve': admin
                and rev.lifecycle_status == 'draft'
                and rev.effective_until > now
                and actor_id not in (policy.principal_user_id, rev.requested_by_user_id),
                'cancel': admin
                and rev.lifecycle_status == 'draft'
                and rev.effective_until > now
                and actor_id == rev.requested_by_user_id,
            }
        )
    latest = db.session.scalar(
        select(SecretCredentialIssuerRevision)
        .where(
            SecretCredentialIssuerRevision.integration_instance_id == scope.instance_id,
            SecretCredentialIssuerRevision.provider_namespace == scope.provider_namespace,
            SecretCredentialIssuerRevision.mount == scope.mount,
        )
        .order_by(SecretCredentialIssuerRevision.revision_number.desc())
        .limit(1)
    )
    if latest is not None and (
        latest.provider_key != scope.provider_key or latest.deployment_ref != scope.deployment_ref
    ):
        abort(409)
    challenge = None
    if latest is not None and latest.lifecycle_status == 'draft' and (owner or checker):
        model = SecretCredentialIssuerChallenge
        pending = db.session.scalars(
            select(model)
            .where(
                model.integration_instance_id == scope.instance_id,
                model.provider_key == scope.provider_key,
                model.provider_namespace == scope.provider_namespace,
                model.mount == scope.mount,
                model.deployment_ref == scope.deployment_ref,
                model.revision_number == latest.revision_number + 1,
                model.lifecycle_status == 'pending',
                model.expires_at > now,
            )
            .limit(2)
        ).all()
        if len(pending) == 1:
            statement = issuer_possession_statement(_challenge(scope, pending[0]))
            if statement is not None:
                challenge = {
                    'digest': pending[0].challenge_sha256,
                    'statement': statement.decode('ascii'),
                    'expires': pending[0].expires_at,
                    'proof_delivered': managed_workflow and possession_delivery_present(pending[0].challenge_sha256),
                }
    can_reissue = False
    if latest is not None and latest.lifecycle_status == 'draft' and owner and challenge is None:
        try:
            source = require_issuer_source(scope, authority)
            can_reissue = expired_renewal_challenge(scope, authority, source, latest, now) is not None
        except IssuerLifecycleDenied:
            pass
    return {
        'can_reissue': can_reissue,
        'managed_workflow': managed_workflow,
        'managed_controller_state': controller_state if managed_workflow else None,
        'admin': admin,
        'owner': owner,
        'checker': checker,
        'revoker': revoker,
        'grants': rows,
        'state': (
            'expired'
            if latest is not None and latest.lifecycle_status == 'active' and latest.effective_until <= now
            else latest.lifecycle_status
            if latest is not None
            else 'not_recorded'
        ),
        'revision': latest.revision_number if latest is not None else 0,
        'challenge': challenge,
    }


def _page(
    *, deployment_ref: str = '', projection: dict[str, Any] | None = None, message: str = '', draft_only: bool = False
):
    response = make_response(
        render_template(
            'secrets_pki/issuer_preparation.html',
            form=IssuerPreparationForm(),
            deployment_ref=deployment_ref,
            projection=projection,
            message=message,
            fresh=login_fresh() and has_recent_kaori_admission(current_user, now=datetime.now(UTC)),
            secure=request.is_secure,
            draft_only=draft_only,
            can_download_setup=bool(deployment_ref and projection is None and _can_download_setup()),
        )
    )
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


def _configured_deployment() -> tuple[CredentialIssuerScope, str, str] | None:
    """Select only the operator-configured exact local provider, not a browser-supplied scope."""
    return _read_configured_deployment(
        os.getenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', ''),
        os.getenv('KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT', ''),
        os.getenv('KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT'),
    )


def _configured_deployment_reference() -> str | None:
    configured = _configured_deployment()
    return configured[0].deployment_ref if configured is not None else None


def issuer_enrollment_entry_available(scope: CredentialIssuerScope) -> bool:
    """Offer the existing enrollment surface only for the exact configured local scope."""
    role = current_user.role_record
    if (
        not current_user.is_active
        or role is None
        or not role.is_active
        or not local_issuer_workflow_available()
        or _configured_deployment_reference() != scope.deployment_ref
    ):
        return False
    permissions = set(role.permission_keys())
    if 'secrets_pki.view' not in permissions:
        return False
    authority = resolve_deployment_authority(scope, now=datetime.now(UTC))
    if authority is None:
        return False
    # The route independently locks and rechecks these persisted permissions.
    # Super Admin's general break-glass flag alone is not issuer enrollment authority.
    return (
        _ADMIN <= permissions
        or (current_user.id == authority.source_owner_id and _REQUEST in permissions)
        or (current_user.id == authority.checker_id and bool({_APPROVE, _REVOKE} & permissions))
    )


def issuer_enrollment_confirmation_available(deployment_ref: str) -> bool:
    """Read-only check of the exact signed deployment and persisted participant role."""
    configured = _configured_deployment()
    return (
        configured is not None
        and configured[0].deployment_ref == deployment_ref
        and issuer_enrollment_entry_available(configured[0])
    )


def _can_download_setup() -> bool:
    return all(current_user.has_permission(key) for key in _ADMIN)


def _native_setup_deployment() -> tuple[CredentialIssuerScope, str, str] | None:
    return native_setup_deployment(read_configured=_read_configured_deployment)


def _download_setup_request(*, draft_only: bool = False) -> ResponseReturnValue:
    if not _can_download_setup():
        abort(404)
    if set(request.args) != {'download'} or request.args.getlist('download') != ['setup-request']:
        abort(400)
    configured = _native_setup_deployment() if draft_only else _configured_deployment()
    if configured is None:
        abort(409)
    scope, endpoint, cluster_id = configured
    data = canonical_statement(
        {
            'schema': 'kaori.secrets.issuer_setup_request.v1',
            'state': 'unsigned',
            'scope': asdict(scope),
            'provider': {'endpoint': endpoint, 'cluster_id': cluster_id},
        }
    )
    response = make_response(data)
    response.headers['Content-Type'] = 'application/json'
    response.headers['Content-Disposition'] = f'attachment; filename="issuer-setup-request-{scope.deployment_ref}.json"'
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


def local_issuer_setup_review_scope() -> CredentialIssuerScope | None:
    """Public identity only, intentionally separate from enrollment and export permissions."""
    if current_app.config.get('APP_ENV') != 'development' or os.getenv('APP_ENV') != 'development':
        return None
    if os.getenv('KAORI_DEV_VSCODE_NATIVE') != '1':
        return None
    selected = _native_setup_deployment()
    return selected[0] if selected is not None else None


def _native_setup_available() -> bool:
    return (
        current_app.config.get('APP_ENV') == os.getenv('APP_ENV') == 'development'
        and os.getenv('KAORI_DEV_VSCODE_NATIVE') == '1'
        and _can_download_setup()
    )


def issuer_setup_entry() -> dict[str, bool] | None:
    """Advertise only actions that the selected local workflow can actually open."""
    if not current_user.has_permission('secrets_pki.view'):
        return None
    if local_issuer_workflow_available():
        configured = _configured_deployment() if _can_download_setup() else None
    elif _native_setup_available():
        configured = _native_setup_deployment()
        if configured is None:
            return None
    else:
        return None
    # Read only the existing pinned receipt. This is not enrollment or runtime admission.
    verified = configured is not None and resolve_deployment_authority(configured[0], now=datetime.now(UTC)) is not None
    return {'can_download': configured is not None, 'receipt_verified': verified}


def issuer_receipt_status_response() -> ResponseReturnValue:
    """Refresh installed evidence without opening issuer enrollment or writing authority."""
    if request.args:
        abort(400)
    entry = issuer_setup_entry()
    if entry is None or not entry['can_download']:
        abort(404)
    return render_issuer_receipt_status(entry['receipt_verified'])


def render_issuer_receipt_status(verified: bool) -> ResponseReturnValue:
    response = make_response(
        render_template(
            'infrastructure_automation/_issuer_receipt_status.html',
            receipt_verified=verified,
            receipt_checked=True,
        )
    )
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


def _current_projection(authority: DeploymentAuthority, actor_id: int) -> dict[str, Any]:
    db.session.rollback()
    try:
        begin_issuer_transaction()
        require_local_issuer_preparation(authority.scope)
        return _projection(authority, actor_id)
    except IssuerLifecycleDenied:
        abort(404)
    finally:
        db.session.rollback()


def issuer_preparation_response() -> ResponseReturnValue:
    if not local_issuer_workflow_available():
        if request.method != 'GET' or not _native_setup_available():
            abort(404)
        if 'download' in request.args:
            return _download_setup_request(draft_only=True)
        if request.args:
            abort(400)
        configured = _native_setup_deployment()
        if configured is None:
            abort(404)
        return _page(
            deployment_ref=configured[0].deployment_ref,
            message='This workspace prepares the unsigned setup request only. Enrollment and Apply remain locked.',
            draft_only=True,
        )
    if request.method == 'GET' and 'download' in request.args:
        return _download_setup_request()
    actor_id = int(current_user.id)
    form = IssuerPreparationForm()
    deployment_ref = request.args.get('deployment_ref', '') if request.method == 'GET' else form.deployment_ref.data
    automatic = request.method == 'GET' and not deployment_ref
    if automatic:
        deployment_ref = _configured_deployment_reference()
        if deployment_ref is None:
            return _page(
                message='The local OpenBao issuer scope is not ready. Ask the deployment operator to verify it.'
            )
    if request.method == 'POST' and not form.validate_on_submit():
        abort(400)
    authority = resolve_deployment_reference(str(deployment_ref or ''), now=datetime.now(UTC))
    if authority is None:
        if automatic:
            return _page(
                deployment_ref=deployment_ref,
                message='The signed deployment receipt is missing or unverified. Download the setup request if available, then have the deployment operator verify the scope and issue the signed evidence.',
            )
        abort(404)
    projection = _current_projection(authority, actor_id)
    if request.method == 'GET':
        return _page(deployment_ref=authority.scope.deployment_ref, projection=projection)
    operation = form.operation.data
    if operation in ('enroll', 'approve', 'grant_cancel') and not request.is_secure:
        abort(403)
    # Current user and signed authority, never submitted subject IDs.
    if (
        operation in ('grant_owner', 'grant_checker', 'grant_revoker', 'grant_approve', 'grant_cancel')
        and not projection['admin']
    ):
        abort(403)
    if operation == 'enroll' and not projection['owner']:
        abort(403)
    if operation == 'approve' and not projection['checker']:
        abort(403)
    if operation == 'revoke' and not projection['revoker']:
        abort(403)
    if not login_fresh() or not has_recent_kaori_admission(current_user, now=datetime.now(UTC)):
        # A valid, authorized decision with stale authentication must not
        # be replayed or retain any transient token/signature in the session.
        if not request.is_secure or not issuer_enrollment_confirmation_available(authority.scope.deployment_ref):
            abort(403)
        queue_transient_feedback(
            status='warning',
            title='Confirm Identity Required',
            message='Nothing was submitted. Confirm identity, then review and submit again.',
        )
        return redirect(url_for('auth.login', confirm_enrollment=authority.scope.deployment_ref), code=303)
    managed_workflow = projection.get('managed_workflow') is True
    if managed_workflow:
        # Browser input is never an alternate source of internal credentials.
        if 'inspection_token' in request.form or 'signature' in request.form:
            abort(400)
    else:
        if operation in ('enroll', 'approve') and not form.inspection_token.data:
            abort(400)
        if operation == 'approve' and not form.signature.data:
            abort(400)
    if operation in ('grant_approve', 'grant_cancel'):
        action = 'approve' if operation == 'grant_approve' else 'cancel'
        if not any(
            row['id'] == form.policy_id.data and row['revision'] == form.revision.data and row.get(action)
            for row in projection['grants']
        ):
            abort(409)
    if operation in ('enroll', 'approve', 'revoke') and (
        form.revision.data is None or form.revision.data != projection['revision']
    ):
        abort(409)
    if (
        operation == 'enroll'
        and projection['state'] not in ('not_recorded', 'revoked', 'expired')
        and not projection.get('can_reissue')
    ):
        abort(409)
    if operation == 'revoke' and projection['state'] not in ('draft', 'active', 'expired'):
        abort(409)
    challenge = projection['challenge']
    if operation == 'approve' and (challenge is None or form.challenge.data != challenge['digest']):
        abort(409)
    if (
        managed_workflow
        and operation == 'enroll'
        and projection.get('managed_controller_state') not in ('idle', 'ready')
    ):
        return _page(
            deployment_ref=authority.scope.deployment_ref,
            projection=projection,
            message='Automatic evidence preparation is unavailable. Check status or contact your deployment administrator.',
        ), 409
    if managed_workflow and operation == 'approve' and not challenge.get('proof_delivered'):
        return _page(
            deployment_ref=authority.scope.deployment_ref,
            projection=projection,
            message='Evidence is not ready yet. Check status before the review expires.',
        ), 409
    # Login/metadata reads may have opened a transaction; canonical writers own their transactions.
    db.session.rollback()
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
        elif operation == 'grant_cancel':
            if form.revision.data is None:
                abort(400)
            cancel_issuer_grant_draft(
                actor_user_id=actor_id,
                policy_id=str(form.policy_id.data),
                expected_revision=int(form.revision.data),
                scope=authority.scope,
            )
        elif operation == 'enroll':
            if form.revision.data is None:
                abort(400)
            request_issuer_enrollment(
                actor_id=actor_id,
                intent=IssuerEnrollmentIntent(authority.scope, int(form.revision.data), authority.expires_at),
                inspection_token=str(form.inspection_token.data or ''),
                local_preparation=True,
                **({'use_managed_inspection': True} if managed_workflow else {}),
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
                **({'use_managed_inspection': True, 'use_delivered_possession': True} if managed_workflow else {}),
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
        db.session.rollback()
        # Do not send the operator back to unsigned setup after a rejected
        # enrollment action. Requalify the current receipt and authorized view.
        current_authority = resolve_deployment_reference(authority.scope.deployment_ref, now=datetime.now(UTC))
        if current_authority is None or current_authority.scope != authority.scope:
            abort(409, description='The deployment receipt is no longer current. Review the existing setup.')
        queue_transient_feedback(
            status='warning',
            title='Issuer action denied',
            message='Review independent authority, exact scoped grants and current challenge.',
            detail='No issuer decision was recorded.',
        )
        return _page(
            deployment_ref=current_authority.scope.deployment_ref,
            projection=_current_projection(current_authority, actor_id),
            message=(
                'Unable to verify the current request. No decision was recorded. Check status or contact your administrator.'
                if managed_workflow
                else 'Issuer action denied. Review independent authority, exact scoped grants and current challenge.'
            ),
        ), 409
    # The canonical writer has committed before we queue non-persistent feedback.
    title, message = {
        'grant_owner': ('Owner grant requested', 'Draft recorded. Independent approval is required.'),
        'grant_checker': ('Checker grant requested', 'Draft recorded. Independent approval is required.'),
        'grant_revoker': ('Revoker grant requested', 'Draft recorded. Independent approval is required.'),
        'grant_approve': ('Scoped grant approved', 'The selected issuer grant is now active.'),
        'grant_cancel': (
            'Scoped grant draft cancelled',
            'The draft was withdrawn. Existing active grants are unchanged.',
        ),
        'enroll': (
            'Enrollment challenge requested',
            'Challenge recorded. Independent custody verification is required.',
        ),
        'approve': ('Issuer enrollment approved', 'Issuer revision recorded. Run remains separate.'),
        'revoke': ('Issuer revision revoked', 'The selected issuer revision was revoked.'),
    }[operation]
    queue_transient_feedback(
        status='success',
        title=title,
        message=message,
        detail='Issuer enrollment and Run admission remain separate.',
        action_url=url_for(
            'platform_operations.infrastructure_automation.issuer_setup', deployment_ref=authority.scope.deployment_ref
        ),
        action_label='Open Issuer Setup',
        committed_audit=True,
    )
    response = redirect(
        url_for(
            'platform_operations.infrastructure_automation.issuer_setup', deployment_ref=authority.scope.deployment_ref
        )
    )
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response
