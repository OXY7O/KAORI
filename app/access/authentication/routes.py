import os
import re
from datetime import UTC, datetime
from math import isfinite
from typing import cast

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, logout_user
from flask_wtf.csrf import validate_csrf
from sqlalchemy.exc import SQLAlchemyError
from wtforms.validators import ValidationError

from app.access.authentication.admission import enforce_login_admission
from app.access.authentication.audit import record_authentication_activity, record_identity_budget_observation
from app.access.authentication.bot_protection.service import (
    BotConfigurationError,
    bot_policy_state,
    bot_token_verified,
)
from app.access.authentication.forms import LoginForm, MfaChallengeForm
from app.access.authentication.identity_provider.browser import (
    SsoProviderError,
    generate_nonce,
    generate_state,
    sso_flow_is_valid,
    state_fingerprint,
)
from app.access.authentication.identity_provider.catalog import provider_definition
from app.access.authentication.identity_provider.proof import parse_external_credential_proof
from app.access.authentication.identity_provider.registry import get_browser_sso_adapter
from app.access.authentication.login_protection import LoginProtectionUnavailable, check_login_request
from app.access.authentication.mfa.enrollment_web import (
    MFA_PENDING_SESSION_KEY,
    _establish_pending_mfa_session,
    pending_enrollment_response,
)
from app.access.authentication.mfa.policy import MfaGate, MfaPolicyError
from app.access.authentication.mfa.service import (
    MFA_CHALLENGE_TTL_SECONDS,
    MfaVerificationError,
    PendingMfaWindow,
    complete_pending_mfa_login,
    mfa_decision,
)
from app.access.authentication.readiness import check_authentication_database_readiness
from app.access.authentication.results import ACCESS_NOT_PERMITTED_MESSAGE, AuthResult
from app.access.authentication.services import (
    DATABASE_UNAVAILABLE_MESSAGE,
    PROVIDER_UNAVAILABLE_MESSAGE,
    authenticate,
    credential_failure_message,
    load_pending_mfa_user,
    record_successful_authentication,
    rollback_authentication_attempt,
)
from app.access.authentication.session import (
    AuthSessionError,
    clear_authenticated_session,
    establish_authenticated_session,
    parse_authenticated_user_identifier,
    safe_next_url,
)
from app.access.authentication.session_lifecycle import (
    SessionDeadlines,
    SessionPolicy,
    commit_logout,
    read_session_policy,
    refresh_activity,
    session_deadlines,
)
from app.access.authentication.sso import (
    SsoProviderStoreError,
    enabled_sso_providers,
    find_enabled_sso_provider,
    resolve_sso_identity,
)
from app.extensions.limiter import limiter
from app.models import User
from app.platform_operations.notifications.service import queue_transient_feedback
from app.security.credentials import CredentialEncryptionError

auth_bp = Blueprint('auth', __name__, url_prefix='/auth')

SSO_SESSION_KEY = 'kaori_sso_flow'
SSO_BOT_GRANT_KEY = 'kaori_sso_bot_grant'
SSO_BOT_GRANT_TTL_SECONDS = 60


def _client_ip() -> str | None:
    return request.remote_addr


def _record_result(username: str, result: AuthResult) -> None:
    record_authentication_activity(
        action='login',
        username=username,
        source=result.source,
        result='success' if result.success else 'failed',
        reason=result.reason,
        user=result.user,
    )


def _complete_successful_login(
    result: AuthResult,
    *,
    remember_requested: bool = False,
    next_url: object = None,
    confirm_issuer: int | None = None,
    confirm_plan: dict[str, object] | None = None,
    confirm_enrollment: str | None = None,
):
    user = result.user
    if user is None:
        raise RuntimeError('Successful authentication result is missing its user.')

    proof = result.local_credential_proof
    if result.source == 'database' and proof is None:
        raise AuthSessionError('Verified local credential proof is missing.')
    external_proof = result.external_credential_proof
    if result.source != 'database' and external_proof is None:
        raise AuthSessionError('Verified external credential proof is missing.')
    primary_generation = proof.generation if proof is not None else user.auth_session_version

    # A primary-credential-only result may NOT invalidate the previous login.
    # Every required factor must be verified before generation issuance (#3121).
    decision = mfa_decision(user)
    if decision.gate in (MfaGate.CHALLENGE, MfaGate.ENROLLMENT_REQUIRED):
        if confirm_issuer is None and confirm_plan is None and confirm_enrollment is None:
            session.clear()
        elif decision.gate == MfaGate.ENROLLMENT_REQUIRED:
            raise AuthSessionError('Complete authenticator enrollment before confirming this decision.')
        pending_context = {
            'user_id': user.id,
            'source': result.source,
            'version': primary_generation,
            'remember': bool(remember_requested),
            'next_url': safe_next_url(next_url),
            'expires_at': datetime.now(UTC).timestamp() + MFA_CHALLENGE_TTL_SECONDS,
            'attempts': 0,
        }
        if external_proof is not None:
            pending_context.update(
                {
                    'provider_id': external_proof.provider_id,
                    'provider_revision': external_proof.revision,
                    'provider_link_id': external_proof.link_id,
                }
            )
        if confirm_issuer is not None:
            pending_context['confirm_issuer'] = confirm_issuer
        if confirm_plan is not None:
            pending_context['confirm_plan'] = confirm_plan
        if confirm_enrollment is not None:
            pending_context['confirm_enrollment'] = confirm_enrollment
        session[MFA_PENDING_SESSION_KEY] = pending_context
        return redirect(url_for('auth.mfa_challenge'))
    from app.infrastructure_automation.inventory_maker_identity import capture_for_rotation, restore_after_rotation

    draft = capture_for_rotation(confirm_plan, user.id)
    remember_requested = bool(remember_requested and read_session_policy().regular_remember)
    issued_session_version = record_successful_authentication(
        user,
        source=result.source,
        client_ip=_client_ip(),
        local_credential_proof=proof,
        external_credential_proof=external_proof,
    )

    establish_authenticated_session(
        user,
        source=result.source,
        remember_requested=remember_requested,
        issued_session_version=issued_session_version,
    )
    if draft is not None:
        restore_after_rotation(draft, user.id, issued_session_version)
    if getattr(user, 'must_change_password', False) is True:
        return redirect(url_for('settings.initial_password'))
    return redirect(safe_next_url(next_url) or url_for('welcome.index'))


def _issuer_return_url(connection_id: int) -> str:
    return url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        _anchor='automation-issuer-setup-entry',
    )


def _issuer_confirmation_available() -> bool:
    return (
        current_app.config.get('APP_ENV') == 'development'
        and os.getenv('APP_ENV') == 'development'
        and os.getenv('KAORI_DEV_VSCODE_NATIVE') == '1'
    )


def _active_local_issuer_checker() -> bool:
    if not (
        current_user.is_authenticated
        and current_user.is_active
        and current_user.is_super_admin
        and current_user.auth_source == 'database'
    ):
        return False
    try:
        user_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
    except (TypeError, ValueError):
        return False
    return generation is not None and (user_id, generation) == (current_user.id, current_user.auth_session_version)


def _valid_enrollment_confirmation(value: object) -> bool:
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _enrollment_return_url(deployment_ref: str) -> str:
    return url_for('platform_operations.infrastructure_automation.issuer_setup', deployment_ref=deployment_ref)


def _active_local_enrollment_participant(deployment_ref: str) -> bool:
    # Reauthenticate only a current local account already entitled to the
    # exact signed enrollment surface; this never grants permission.
    if not (
        _issuer_confirmation_available()
        and _valid_enrollment_confirmation(deployment_ref)
        and current_user.is_authenticated
        and current_user.is_active
        and current_user.auth_source == 'database'
        and current_user.has_permission('integrations.manage')
        and current_user.has_permission('secrets_pki.view')
    ):
        return False
    try:
        user_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
    except (TypeError, ValueError):
        return False
    if generation is None or (user_id, generation) != (current_user.id, current_user.auth_session_version):
        return False
    from app.secrets_pki.issuer_web import issuer_enrollment_confirmation_available

    return issuer_enrollment_confirmation_available(deployment_ref)


def _valid_plan_confirmation(value: object) -> bool:
    return (
        type(value) is dict
        and (
            set(value) == {'connection_id', 'fingerprint'}
            or (
                set(value) == {'connection_id', 'fingerprint', 'purpose', 'host_id'}
                and value['purpose'] == 'host_access_reference_review'
                and type(value['host_id']) is str
                and re.fullmatch(r'[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}', value['host_id'])
                is not None
            )
            or (
                set(value) == {'connection_id', 'fingerprint', 'purpose', 'import_id'}
                and value['purpose'] == 'ssh_import_review'
                and type(value['import_id']) is int
                and 0 < value['import_id'] < 10**18
            )
            or (
                set(value) == {'connection_id', 'fingerprint', 'purpose'}
                and value['purpose']
                in (
                    'combined_technical_review',
                    'native_source_setup_review',
                    'native_five_key_review',
                    'native_dns_policy_review',
                    'native_full_artifact_review',
                    'access_checker_review',
                    'runtime_preparation_review',
                    'preflight_prerequisite_review',
                    'inventory_snapshot_review',
                )
            )
        )
        and type(value['connection_id']) is int
        and 0 < value['connection_id'] < 1_000_000_000
        and type(value['fingerprint']) is str
        and re.fullmatch(r'[a-f0-9]{64}', value['fingerprint']) is not None
    )


def _plan_return_url(value: dict[str, object]) -> str:
    if not _valid_plan_confirmation(value):
        raise ValueError('Invalid Plan confirmation context.')
    if value.get('purpose') == 'inventory_snapshot_review':
        return url_for(
            'platform_operations.infrastructure_automation.index',
            tab='inventory',
            connection_id=value['connection_id'],
            inventory_confirm_ref=value['fingerprint'],
        )
    if value.get('purpose') == 'preflight_prerequisite_review':
        return url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=value['connection_id'],
            preflight_ref=value['fingerprint'],
            _anchor='automation-preflight-prerequisites',
        )
    if value.get('purpose') == 'ssh_import_review':
        return url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=value['connection_id'],
            ssh_import_event=value['import_id'],
            ssh_import_ref=value['fingerprint'],
        )
    if value.get('purpose') == 'host_access_reference_review':
        return url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=value['connection_id'],
            access_reference_host=value['host_id'],
            access_reference_ref=value['fingerprint'],
        )
    if value.get('purpose') == 'runtime_preparation_review':
        return url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=value['connection_id'],
            runtime_review='1',
            runtime_review_ref=value['fingerprint'],
        )
    if value.get('purpose') == 'access_checker_review':
        return url_for(
            'platform_operations.infrastructure_automation_hosts.access_checker',
            connection_id=value['connection_id'],
            review_ref=value['fingerprint'],
        )
    if value.get('purpose') in (
        'native_source_setup_review',
        'native_five_key_review',
        'native_dns_policy_review',
        'native_full_artifact_review',
    ):
        return url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=value['connection_id'],
            technical_review='1',
        )
    if value.get('purpose') == 'combined_technical_review':
        return url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=value['connection_id'],
            technical_review='1',
            review_ref=value['fingerprint'],
        )
    return url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=value['connection_id'],
        review_plan=value['fingerprint'],
        _anchor='kubespray-plan-review',
    )


def _plan_confirmation_available() -> bool:
    from app.infrastructure_automation.security_review import local_security_review_enabled

    return local_security_review_enabled()


def _active_local_plan_participant() -> bool:
    if not (
        current_user.is_authenticated
        and current_user.is_active
        and current_user.auth_source == 'database'
        and all(current_user.has_permission(key) for key in ('integrations.manage', 'inventory.view', 'jobs.execute'))
    ):
        return False
    try:
        user_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
    except (TypeError, ValueError):
        return False
    return generation is not None and (user_id, generation) == (current_user.id, current_user.auth_session_version)


def _active_combined_review_participant(value: dict[str, object]) -> bool:
    if value.get('purpose') in ('native_five_key_review', 'native_dns_policy_review', 'native_full_artifact_review'):
        from app.infrastructure_automation.managed_native_key_review import _CHECKER_REQUIRED, _OWNER_REQUIRED
        from app.infrastructure_automation.remote_job_review import review_enabled

        # Preliminary identity step only. The exact guard and committed role
        # are requalified by confirmation_ref and locked approval service.
        return review_enabled() and any(
            all(current_user.has_permission(key) for key in required)
            for required in (_OWNER_REQUIRED, _CHECKER_REQUIRED)
        )
    if value.get('purpose') == 'native_source_setup_review':
        from app.infrastructure_automation.managed_native_setup_review import _REQUIRED
        from app.infrastructure_automation.remote_job_review import review_enabled

        return review_enabled() and all(current_user.has_permission(key) for key in _REQUIRED)
    if value.get('purpose') != 'combined_technical_review':
        return True
    from app.infrastructure_automation.remote_job_review import review_enabled

    return review_enabled() and all(
        current_user.has_permission(key)
        for key in (
            'jobs.view',
            'secrets_pki.view',
            'secrets_pki.use_automation_credential',
        )
    )


def _plan_review_kind(value: dict[str, object]) -> str | None:
    return {
        'combined_technical_review': 'combined',
        'native_source_setup_review': 'native-setup',
        'native_five_key_review': 'native-keys',
        'native_dns_policy_review': 'native-dns',
        'native_full_artifact_review': 'native-full-artifact',
        'access_checker_review': 'access',
        'runtime_preparation_review': 'runtime',
        'host_access_reference_review': 'reference',
        'ssh_import_review': 'ssh-import',
        'preflight_prerequisite_review': 'prerequisites',
        'inventory_snapshot_review': 'inventory-request',
    }.get(value.get('purpose'))


def _active_confirmation_participant(value: dict[str, object]) -> bool:
    if value.get('purpose') == 'inventory_snapshot_review':
        if not (
            current_user.is_authenticated
            and current_user.is_active
            and current_user.auth_source == 'database'
            and all(current_user.has_permission(p) for p in ('integrations.manage', 'inventory.view'))
        ):
            return False
        try:
            user_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
        except (TypeError, ValueError):
            return False
        return generation is not None and (user_id, generation) == (current_user.id, current_user.auth_session_version)
    if value.get('purpose') == 'ssh_import_review':
        from app.access.rbac.policy import is_local_break_glass

        if (
            not current_user.is_authenticated
            or not is_local_break_glass(current_user)
            or current_user.username != 'super'
        ):
            return False
    if value.get('purpose') in ('host_access_reference_review', 'ssh_import_review'):
        if not (
            current_user.is_authenticated
            and current_user.is_active
            and current_user.auth_source == 'database'
            and all(
                current_user.has_permission(key)
                for key in ('integrations.manage', 'inventory.view', 'secrets_pki.view')
            )
        ):
            return False
        try:
            user_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
        except (TypeError, ValueError):
            return False
        return generation is not None and (user_id, generation) == (current_user.id, current_user.auth_session_version)
    if value.get('purpose') == 'preflight_prerequisite_review':
        from app.infrastructure_automation.remote_job_review import review_enabled

        return (
            _active_local_plan_participant()
            and review_enabled()
            and all(
                current_user.has_permission(key)
                for key in ('secrets_pki.view', 'secrets_pki.use_automation_credential')
            )
        )
    if value.get('purpose') == 'runtime_preparation_review':
        from app.infrastructure_automation.remote_activation_request import review_enabled

        return (
            _active_local_plan_participant()
            and review_enabled()
            and all(
                current_user.has_permission(key)
                for key in ('secrets_pki.view', 'secrets_pki.use_automation_credential')
            )
        )
    if value.get('purpose') != 'access_checker_review':
        return _active_local_plan_participant() and _active_combined_review_participant(value)
    from app.infrastructure_automation.security_review import LOCAL_SUPER_CHECKER_PERMISSIONS

    if not (
        current_user.is_authenticated
        and current_user.is_active
        and current_user.auth_source == 'database'
        and all(current_user.has_permission(key) for key in LOCAL_SUPER_CHECKER_PERMISSIONS)
    ):
        return False
    try:
        user_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
    except (TypeError, ValueError):
        return False
    return generation is not None and (user_id, generation) == (current_user.id, current_user.auth_session_version)


def _review_confirmation_matches(value: dict[str, object]) -> bool:
    if value.get('purpose') == 'inventory_snapshot_review':
        from app.infrastructure_automation.inventory_maker_identity import confirmation_matches

        return confirmation_matches(value['connection_id'], value['fingerprint'], current_user)
    if value.get('purpose') == 'preflight_prerequisite_review':
        from app.infrastructure_automation.preflight_identity import prerequisite_confirmation_ref

        return prerequisite_confirmation_ref(value['connection_id'], current_user) == value['fingerprint']
    if value.get('purpose') == 'ssh_import_review':
        from app.infrastructure_automation.ssh_import_review import import_confirmation_ref

        return import_confirmation_ref(value['connection_id'], value['import_id'], current_user) == value['fingerprint']
    if value.get('purpose') == 'native_full_artifact_review':
        from app.infrastructure_automation.managed_native_full_artifact_review import confirmation_ref

        return confirmation_ref(value['connection_id'], current_user) == value['fingerprint']
    if value.get('purpose') == 'native_dns_policy_review':
        from app.infrastructure_automation.managed_native_dns_policy_review import confirmation_ref

        return confirmation_ref(value['connection_id'], current_user) == value['fingerprint']
    if value.get('purpose') == 'native_five_key_review':
        from app.infrastructure_automation.managed_native_key_review import confirmation_ref

        return confirmation_ref(value['connection_id'], current_user) == value['fingerprint']
    if value.get('purpose') == 'native_source_setup_review':
        from app.infrastructure_automation.managed_native_setup_review import confirmation_ref

        return confirmation_ref(value['connection_id'], current_user) == value['fingerprint']
    if value.get('purpose') == 'combined_technical_review':
        from app.infrastructure_automation.remote_combined_technical_review_ui import combined_confirmation_ref

        return combined_confirmation_ref(value['connection_id'], current_user) == value['fingerprint']
    if value.get('purpose') == 'host_access_reference_review':
        from app.infrastructure_automation.host_access_binding import reference_confirmation_ref

        return (
            reference_confirmation_ref(value['connection_id'], value['host_id'], current_user) == value['fingerprint']
        )
    if value.get('purpose') == 'preflight_prerequisite_review':
        from app.infrastructure_automation.remote_job_review import review_enabled

        return (
            _active_local_plan_participant()
            and review_enabled()
            and all(
                current_user.has_permission(key)
                for key in ('secrets_pki.view', 'secrets_pki.use_automation_credential')
            )
        )
    if value.get('purpose') == 'runtime_preparation_review':
        from app.infrastructure_automation.remote_activation_request import runtime_confirmation_ref

        return runtime_confirmation_ref(value['connection_id'], current_user) == value['fingerprint']
    if value.get('purpose') != 'access_checker_review':
        return True
    from app.infrastructure_automation.access_review_inbox import access_confirmation_ref

    return access_confirmation_ref(value['connection_id'], current_user) == value['fingerprint']


def _review_confirmation_changed(value: dict[str, object]):
    if value.get('purpose') == 'inventory_snapshot_review':
        return redirect(_plan_return_url(value), code=303)
    queue_transient_feedback(
        status='warning',
        title='Review Queue Changed',
        message='Review the current records before confirming your identity. Nothing was changed.',
    )
    if value.get('purpose') == 'preflight_prerequisite_review':
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation.index',
                tab='plans',
                connection_id=value['connection_id'],
                _anchor='automation-preflight-prerequisites',
            ),
            code=303,
        )
    if value.get('purpose') == 'ssh_import_review':
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation.index',
                tab='plans',
                connection_id=value['connection_id'],
                ssh_import_event=value['import_id'],
            ),
            code=303,
        )
    if value.get('purpose') == 'host_access_reference_review':
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation.index',
                tab='plans',
                connection_id=value['connection_id'],
                access_reference_host=value['host_id'],
            ),
            code=303,
        )
    if value.get('purpose') == 'runtime_preparation_review':
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation.index',
                tab='plans',
                connection_id=value['connection_id'],
                runtime_review='1',
            ),
            code=303,
        )
    if value.get('purpose') in (
        'combined_technical_review',
        'native_source_setup_review',
        'native_five_key_review',
        'native_dns_policy_review',
        'native_full_artifact_review',
    ):
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation.index',
                tab='plans',
                connection_id=value['connection_id'],
                technical_review='1',
            ),
            code=303,
        )
    return redirect(
        url_for(
            'platform_operations.infrastructure_automation_hosts.access_checker',
            connection_id=value['connection_id'],
        ),
        code=303,
    )


@auth_bp.route('/login', methods=['GET', 'POST'])
@limiter.limit(
    lambda: current_app.config.get('AUTH_LOGIN_RATE_LIMIT', '5 per minute'),
    methods=['POST'],
)
def login():
    readiness = check_authentication_database_readiness()
    if not readiness.ready:
        # The setup page explains the database state directly.  Remove stale
        # authentication flashes so a fresh-database condition never appears
        # as several unrelated login failures.
        session.pop('_flashes', None)
        return (
            render_template(
                'access/authentication/setup_required.html',
                readiness=readiness,
            ),
            503,
        )

    confirm_values = request.args.getlist('confirm_issuer')
    plan_values = request.args.getlist('confirm_plan')
    enrollment_values = request.args.getlist('confirm_enrollment')
    plan_refs = request.args.getlist('plan_ref')
    review_kinds = request.args.getlist('review_kind')
    review_hosts = request.args.getlist('review_host')
    review_imports = request.args.getlist('review_import')
    if (
        review_kinds == ['ssh-import']
        and (len(review_imports) != 1 or re.fullmatch(r'[1-9][0-9]{0,17}', review_imports[0]) is None)
    ) or (review_imports and review_kinds != ['ssh-import']):
        abort(400)
    if (review_kinds == ['reference'] and len(review_hosts) != 1) or (review_hosts and review_kinds != ['reference']):
        abort(400)
    if review_kinds and (
        review_kinds
        not in (
            ['combined'],
            ['native-setup'],
            ['native-keys'],
            ['native-dns'],
            ['native-full-artifact'],
            ['access'],
            ['runtime'],
            ['reference'],
            ['ssh-import'],
            ['prerequisites'],
            ['inventory-request'],
        )
        or not plan_values
        or confirm_values
        or enrollment_values
    ):
        abort(400)
    confirm_issuer = None
    confirm_plan = None
    confirm_enrollment = None
    if (
        (confirm_values and (plan_values or plan_refs or enrollment_values))
        or (plan_refs and not plan_values)
        or (enrollment_values and (plan_values or plan_refs))
    ):
        abort(400)
    if plan_values:
        if not _plan_confirmation_available():
            abort(404)
        if len(plan_values) != 1 or len(plan_refs) != 1 or re.fullmatch(r'[1-9][0-9]{0,8}', plan_values[0]) is None:
            abort(400)
        confirm_plan = {'connection_id': int(plan_values[0]), 'fingerprint': plan_refs[0]}
        if review_kinds:
            confirm_plan['purpose'] = {
                'access': 'access_checker_review',
                'runtime': 'runtime_preparation_review',
                'combined': 'combined_technical_review',
                'native-setup': 'native_source_setup_review',
                'native-keys': 'native_five_key_review',
                'native-dns': 'native_dns_policy_review',
                'native-full-artifact': 'native_full_artifact_review',
                'reference': 'host_access_reference_review',
                'ssh-import': 'ssh_import_review',
                'prerequisites': 'preflight_prerequisite_review',
                'inventory-request': 'inventory_snapshot_review',
            }[review_kinds[0]]
        if review_hosts:
            confirm_plan['host_id'] = review_hosts[0]
        if review_imports:
            confirm_plan['import_id'] = int(review_imports[0])
        if not _valid_plan_confirmation(confirm_plan):
            abort(400)
        if not current_user.is_authenticated:
            return redirect(url_for('auth.login', next=_plan_return_url(confirm_plan)))
        if not _active_confirmation_participant(confirm_plan):
            abort(403)
        if not _review_confirmation_matches(confirm_plan):
            return _review_confirmation_changed(confirm_plan)
    elif confirm_values:
        if not _issuer_confirmation_available():
            abort(404)
        if len(confirm_values) != 1 or re.fullmatch(r'[1-9][0-9]{0,8}', confirm_values[0]) is None:
            abort(400)
        confirm_issuer = int(confirm_values[0])
        if not current_user.is_authenticated:
            return redirect(url_for('auth.login', next=_issuer_return_url(confirm_issuer)))
        if not _active_local_issuer_checker():
            abort(403)
    elif enrollment_values:
        if not _issuer_confirmation_available():
            abort(404)
        if len(enrollment_values) != 1 or not _valid_enrollment_confirmation(enrollment_values[0]):
            abort(400)
        confirm_enrollment = enrollment_values[0]
        if not current_user.is_authenticated:
            return redirect(url_for('auth.login', next=_enrollment_return_url(confirm_enrollment)))
        if not _active_local_enrollment_participant(confirm_enrollment):
            abort(403)
    elif current_user.is_authenticated:
        return redirect(safe_next_url(request.args.get('next')) or url_for('welcome.index'))

    confirmation_return = (
        _plan_return_url(confirm_plan)
        if confirm_plan is not None
        else _issuer_return_url(confirm_issuer)
        if confirm_issuer is not None
        else _enrollment_return_url(confirm_enrollment)
        if confirm_enrollment is not None
        else None
    )
    confirming = confirmation_return is not None
    try:
        bot_state = bot_policy_state()
    except BotConfigurationError:
        return 'Authentication protection is temporarily unavailable.', 503

    form = LoginForm()
    if confirmation_return is not None:
        form.submit.label.text = 'Confirm Identity'
        form.next.data = confirmation_return
        if request.method == 'GET':
            form.username.data = current_user.username
    elif request.method == 'GET':
        form.next.data = safe_next_url(request.args.get('next')) or ''
    if form.validate_on_submit():
        if confirming and form.username.data != current_user.username:
            abort(403)
        if not bot_token_verified(request.form.get('cf-turnstile-response'), bot_state):
            record_authentication_activity(
                action='login',
                username=str(form.username.data or ''),
                source='credentials',
                result='failed',
                reason='bot_challenge_failed',
            )
            queue_transient_feedback(
                status='error',
                title='Sign-in verification failed',
                message='Complete the security challenge and try again.',
            )
            return redirect(
                url_for(
                    'auth.login',
                    confirm_plan=confirm_plan['connection_id'],
                    plan_ref=confirm_plan['fingerprint'],
                    review_kind=_plan_review_kind(confirm_plan),
                    review_host=confirm_plan.get('host_id'),
                    review_import=confirm_plan.get('import_id'),
                )
                if confirm_plan is not None
                else url_for('auth.login', confirm_enrollment=confirm_enrollment)
                if confirm_enrollment is not None
                else url_for('auth.login', confirm_issuer=confirm_issuer)
            )
        username = form.username.data or ''
        password = form.password.data or ''
        try:
            protection = check_login_request(username)
            if protection.origin_over_budget:
                record_identity_budget_observation(enforced=protection.blocked, origin=True)
            elif protection.over_budget:
                record_identity_budget_observation(enforced=protection.blocked)
            if protection.blocked:
                result = AuthResult(False, 'rate_limited', source='credentials')
            else:
                result = authenticate(username, password, protection=protection)
        except (SQLAlchemyError, ValueError, TypeError, LoginProtectionUnavailable):
            rollback_authentication_attempt()
            return DATABASE_UNAVAILABLE_MESSAGE, 503, {'Cache-Control': 'no-store'}

        if result.success and result.user:
            if confirming and not (
                result.source == 'database'
                and result.user.id == current_user.id
                and result.local_credential_proof is not None
                and result.local_credential_proof.generation == current_user.auth_session_version
            ):
                abort(403)
            if confirm_plan is not None and not _review_confirmation_matches(confirm_plan):
                return _review_confirmation_changed(confirm_plan)
            try:
                context = (
                    {'confirm_plan': confirm_plan}
                    if confirm_plan is not None
                    else {'confirm_issuer': confirm_issuer}
                    if confirm_issuer is not None
                    else {'confirm_enrollment': confirm_enrollment}
                    if confirm_enrollment is not None
                    else {}
                )
                response = _complete_successful_login(
                    result,
                    remember_requested=not confirming and bool(form.remember.data),
                    next_url=confirmation_return or form.next.data,
                    **context,
                )
            except SQLAlchemyError:
                rollback_authentication_attempt()
                result = AuthResult(
                    False,
                    'database_unavailable',
                    source=result.source,
                    user=result.user,
                    message=DATABASE_UNAVAILABLE_MESSAGE,
                )
            except AuthSessionError:
                rollback_authentication_attempt()
                result = AuthResult(
                    False,
                    'access_not_permitted',
                    source=result.source,
                    user=result.user,
                    message=ACCESS_NOT_PERMITTED_MESSAGE,
                )
            else:
                # Do not write a successful sign-in event for primary-auth-only
                # pending challenges. Audit success only after factor completion.
                if MFA_PENDING_SESSION_KEY not in session:
                    _record_result(username, result)
                return response

        if not protection.blocked:
            _record_result(username, result)
        message = credential_failure_message(result)
        queue_transient_feedback(
            status='error',
            title='Identity confirmation failed' if confirmation_return else 'Sign-in failed',
            message=message,
        )

    sso_provider_rows = [
        {'record': provider, 'definition': provider_definition(provider.provider_key)}
        for provider in (enabled_sso_providers() if confirmation_return is None else ())
    ]
    return render_template(
        'access/authentication/index.html',
        form=form,
        sso_provider_rows=sso_provider_rows,
        bot_state=bot_state,
        confirmation_return=confirmation_return,
        confirm_plan=confirm_plan,
        confirm_enrollment=confirm_enrollment,
    )


@auth_bp.route('/sso/<provider_key>/bot', methods=['GET', 'POST'])
@limiter.limit('5 per minute', methods=['POST'])
def sso_bot_challenge(provider_key: str):
    """Require a fresh server-verified challenge before entering external SSO."""
    if current_user.is_authenticated:
        return redirect(url_for('welcome.index'))
    try:
        bot_state = bot_policy_state()
    except BotConfigurationError:
        return 'Authentication protection is temporarily unavailable.', 503
    next_url = safe_next_url(request.values.get('next'))
    if not bot_state.enabled:
        return redirect(url_for('auth.sso_start', provider_key=provider_key, next=next_url))
    error = None
    if request.method == 'POST':
        try:
            validate_csrf(request.form.get('csrf_token'))
        except ValidationError:
            return 'Invalid request.', 400
        if bot_token_verified(request.form.get('cf-turnstile-response'), bot_state):
            session[SSO_BOT_GRANT_KEY] = {
                'provider_key': provider_key,
                'next_url': next_url,
                'verified_at': datetime.now(UTC).timestamp(),
            }
            return redirect(url_for('auth.sso_start', provider_key=provider_key, next=next_url))
        error = 'Complete the security challenge and try again.'
        record_authentication_activity(
            action='login',
            username=provider_key,
            source='sso',
            result='failed',
            reason='bot_challenge_failed',
        )
    return render_template(
        'access/authentication/bot_challenge.html',
        bot_state=bot_state,
        provider_key=provider_key,
        next_url=next_url,
        error=error,
    )


@auth_bp.get('/sso/<provider_key>/start')
@limiter.limit(lambda: current_app.config.get('AUTH_SSO_RATE_LIMIT', '20 per minute'))
def sso_start(provider_key: str):
    if current_user.is_authenticated:
        return redirect(safe_next_url(request.args.get('next')) or url_for('welcome.index'))
    try:
        bot_state = bot_policy_state()
    except BotConfigurationError:
        return 'Authentication protection is temporarily unavailable.', 503
    bot_verified_at = None
    if bot_state.enabled:
        grant = session.pop(SSO_BOT_GRANT_KEY, None)
        now = datetime.now(UTC).timestamp()
        next_url = safe_next_url(request.args.get('next'))
        if (
            not isinstance(grant, dict)
            or grant.get('provider_key') != provider_key
            or grant.get('next_url') != next_url
            or type(grant.get('verified_at')) not in (int, float)
            or not 0 <= now - grant['verified_at'] <= SSO_BOT_GRANT_TTL_SECONDS
        ):
            return redirect(url_for('auth.sso_bot_challenge', provider_key=provider_key, next=next_url))
        bot_verified_at = grant['verified_at']

    try:
        provider = find_enabled_sso_provider(provider_key)
    except SsoProviderStoreError:
        queue_transient_feedback(
            status='error',
            title='Authentication unavailable',
            message=DATABASE_UNAVAILABLE_MESSAGE,
        )
        return redirect(url_for('auth.login'))
    if provider is None:
        record_authentication_activity(
            action='login',
            username=provider_key,
            source='sso',
            result='failed',
            reason='provider_unavailable',
        )
        queue_transient_feedback(
            status='error',
            title='SSO provider unavailable',
            message='The selected SSO provider is unavailable.',
        )
        return redirect(url_for('auth.login'))

    state = generate_state()
    try:
        adapter = get_browser_sso_adapter(provider.adapter_key)
    except SsoProviderError:
        record_authentication_activity(
            action='login',
            username=provider.key,
            source=provider.provider_key,
            result='failed',
            reason='provider_unavailable',
        )
        queue_transient_feedback(
            status='error',
            title='SSO provider unavailable',
            message='The selected SSO provider is unavailable.',
        )
        return redirect(url_for('auth.login'))

    nonce = generate_nonce() if adapter.requires_nonce else None
    redirect_uri = url_for('auth.sso_callback', provider_key=provider.key, _external=True)
    session[SSO_SESSION_KEY] = {
        'provider_id': provider.id,
        'provider_revision': provider.authentication_revision,
        'state_hash': state_fingerprint(state),
        'nonce': nonce,
        'started_at': datetime.now(UTC).timestamp(),
        'next_url': safe_next_url(request.args.get('next')),
        'bot_verified_at': bot_verified_at,
    }
    try:
        authorization_url = adapter.build_authorization_url(
            provider,
            redirect_uri=redirect_uri,
            state=state,
            nonce=nonce,
        )
    except SsoProviderError as exc:
        session.pop(SSO_SESSION_KEY, None)
        current_app.logger.warning('SSO start failed for provider %s: %s', provider.key, exc)
        record_authentication_activity(
            action='login',
            username=provider.key,
            source=provider.provider_key,
            result='failed',
            reason='provider_unavailable',
        )
        queue_transient_feedback(
            status='error',
            title='SSO configuration failed',
            message='The selected SSO provider is not configured correctly.',
        )
        return redirect(url_for('auth.login'))
    return redirect(authorization_url)


@auth_bp.get('/sso/<provider_key>/callback')
@limiter.limit(lambda: current_app.config.get('AUTH_SSO_RATE_LIMIT', '20 per minute'))
def sso_callback(provider_key: str):
    raw_flow = session.pop(SSO_SESSION_KEY, None)
    flow = raw_flow if isinstance(raw_flow, dict) else {}
    try:
        provider = find_enabled_sso_provider(provider_key)
    except SsoProviderStoreError:
        queue_transient_feedback(
            status='error',
            title='Authentication unavailable',
            message=DATABASE_UNAVAILABLE_MESSAGE,
        )
        return redirect(url_for('auth.login'))
    if provider is None:
        record_authentication_activity(
            action='login',
            username=provider_key,
            source='sso',
            result='failed',
            reason='provider_unavailable',
        )
        queue_transient_feedback(
            status='error',
            title='SSO provider unavailable',
            message='The selected SSO provider is unavailable.',
        )
        return redirect(url_for('auth.login'))
    try:
        adapter = get_browser_sso_adapter(provider.adapter_key)
    except SsoProviderError:
        record_authentication_activity(
            action='login',
            username=provider.key,
            source=provider.provider_key,
            result='failed',
            reason='provider_unavailable',
        )
        queue_transient_feedback(
            status='error',
            title='SSO provider unavailable',
            message='The selected SSO provider is unavailable.',
        )
        return redirect(url_for('auth.login'))

    supplied_state = request.args.get('state', '')
    flow_ttl_seconds = int(current_app.config.get('AUTH_SSO_FLOW_TTL_SECONDS', 600))
    try:
        callback_bot_state = bot_policy_state()
    except BotConfigurationError:
        return 'Authentication protection is temporarily unavailable.', 503
    if callback_bot_state.enabled:
        checked_at = flow.get('bot_verified_at')
        age = datetime.now(UTC).timestamp() - cast(float, checked_at) if type(checked_at) in (int, float) else -1
        if age < 0 or age > flow_ttl_seconds:
            return redirect(url_for('auth.login'))

    revision = flow.get('provider_revision')
    if (
        type(revision) is not int
        or revision != provider.authentication_revision
        or not sso_flow_is_valid(
            flow,
            provider_id=provider.id,
            supplied_state=supplied_state,
            now_timestamp=datetime.now(UTC).timestamp(),
            ttl_seconds=flow_ttl_seconds,
        )
    ):
        result = AuthResult(False, 'state_mismatch', source=provider.provider_key)
        _record_result(provider.key, result)
        queue_transient_feedback(
            status='error',
            title='SSO request expired',
            message='The SSO request expired or failed state validation. Start sign-in again.',
        )
        return redirect(url_for('auth.login'))

    provider_error = request.args.get('error')
    if provider_error:
        result = AuthResult(False, 'authorization_denied', source=provider.provider_key)
        _record_result(provider.key, result)
        queue_transient_feedback(
            status='warning',
            title='SSO sign-in cancelled',
            message='The external sign-in request was cancelled or denied.',
        )
        return redirect(url_for('auth.login'))

    code = request.args.get('code', '')
    if not code:
        result = AuthResult(False, 'authorization_code_missing', source=provider.provider_key)
        _record_result(provider.key, result)
        queue_transient_feedback(
            status='error',
            title='SSO callback incomplete',
            message='The SSO callback did not include an authorization code.',
        )
        return redirect(url_for('auth.login'))

    redirect_uri = url_for('auth.sso_callback', provider_key=provider.key, _external=True)
    try:
        identity = adapter.exchange_code(
            provider,
            code=code,
            redirect_uri=redirect_uri,
            expected_nonce=flow.get('nonce'),
        )
        result = enforce_login_admission(resolve_sso_identity(provider, identity, expected_revision=revision))
    except SsoProviderError:
        current_app.logger.warning('SSO callback failed for provider %s.', provider.key, exc_info=True)
        result = AuthResult(False, 'provider_unavailable', source=provider.provider_key)

    audit_username = identity.username if 'identity' in locals() else provider.key
    if result.success and result.user:
        try:
            response = _complete_successful_login(result, next_url=flow.get('next_url'))
        except SQLAlchemyError:
            result = AuthResult(
                False,
                'database_unavailable',
                source=result.source,
                user=result.user,
                message=DATABASE_UNAVAILABLE_MESSAGE,
            )
        except AuthSessionError:
            result = AuthResult(
                False,
                'access_not_permitted',
                source=result.source,
                user=result.user,
                message=ACCESS_NOT_PERMITTED_MESSAGE,
            )
        else:
            if MFA_PENDING_SESSION_KEY not in session:
                _record_result(audit_username, result)
            return response

    _record_result(audit_username, result)
    queue_transient_feedback(
        status='error',
        title='SSO sign-in failed',
        message=result.message or PROVIDER_UNAVAILABLE_MESSAGE,
    )
    return redirect(url_for('auth.login'))


def _pending_mfa_session_valid(pending: dict) -> bool:
    """Keep the original fail-closed pending-factor type, TTL and attempt guards."""
    expires_at = pending.get('expires_at')
    return not (
        type(pending.get('user_id')) is not int
        or type(pending.get('version')) is not int
        or pending.get('version', 0) < 1
        or type(expires_at) not in (int, float)
        or not isfinite(cast(float, expires_at))
        or cast(float, expires_at) <= datetime.now(UTC).timestamp()
        or type(pending.get('attempts')) is not int
        or not 0 <= pending.get('attempts', 0) < 5
    )


@auth_bp.route('/mfa', methods=['GET', 'POST'])
@limiter.limit('5 per minute', methods=['POST'])
def mfa_challenge():
    """Restricted second-factor challenge: no Flask-Login until proof succeeds."""
    raw = session.get(MFA_PENDING_SESSION_KEY)
    pending = raw if isinstance(raw, dict) else {}
    if not _pending_mfa_session_valid(pending):
        session.pop(MFA_PENDING_SESSION_KEY, None)
        plan = pending.get('confirm_plan')
        if (
            _valid_plan_confirmation(plan)
            and plan.get('purpose')
            in (
                'combined_technical_review',
                'native_source_setup_review',
                'native_five_key_review',
                'native_dns_policy_review',
                'native_full_artifact_review',
                'access_checker_review',
                'runtime_preparation_review',
                'host_access_reference_review',
                'ssh_import_review',
                'preflight_prerequisite_review',
                'inventory_snapshot_review',
            )
            and pending.get('confirm_issuer') is None
            and pending.get('confirm_enrollment') is None
            and pending.get('source') == 'database'
            and _plan_confirmation_available()
            and session.get('_user_id') == f'{pending.get("user_id")}:{pending.get("version")}'
            and _active_confirmation_participant(plan)
            and pending.get('next_url') == _plan_return_url(plan)
        ):
            if not _review_confirmation_matches(plan):
                return _review_confirmation_changed(plan)
            return redirect(
                url_for(
                    'auth.login',
                    confirm_plan=plan['connection_id'],
                    plan_ref=plan['fingerprint'],
                    review_kind=_plan_review_kind(plan),
                    review_host=plan.get('host_id'),
                    review_import=plan.get('import_id'),
                )
            )
        enrollment = pending.get('confirm_enrollment')
        if (
            _valid_enrollment_confirmation(enrollment)
            and pending.get('confirm_issuer') is None
            and pending.get('confirm_plan') is None
            and pending.get('source') == 'database'
            and session.get('_user_id') == f'{pending.get("user_id")}:{pending.get("version")}'
            and _active_local_enrollment_participant(enrollment)
            and pending.get('next_url') == _enrollment_return_url(enrollment)
        ):
            return redirect(url_for('auth.login', confirm_enrollment=enrollment))
        return redirect(url_for('auth.login'))

    confirm_issuer = pending.get('confirm_issuer')
    confirm_plan = pending.get('confirm_plan')
    confirm_enrollment = pending.get('confirm_enrollment')
    if confirm_plan is not None and (
        confirm_issuer is not None
        or confirm_enrollment is not None
        or not _plan_confirmation_available()
        or not _valid_plan_confirmation(confirm_plan)
        or not _active_confirmation_participant(confirm_plan)
        or session.get('_user_id') != f'{pending["user_id"]}:{pending["version"]}'
        or pending.get('source') != 'database'
        or pending.get('next_url') != _plan_return_url(confirm_plan)
    ):
        session.pop(MFA_PENDING_SESSION_KEY, None)
        abort(403)
    if confirm_plan is not None and not _review_confirmation_matches(confirm_plan):
        session.pop(MFA_PENDING_SESSION_KEY, None)
        return _review_confirmation_changed(confirm_plan)
    if confirm_issuer is not None and (
        confirm_enrollment is not None
        or not _issuer_confirmation_available()
        or type(confirm_issuer) is not int
        or not 0 < confirm_issuer < 1_000_000_000
        or not _active_local_issuer_checker()
        or session.get('_user_id') != f'{pending["user_id"]}:{pending["version"]}'
        or pending.get('source') != 'database'
        or pending.get('next_url') != _issuer_return_url(confirm_issuer)
    ):
        session.pop(MFA_PENDING_SESSION_KEY, None)
        abort(403)

    if confirm_enrollment is not None and (
        not _valid_enrollment_confirmation(confirm_enrollment)
        or not _active_local_enrollment_participant(confirm_enrollment)
        or session.get('_user_id') != f'{pending["user_id"]}:{pending["version"]}'
        or pending.get('source') != 'database'
        or pending.get('next_url') != _enrollment_return_url(confirm_enrollment)
    ):
        session.pop(MFA_PENDING_SESSION_KEY, None)
        abort(403)

    external_proof = parse_external_credential_proof(pending)
    if pending.get('source') != 'database' and external_proof is None:
        session.pop(MFA_PENDING_SESSION_KEY, None)
        return redirect(url_for('auth.login'))
    user = load_pending_mfa_user(pending['user_id'])
    if (
        user is None
        or not user.is_active
        or str(user.auth_source) != str(pending.get('source'))
        or user.auth_session_version != pending.get('version')
    ):
        session.pop(MFA_PENDING_SESSION_KEY, None)
        return redirect(url_for('auth.login'))
    try:
        decision = mfa_decision(user)
    except (SQLAlchemyError, CredentialEncryptionError, MfaPolicyError):
        rollback_authentication_attempt()
        session.pop(MFA_PENDING_SESSION_KEY, None)
        return redirect(url_for('auth.login'))
    if decision.gate not in (MfaGate.CHALLENGE, MfaGate.ENROLLMENT_REQUIRED):
        session.pop(MFA_PENDING_SESSION_KEY, None)
        return redirect(url_for('auth.login'))

    form = MfaChallengeForm()
    if decision.gate == MfaGate.ENROLLMENT_REQUIRED:
        if confirm_issuer is not None or confirm_plan is not None or confirm_enrollment is not None:
            session.pop(MFA_PENDING_SESSION_KEY, None)
            abort(403, description='Complete authenticator enrollment before confirming this decision.')
        return pending_enrollment_response(user, pending, form, external_proof)
    error = None
    if form.validate_on_submit():
        # Failed attempts are bounded in the signed pending-auth cookie as
        # well as the shared server-side request limiter.
        pending['attempts'] += 1
        session[MFA_PENDING_SESSION_KEY] = pending
        from app.infrastructure_automation.inventory_maker_identity import capture_for_rotation, restore_after_rotation

        draft = capture_for_rotation(confirm_plan, user.id)
        try:
            admission = complete_pending_mfa_login(
                user,
                str(form.verification_code.data or ''),
                source=str(pending['source']),
                window=PendingMfaWindow(expected_generation=pending['version'], expires_at=pending['expires_at']),
                enrollment=False,
                remember_requested=bool(pending.get('remember')),
                client_ip=_client_ip(),
                external_credential_proof=external_proof,
            )
        except MfaVerificationError:
            error = 'The verification code was not accepted.'
            record_authentication_activity(
                action='login',
                username=user.username,
                source=str(pending['source']),
                result='failed',
                reason='mfa_challenge_failed',
                user=user,
            )
        except (SQLAlchemyError, CredentialEncryptionError, AuthSessionError, MfaPolicyError):
            error = 'Authentication is temporarily unavailable.'
        else:
            try:
                _establish_pending_mfa_session(user, admission, source=str(pending['source']))
                if draft is not None:
                    restore_after_rotation(draft, user.id, admission.generation)
            except (SQLAlchemyError, AuthSessionError):
                clear_authenticated_session()
                return redirect(url_for('auth.login'))
            if getattr(user, 'must_change_password', False) is True:
                return redirect(url_for('settings.initial_password'))
            return redirect(safe_next_url(pending.get('next_url')) or url_for('welcome.index'))

    return render_template(
        'access/authentication/mfa_challenge.html',
        form=form,
        error=error,
        confirm_issuer=confirm_issuer,
        confirm_plan=confirm_plan,
        confirm_enrollment=confirm_enrollment,
    )


def _session_lifecycle_payload(deadlines: SessionDeadlines, policy: SessionPolicy):
    return jsonify(deadlines.payload(datetime.now(UTC), policy)), 200, {'Cache-Control': 'no-store'}


@auth_bp.get('/session/status')
@login_required
def session_status():
    """A passive read; polling and visibility checks never refresh the session."""
    deadlines = getattr(g, 'kaori_session_deadlines', None)
    policy = getattr(g, 'kaori_session_policy', None)
    if not isinstance(deadlines, SessionDeadlines) or not isinstance(policy, SessionPolicy):
        return jsonify({'status': 'reauthentication_required'}), 401, {'Cache-Control': 'no-store'}
    return _session_lifecycle_payload(deadlines, policy)


@auth_bp.post('/session/activity')
@login_required
def session_activity():
    """Record a deliberate authenticated interaction, not a periodic heartbeat."""
    try:
        validate_csrf(request.headers.get('X-CSRFToken') or request.form.get('csrf_token'))
    except ValidationError:
        abort(400)

    user = cast(User, current_user._get_current_object())
    policy = getattr(g, 'kaori_session_policy', None)
    try:
        user_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
        if generation is None or user_id != user.id or not isinstance(policy, SessionPolicy):
            abort(401)
        if not refresh_activity(user, generation, policy, datetime.now(UTC)):
            abort(401)
        if user.auth_session_version != generation:
            abort(401)
        deadlines = session_deadlines(user, policy, datetime.now(UTC))
        if not isinstance(deadlines, SessionDeadlines):
            abort(401)
        return _session_lifecycle_payload(deadlines, policy)
    except SQLAlchemyError:
        rollback_authentication_attempt()
        return jsonify({'status': 'authentication_unavailable'}), 503, {'Cache-Control': 'no-store'}
    except (TypeError, ValueError):
        abort(401)


@auth_bp.route('/logout', methods=['POST'])
@login_required
def logout():
    try:
        validate_csrf(request.form.get('csrf_token'))
    except ValidationError:
        abort(400)
    user = cast(User, current_user._get_current_object())
    source = str(session.get('auth_source') or user.last_auth_source or user.auth_source or 'database')
    try:
        user_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
        if generation is None or user_id != user.id:
            abort(401)
        commit_logout(
            user=user,
            generation=generation,
            source=source,
        )
    except SQLAlchemyError:
        logout_user()
        clear_authenticated_session()
        return (
            'Local session cleared; server-side revocation could not be confirmed.',
            503,
            {'Cache-Control': 'no-store'},
        )
    logout_user()
    clear_authenticated_session()
    session.pop(SSO_SESSION_KEY, None)
    return redirect(url_for('auth.login'))
