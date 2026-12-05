import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding='utf-8')


def test_local_database_password_policy_is_shared_and_matches_settings_copy() -> None:
    policy = read('app/access/authentication/password_policy.py')
    auth_forms = read('app/access/authentication/forms.py')
    user_forms = read('app/access/users/forms.py')
    settings_template = read('app/templates/settings/account/partials/_change_password.html')
    user_template = read('app/templates/access/users/form.html')
    reset_template = read('app/templates/access/users/reset_password.html')
    admin_command = read('app/commands/admin.py')

    assert 'LOCAL_PASSWORD_MIN_LENGTH = 12' in policy
    assert 'LOCAL_PASSWORD_MAX_LENGTH = 1024' in policy
    assert 'class LocalPasswordPolicy:' in policy
    assert 'LocalPasswordPolicy()' in auth_forms
    assert user_forms.count('LocalPasswordPolicy()') >= 2
    assert 'local_password_policy_error(normalized)' in admin_command
    assert 'password_form.new_password.flags.minlength' in settings_template
    assert 'form.password.flags.minlength' in user_template
    assert 'form.password.flags.minlength' in reset_template
    assert 'Minimum 8 characters' not in settings_template
    assert 'Minimum eight characters' not in user_template


def test_password_change_advances_session_generation_and_preserves_only_current_browser() -> None:
    model = read('app/models/user.py')
    session_source = read('app/access/authentication/session.py')
    login_extension = read('app/extensions/login.py')
    account_actions = read('app/settings/account/actions.py')
    migration = read('migrations/versions/20260809_auth_session_generation.py')

    assert 'auth_session_version: Mapped[int]' in model
    assert "return f'{self.id}:{version}'" in model
    assert 'self.auth_session_version = current_version + 1 if had_local_password else current_version' in model
    assert 'def parse_authenticated_user_identifier(' in session_source
    assert 'def preserve_current_session_after_password_change(' in session_source
    assert "session['_user_id'] = f'{user_id}:{issued_session_version}'" in session_source
    assert "session['_remember'] = 'clear'" in session_source
    assert 'parse_authenticated_user_identifier(user_id)' in login_extension
    assert 'issued_session_version != current_session_version' in login_extension
    assert 'issued_session_version is None' in login_extension
    assert (
        'preserve_current_session_after_password_change(user_id=user_id, issued_session_version=issued_generation)'
        in account_actions
    )
    assert 'stage_operational_activity(' in account_actions
    assert "'session_effect': 'other_sessions_revoked'" in account_actions
    assert "'remembered_sign_ins': 'revoked'" in account_actions
    assert "revision = '20260809_auth_session_generation'" in migration
    assert "down_revision = '20260808_data_lifecycle_ops'" in migration


def test_self_service_password_change_rejects_current_password_reuse_and_audits_rejections() -> None:
    actions = read('app/settings/account/actions.py')

    assert 'def _record_password_change_rejection(' in actions
    assert 'delivery_policy=OperationalDeliveryPolicy.AUDIT_ONLY' in actions
    assert "reason_code='current_password_mismatch'" in actions
    assert 'if user.check_password(new_password):' in actions
    assert 'New password must be different from the current password.' in actions
    assert "reason_code='current_password_reuse'" in actions


def test_credential_workspace_explains_session_effect_without_reopening_external_provider_ownership() -> None:
    change_password = read('app/templates/settings/account/partials/_change_password.html')
    credential_information = read('app/templates/settings/account/partials/_credential_information.html')
    hero = read('app/templates/settings/account/partials/_hero.html')

    assert 'password_form.new_password.flags.minlength' in change_password
    assert 'password_form.new_password.flags.minlength' in credential_information
    assert 'New password must differ from the current password.' in change_password
    assert 'Password, sessions, and audit.' in credential_information
    assert 'Provider ownership, KAORI access, and audit boundary.' in credential_information
    assert 'Session Handling' in credential_information
    assert 'Revoke Others' in credential_information
    assert 'Keep current browser' in credential_information
    assert 'Rotate Sessions' in credential_information
    assert 'Revoke other sessions and remembered sign-ins.' in credential_information
    assert 'Session Outcome' not in credential_information
    assert 'Other Active Sessions' not in credential_information
    assert 'Remembered Sign-Ins' not in credential_information
    assert 'Provider-managed recovery' in hero
    assert 'Other issued logins and remembered sign-ins are revoked; absolute session age is preserved.' in hero


def test_administrative_reset_now_revokes_target_sessions_and_no_longer_claims_they_remain_active() -> None:
    routes = read('app/access/users/routes.py')
    users_service = read('app/access/users/service.py')
    reset_template = read('app/templates/access/users/reset_password.html')
    readme = read('app/access/users/README.md')

    assert 'user.set_password(' in users_service
    assert 'reset_user_password(actor=actor, user=user' in routes
    assert 'existing sessions were revoked' in routes
    assert 'Revoked on Next Request' in reset_template
    assert 'Remain Active' not in reset_template
    assert 'does not yet invalidate existing authenticated sessions' not in reset_template
    assert 'User.auth_session_version' in readme


def test_credential_workspace_aligns_natural_header_and_footer_tracks() -> None:
    page = read('app/templates/settings/account/partials/_page_content.html')
    action = read('app/templates/settings/account/partials/_change_password.html')
    security = read('app/templates/settings/account/partials/_credential_information.html')

    assert 'xl:col-span-7 xl:row-span-2 xl:grid xl:grid-rows-subgrid' in page
    assert 'xl:col-span-5 xl:row-span-2 xl:grid xl:grid-rows-subgrid' in page
    assert 'xl:items-start' not in page
    header = (
        'flex flex-col gap-4 border-b border-outline-default px-5 py-4 sm:flex-row sm:items-start sm:justify-between'
    )
    for panel in (action, security):
        assert 'xl:row-span-2 xl:grid xl:grid-rows-subgrid' in panel
        assert header in panel
    assert action.count('data-credential-panel-footer="action"') == 2
    assert 'data-credential-panel-footer="evidence"' in security
    assert 'class="mt-auto pt-5"' in action
    assert 'class="mt-auto border-t border-outline-subtle pt-4"' in security
    assert 'data-local-password-action="true"' in action
    assert 'data-provider-credential-guidance="true"' in action


def test_local_password_field_errors_are_programmatically_associated() -> None:
    template = read('app/templates/settings/account/partials/_change_password.html')
    for field in ('current_password', 'new_password', 'confirm_password'):
        assert f"aria_invalid='true' if password_form.{field}.errors else 'false'" in template
        if field == 'confirm_password':
            assert (
                "aria_describedby=password_form.confirm_password.id ~ '-errors ' "
                "~ password_form.confirm_password.id ~ '-feedback'"
            ) in template
            assert 'id="{{ password_form.confirm_password.id }}-feedback"' in template
        else:
            assert f"aria_describedby=password_form.{field}.id ~ '-errors'" in template
        assert f'id="{{{{ password_form.{field}.id }}}}-errors"' in template
    assert 'New password must differ from the current password.' in template
    assert 'Password reuse is blocked' not in template


def test_password_interaction_is_shared_and_does_not_change_authority() -> None:
    field = read('app/templates/components/form_field.html')
    login = read('app/templates/access/authentication/partials/_login_form.html')
    local = read('app/templates/settings/account/partials/_change_password.html')
    script = read('app/static/js/password_fields.js')
    legacy = read('app/static/js/auth_login.js')
    assert 'macro password_toggle(' in field
    assert 'type="button"' in field and 'aria-controls="{{ field_id }}"' in field
    assert 'form_field.password_toggle(form.password.id)' in login
    assert local.count('form_field.password_toggle(password_form.') == 3
    assert local.count("data_password_input=''") == 3
    assert local.count("autocomplete='new-password'") == 2
    assert 'hx-history="false"' in local
    assert 'data-password-confirmation-feedback' in local
    assert re.search(r'<p\b[^>]*\brole="status"\s+aria-live="polite"\s+data-password-confirmation-feedback\b', local)
    assert "password_form.confirm_password.id ~ '-feedback'" in local
    assert 'data-password-toggle' not in legacy
    assert "document.addEventListener('htmx:afterSwap', initialize)" in script
    assert 'input.form === button.form' in script
    assert 'password.value === confirmation.value' in script
    for forbidden in ('localStorage', 'sessionStorage', 'fetch(', 'console.', 'innerHTML', 'setCustomValidity'):
        assert forbidden not in script
    for layout in ('auth', 'app'):
        assert read(f'app/templates/layouts/{layout}.html').count('js/password_fields.js') == 1
    external = local.split('data-provider-credential-guidance="true"', 1)[1]
    assert 'password_toggle(' not in external
    assert 'data-password-confirmation-feedback' not in external


def test_settings_final_lock_requires_transaction_issued_password_generation() -> None:
    verifier = read('scripts/verify_settings_final_lock.py')
    actions = read('app/settings/account/actions.py')
    required = (
        'preserve_current_session_after_password_change(user_id=user_id, issued_session_version=issued_generation)'
    )

    assert required in verifier
    assert required in actions
    assert 'preserve_current_session_after_password_change(user)' not in verifier
    assert 'user_id, issued_generation, feedback = _commit_local_password_change(user, new_password)' in actions
