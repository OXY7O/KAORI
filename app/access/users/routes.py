from __future__ import annotations

from typing import Any, cast

from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_fresh
from flask_wtf.csrf import validate_csrf
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from wtforms.validators import ValidationError

from app.access.authentication.lockout_governance import GovernanceEvidence, commit_manual_unlock
from app.access.authentication.login_protection import LoginProtectionUnavailable
from app.access.authentication.session import parse_authenticated_user_identifier
from app.access.rbac.decorators import permission_required
from app.access.users.directory import (
    build_user_identity_context,
    build_users_payload,
    normalize_user_filters,
)
from app.access.users.forms import ResetPasswordForm, UserForm
from app.access.users.notifications import user_management_feedback
from app.access.users.service import (
    activate_user_account,
    assign_user_form_choices,
    can_activate_user,
    can_create_user,
    can_deactivate_user,
    can_delete_user,
    can_edit_user,
    can_reset_user_password,
    can_restore_user,
    create_or_update_user,
    deactivate_user_account,
    delete_user_account,
    get_user,
    lock_active_super_admin_boundary,
    lock_user_for_mutation,
    persist_created_user,
    persist_updated_user,
    reset_user_password,
    restore_user_account,
    rollback_user_edit_transaction,
    user_version_matches,
    user_version_token,
)
from app.extensions.limiter import limiter
from app.models import User
from app.platform_operations.notifications.feedback import (
    OperationalDeliveryPolicy,
    OperationalFeedbackSpec,
    build_operational_feedback,
    queue_operational_feedback,
)
from app.platform_operations.notifications.service import queue_transient_feedback
from app.security.credentials import CredentialEncryptionError

bp = Blueprint('users', __name__, url_prefix='/users')


def render_users_content(feedback: dict[str, Any] | None = None) -> str:
    filters = normalize_user_filters(request.values.to_dict())
    payload = build_users_payload(filters, actor=cast(User, current_user))
    content = render_template('access/users/partials/_content.html', **payload)
    if feedback is None:
        return content
    hero = render_template('access/users/partials/_hero.html', **payload, hero_oob=True)
    toast = render_template(
        'components/operational_toast.html',
        **feedback,
        toast_oob=True,
    )
    return f'{content}{hero}{toast}'


def finish(feedback: dict[str, Any]) -> Any:
    if request.headers.get('HX-Request') == 'true':
        return render_users_content(feedback)
    return redirect(url_for('users.index'))


def reject(title: str, message: str, *, status: str = 'warning', target: User | None = None) -> Any:
    feedback = user_management_feedback(
        actor=cast(User, current_user),
        event_type='user_management_request_rejected',
        status=status,
        title=title,
        message=message,
        target=target,
    )
    return finish(feedback)


@bp.get('/')
@permission_required('users.view')
def index():
    filters = normalize_user_filters(request.args.to_dict())
    payload = build_users_payload(filters, actor=cast(User, current_user))
    if request.headers.get('HX-Request') == 'true' and request.headers.get('HX-History-Restore-Request') != 'true':
        # Registry interactions own only the directory fragment. Lifecycle
        # mutations continue to refresh the entire users-page-content + OOB Hero.
        if request.headers.get('HX-Target') == 'user-directory':
            return render_template('access/users/partials/_directory.html', **payload)
        return render_template('access/users/partials/_content.html', **payload)
    return render_template('access/users/index.html', **payload)


@bp.route('/new', methods=['GET', 'POST'])
@permission_required('users.manage')
def create():
    actor = cast(User, current_user)
    form = UserForm()
    assign_user_form_choices(form, actor=actor)
    form.is_active.data = True if request.method == 'GET' else form.is_active.data

    if form.validate_on_submit():
        if form.auth_source.data != 'database':
            form.auth_source.errors = [
                *form.auth_source.errors,
                'External identities must be selected through LDAP Directory Provisioning.',
            ]
            return render_template(
                'access/users/form.html',
                form=form,
                mode='create',
                user=None,
                can_manage_admin_fields=actor.is_super_admin,
                super_admin_eligible=True,
            )
        allowed, message = can_create_user(
            actor,
            requested_role_id=form.role_id.data,
            requested_is_super_admin=bool(form.is_super_admin.data),
        )
        if not allowed:
            return reject('User creation blocked', message or 'This account cannot be created.')

        user = create_or_update_user(form)
        if user.auth_source == 'database' and not form.password.data:
            form.password.errors = [*form.password.errors, 'Password is required for Local Database users.']
        else:
            try:
                persist_created_user(actor=actor, user=user)
                feedback = user_management_feedback(
                    actor=actor,
                    event_type='user_created',
                    status='success',
                    title='User created',
                    message=f'{user.username} is ready for administrative use.',
                    target=user,
                )
                return finish(feedback)
            except IntegrityError:
                form.username.errors = [*form.username.errors, 'Username or email already exists.']
            except SQLAlchemyError:
                current_app.logger.exception('User creation transaction failed.')
                form.username.errors = [
                    *form.username.errors,
                    'The user could not be created due to a database error. Please retry.',
                ]

    return render_template(
        'access/users/form.html',
        form=form,
        mode='create',
        user=None,
        can_manage_admin_fields=actor.is_super_admin,
        super_admin_eligible=True,
    )


@bp.route('/<int:user_id>/edit', methods=['GET', 'POST'])
@permission_required('users.manage')
def edit(user_id: int):
    actor = cast(User, current_user)
    user = get_user(user_id)
    if user is None:
        return reject('User unavailable', 'The requested user record was not found.', status='error')

    allowed, message = can_edit_user(
        actor,
        user,
        requested_role_id=user.role_id,
        requested_is_active=user.account_is_active,
        requested_is_super_admin=user.is_super_admin if user.auth_source == 'database' else False,
        validate_new_role=False,
    )
    if not allowed:
        return reject('User update blocked', message or 'This account cannot be edited.', target=user)

    identity_context = build_user_identity_context(user)
    reset_password_allowed, reset_password_reason = can_reset_user_password(actor, user)

    form = UserForm(obj=user)
    assign_user_form_choices(form, actor=actor)
    if request.method == 'GET':
        form.role_id.data = user.role_id or (user.role_record.id if user.role_record else 0)
        form.is_active.data = user.account_is_active
        form.is_super_admin.data = user.is_super_admin
        form.user_version.data = user_version_token(user)

    if form.validate_on_submit():
        removes_active_super_admin_authority = bool(
            user.is_super_admin
            and user.account_is_active
            and (not bool(form.is_active.data) or not bool(form.is_super_admin.data))
        )
        if removes_active_super_admin_authority:
            lock_active_super_admin_boundary(user)

        # Serialized read + persisted version comparison prevents stale
        # administrative forms from overwriting newer profile or access state.
        locked_user = lock_user_for_mutation(user_id)
        if locked_user is None:
            return reject('User unavailable', 'The requested user record was not found.', status='error')
        user = locked_user
        if not user_version_matches(user, form.user_version.data):
            rollback_user_edit_transaction()
            user = get_user(user_id)
            if user is None:
                return reject('User unavailable', 'The requested user record was not found.', status='error')
            form.user_version.errors = [
                *form.user_version.errors,
                'This user changed after the page was opened. Reload the latest user state before saving.',
            ]
        else:
            allowed, message = can_edit_user(
                actor,
                user,
                requested_role_id=form.role_id.data,
                requested_is_active=bool(form.is_active.data),
                requested_is_super_admin=bool(form.is_super_admin.data),
            )
            if not allowed:
                return reject('User update blocked', message or 'This account cannot be modified.', target=user)
            try:
                create_or_update_user(form, user)
                persist_updated_user(actor=actor, user=user)
                feedback = user_management_feedback(
                    actor=actor,
                    event_type='user_updated',
                    status='success',
                    title='User updated',
                    message=f'{user.username} administrative profile was updated.',
                    target=user,
                )
                return finish(feedback)
            except IntegrityError:
                form.username.errors = [*form.username.errors, 'Username or email already exists.']
            except SQLAlchemyError:
                current_app.logger.exception('User edit transaction failed.')
                form.username.errors = [
                    *form.username.errors,
                    'The user changes could not be saved due to a database error. Please retry.',
                ]

    return render_template(
        'access/users/form.html',
        form=form,
        mode='edit',
        user=user,
        can_manage_admin_fields=actor.is_super_admin,
        super_admin_eligible=user.auth_source == 'database',
        identity_context=identity_context,
        reset_password_allowed=reset_password_allowed,
        reset_password_reason=reset_password_reason,
        is_self_edit=actor.id == user.id,
    )


@bp.post('/<int:user_id>/activate')
@permission_required('users.activate')
def activate(user_id: int):
    actor = cast(User, current_user)
    user = get_user(user_id)
    if user is None:
        return reject('User unavailable', 'The requested user record was not found.', status='error')
    allowed, message = can_activate_user(actor, user)
    if not allowed:
        return reject('Activation blocked', message or 'This account cannot be activated.', target=user)
    try:
        activate_user_account(actor=actor, user=user)
    except SQLAlchemyError:
        current_app.logger.exception('User activation transaction failed for user id %s.', user.id)
        return reject(
            'Activation failed',
            'This account could not be activated. No change was saved.',
            status='error',
            target=user,
        )
    return finish(
        user_management_feedback(
            actor=actor,
            event_type='user_activated',
            status='success',
            title='User activated',
            message=f'{user.username} can authenticate again.',
            target=user,
        )
    )


@bp.post('/<int:user_id>/deactivate')
@permission_required('users.activate')
def deactivate(user_id: int):
    actor = cast(User, current_user)
    user = get_user(user_id)
    if user is None:
        return reject('User unavailable', 'The requested user record was not found.', status='error')
    lock_active_super_admin_boundary(user)
    allowed, message = can_deactivate_user(actor, user)
    if not allowed:
        return reject('Deactivation blocked', message or 'This account cannot be deactivated.', target=user)
    try:
        deactivate_user_account(actor=actor, user=user)
    except SQLAlchemyError:
        current_app.logger.exception('User deactivation transaction failed for user id %s.', user.id)
        return reject(
            'Deactivation failed',
            'This account could not be deactivated. No change was saved.',
            status='error',
            target=user,
        )
    return finish(
        user_management_feedback(
            actor=actor,
            event_type='user_deactivated',
            status='warning',
            title='User deactivated',
            message=f'{user.username} can no longer authenticate.',
            target=user,
        )
    )


@bp.route('/<int:user_id>/reset-password', methods=['GET', 'POST'])
@permission_required('users.reset_password')
def reset_password(user_id: int):
    actor = cast(User, current_user)
    user = get_user(user_id)
    if user is None:
        return reject('User unavailable', 'The requested user record was not found.', status='error')
    allowed, message = can_reset_user_password(actor, user)
    if not allowed:
        return reject(
            'Password reset blocked', message or 'Password reset is not allowed for this account.', target=user
        )
    form = ResetPasswordForm()
    if form.validate_on_submit():
        try:
            reset_user_password(actor=actor, user=user, password=form.password.data or '')
        except SQLAlchemyError:
            current_app.logger.exception('User password-reset transaction failed for user id %s.', user.id)
            form.password.errors = [
                *form.password.errors,
                'The password could not be reset. No change was saved; please retry.',
            ]
        else:
            return finish(
                user_management_feedback(
                    actor=actor,
                    event_type='user_password_reset',
                    status='success',
                    title='Password reset completed',
                    message=f'A new Local Database password was set for {user.username}; existing sessions were revoked.',
                    target=user,
                )
            )
    return render_template('access/users/reset_password.html', form=form, user=user)


@bp.post('/<int:user_id>/restore')
@permission_required('users.activate')
def restore(user_id: int):
    actor = cast(User, current_user)
    user = get_user(user_id)
    if user is None:
        return reject('User unavailable', 'The requested user record was not found.', status='error')
    allowed, message = can_restore_user(actor, user)
    if not allowed:
        return reject('Restore blocked', message or 'This account cannot be restored.', target=user)
    try:
        restore_user_account(actor=actor, user=user)
    except SQLAlchemyError:
        current_app.logger.exception('User restoration transaction failed for user id %s.', user.id)
        return reject(
            'Restoration failed',
            'This account could not be restored. No change was saved.',
            status='error',
            target=user,
        )
    return finish(
        user_management_feedback(
            actor=actor,
            event_type='user_restored',
            status='success',
            title='User restored',
            message=f'{user.username} returned to inactive administration and must be activated explicitly.',
            target=user,
        )
    )


@bp.post('/<int:user_id>/delete')
@permission_required('users.delete')
def delete(user_id: int):
    actor = cast(User, current_user)
    user = get_user(user_id)
    if user is None:
        return reject('User unavailable', 'The requested user record was not found.', status='error')
    lock_active_super_admin_boundary(user)
    allowed, message = can_delete_user(actor, user)
    if not allowed:
        return reject('Deletion blocked', message or 'This account cannot be deleted.', target=user)
    try:
        delete_user_account(actor=actor, user=user)
    except SQLAlchemyError:
        current_app.logger.exception('User soft deletion transaction failed for user id %s.', user.id)
        return reject(
            'Deletion failed', 'This account could not be deleted. No change was saved.', status='error', target=user
        )
    return finish(
        user_management_feedback(
            actor=actor,
            event_type='user_deleted',
            status='warning',
            title='User soft deleted',
            message=f'{user.username} was removed from active administration.',
            target=user,
        )
    )


@bp.post('/<int:user_id>/unlock')
@permission_required('users.reset_password')
@limiter.limit(lambda: current_app.config.get('AUTH_LOGIN_RATE_LIMIT', '5 per minute'))
def unlock(user_id: int):
    try:
        validate_csrf(request.form.get('csrf_token'))
        if request.form.get('acknowledge_unlock') != 'yes':
            raise ValueError('Acknowledgement required.')
        revision = int(request.form.get('lockout_revision', ''))
        deadline = request.form.get('locked_until', '')
        if not 1 <= len(deadline) <= 64:
            raise ValueError('Invalid lock reference.')
        evidence = GovernanceEvidence.parse(request.form.get('ticket', ''), request.form.get('reason', ''))
        actor_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
        if not login_fresh() or actor_id != current_user.id or generation is None:
            abort(403)
    except (ValidationError, ValueError, TypeError):
        abort(400)
    try:
        commit_manual_unlock(
            actor_id=actor_id,
            generation=generation,
            target_id=user_id,
            expected_revision=revision,
            expected_deadline=deadline,
            evidence=evidence,
            password=request.form.get('current_password', ''),
            code=request.form.get('verification_code', ''),
        )
    except (ValueError, LoginProtectionUnavailable):
        queue_transient_feedback(
            status='warning',
            title='Account not unlocked',
            message='Verify administrator assurance, permission and the current committed lock.',
        )
        return redirect(url_for('users.index'))
    except (SQLAlchemyError, CredentialEncryptionError):
        queue_transient_feedback(
            status='error',
            title='Account not unlocked',
            message='The security change could not be committed.',
        )
        return redirect(url_for('users.index'))
    queue_operational_feedback(
        build_operational_feedback(
            OperationalFeedbackSpec(
                status='success',
                title='Account unlocked',
                message='The local sign-in lock was cleared. Password, MFA and account lifecycle are unchanged.',
                activity_audit_saved=True,
                notification_deck_visible=False,
                delivery_policy=OperationalDeliveryPolicy.AUDIT_ONLY,
            )
        )
    )
    return redirect(url_for('users.index'))
