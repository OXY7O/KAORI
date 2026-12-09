#!/usr/bin/env python3
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LOCK_DOCS = (
    'docs/design/KAORI_AUTHENTICATION_SURFACE_LOCK_V1.md',
    'docs/design/audits/KAORI_AUTHENTICATION_SURFACE_FINAL_LOCK_AUDIT_2026_08_11.md',
)

ARBITRARY_TEXT = re.compile(r'\btext-\[[^\]]+\]')
ARBITRARY_TRACKING = re.compile(r'\btracking-\[[^\]]+\]')
INLINE_HANDLER = re.compile(r'\bon(?:click|change|input|submit|load|error|keyup|keydown)\s*=', re.I)
SCRIPT_TAG = re.compile(r'<script\b(?P<attrs>[^>]*)>', re.I | re.S)


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def require(condition: bool, message: str, errors: list[str]) -> None:
    if not condition:
        errors.append(message)


def _inline_script_count(source: str) -> int:
    return sum(1 for match in SCRIPT_TAG.finditer(source) if not re.search(r'\bsrc\s*=', match.group('attrs'), re.I))


def main() -> int:
    errors: list[str] = []

    templates = sorted((ROOT / 'app/templates/access/authentication').rglob('*.html'))
    require(bool(templates), 'Authentication templates are missing', errors)

    for path in templates:
        relative = path.relative_to(ROOT).as_posix()
        source = path.read_text(encoding='utf-8')
        require(not ARBITRARY_TEXT.search(source), f'{relative}: arbitrary text size is forbidden', errors)
        require(not ARBITRARY_TRACKING.search(source), f'{relative}: arbitrary tracking is forbidden', errors)
        require('font-extrabold' not in source, f'{relative}: font-extrabold is forbidden', errors)
        require(' uppercase ' not in f' {source} ', f'{relative}: visible uppercase utility is forbidden', errors)
        require(not INLINE_HANDLER.search(source), f'{relative}: inline DOM handler is forbidden', errors)

    routes = read('app/access/authentication/routes.py')
    session_source = read('app/access/authentication/session.py')
    forms = read('app/access/authentication/forms.py')
    services = read('app/access/authentication/services.py')
    audit = read('app/access/authentication/audit.py')
    production = read('app/config/production.py')
    default_config = read('app/config/default.py')
    login = read('app/templates/access/authentication/partials/_login_form.html')
    alerts = read('app/templates/access/authentication/partials/_login_alerts.html')
    index = read('app/templates/access/authentication/index.html')
    setup = read('app/templates/access/authentication/setup_required.html')
    layout = read('app/templates/layouts/auth.html')
    login_css = read('app/static/css/auth-login.css')
    login_js = read('app/static/js/auth_login.js')
    password_js = read('app/static/js/password_fields.js')
    form_field = read('app/templates/components/form_field.html')
    clipboard_js = read('app/static/js/clipboard.js')
    terminal_command = read('app/templates/components/terminal_command.html')
    readme = read('app/access/authentication/README.md')
    quality_gate = read('scripts/quality_gate.sh')
    feature_gate = read('scripts/verify_feature_test_coverage.py')

    for required in (
        "@auth_bp.route('/login', methods=['GET', 'POST'])",
        'AUTH_LOGIN_RATE_LIMIT',
        "form.next.data = safe_next_url(request.args.get('next')) or ''",
        'message = credential_failure_message(result)',
        "@auth_bp.route('/logout', methods=['POST'])",
        '@login_required',
        'logout_user()',
        'clear_authenticated_session()',
        "'state_hash': state_fingerprint(state)",
        'generate_nonce() if adapter.requires_nonce else None',
        'AUTH_SSO_FLOW_TTL_SECONDS',
    ):
        require(required in routes, f'Authentication route contract missing: {required}', errors)

    for required in (
        'def safe_next_url(',
        "not candidate.startswith('/')",
        "candidate.startswith('//')",
        "if '\\\\' in candidate",
        'parsed.scheme or parsed.netloc',
        'session.clear()',
        'remember = bool(remember_requested and not user.is_admin_level)',
        "session['_remember'] = 'clear'",
    ):
        require(required in session_source, f'Authentication session contract missing: {required}', errors)

    require('form.hidden_tag()' in login, 'Login form must keep Flask-WTF CSRF ownership', errors)
    require('autocomplete="username"' in login, 'Username autocomplete contract missing', errors)
    require('autocomplete="current-password"' in login, 'Password autocomplete contract missing', errors)
    require(
        'form_field.password_toggle(form.password.id)' in login
        and 'data_password_input=""' in login
        and 'data-password-toggle' in form_field,
        'Shared password visibility control missing',
        errors,
    )
    require(
        'aria-label="Show {{ label }}"' in form_field
        and 'aria-controls="{{ field_id }}"' in form_field
        and 'type="button"' in form_field,
        'Shared password visibility control must be accessible',
        errors,
    )
    require('id="auth-theme-toggle"' in login, 'Authentication theme control missing', errors)
    require('aria-label="Switch to Dark Mode"' in login, 'Authentication theme action label missing', errors)
    require('Remember Me' in login, 'Remember Me control missing', errors)
    for required in (
        'data-kaori-sso-actions',
        'data-kaori-sso-provider-count="{{ sso_provider_rows|length }}"',
        'data-kaori-sso-provider-grid',
        '{% if sso_provider_rows|length > 1 %}sm:grid-cols-2{% endif %}',
        'data-kaori-sso-provider="{{ provider.provider_key }}"',
        'aria-label="Continue with {{ provider.display_name }}"',
    ):
        require(required in login, f'Browser SSO presentation contract missing: {required}', errors)
    require(
        'provider_login_url' in login and 'next=form.next.data' in login,
        'SSO safe-next propagation missing',
        errors,
    )
    require('aria-live="polite"' in alerts, 'Login feedback must expose an aria-live region', errors)
    require('role="alert"' in alerts and 'role="status"' in alerts, 'Login feedback semantics drifted', errors)
    require('aria-label="KAORI sign in"' in index, 'Login shell accessibility label missing', errors)
    require(
        '{% block title %}Sign In · KAORI{% endblock title %}' in index,
        'Login document title must use KAORI Title Case',
        errors,
    )
    require('aria-labelledby="setup-required-title"' in setup, 'Setup-required accessibility contract missing', errors)
    for required in (
        'Run the Initial KAORI Database Bootstrap',
        'Manual Initialization Commands',
        'Encryption Key Requirement',
        'Missing Schema Objects',
        'PostgreSQL Is Unavailable',
    ):
        require(required in setup, f'Setup Required Title Case contract missing: {required}', errors)

    for required in (
        'data-kaori-setup-workspace="release-v4"',
        'data-kaori-setup-readiness-strip',
        'data-kaori-setup-console',
        'data-kaori-setup-primary-action',
        'data-kaori-setup-security',
        'data-kaori-setup-flow',
        'Initialization Path',
        'Advanced Setup',
        'components/terminal_command.html',
        'components/operational_callout.html',
        'components/operational_flow_steps.html',
        'components/view_more_content.html',
        'components/section_link_button.html',
        'components/table_label.html',
        'table_label.status_indicator_label',
        'operational_flow_steps.render',
        'view_more_content.render',
        'compact=true',
        'section_link_button.render',
        'Copy Command',
        'This readiness workspace is read-only.',
    ):
        require(required in setup, f'Setup Required release workspace contract missing: {required}', errors)

    require(
        'class="text-lg font-semibold leading-6 text-content-primary"' in setup,
        'Setup Required command-first title hierarchy drifted',
        errors,
    )
    require(
        'data-kaori-setup-design="command-first"' in setup
        and 'data-kaori-setup-primary-action' in setup
        and "variant='inline'" in setup,
        'Setup Required command-first action/inline-flow hierarchy drifted',
        errors,
    )
    require(
        'class="px-4 py-4 sm:px-5">' in setup
        and 'border-l-4 border-kaori-primary' not in setup
        and 'text-xs font-semibold text-content-secondary">Primary action' in setup
        and 'class="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">' in setup,
        'Setup Required bootstrap wrappers must have complete HTML start tags',
        errors,
    )

    require(
        'data-kaori-setup-outer-frame' not in setup and 'lg:col-span-2' not in setup,
        'Setup Required must not reintroduce the rejected nested-frame/sidebar design',
        errors,
    )
    require(
        'data-kaori-setup-canvas="light"' in setup
        and 'max-w-4xl rounded-xl border border-outline-subtle bg-surface-card' in setup,
        'Setup Required compact 100-percent-zoom canvas drifted',
        errors,
    )
    require(
        'PostgreSQL is ready. Run setup to enable sign-in and background jobs.' in setup
        and 'Preserve INTEGRATION_CREDENTIAL_KEY.' in setup,
        'Setup Required concise operator copy drifted',
        errors,
    )
    require(
        'bg-surface-page px-3 py-3 sm:px-4 sm:py-4' in setup
        and 'max-w-4xl' in setup
        and "copy_label='Copy Command', compact=true" in setup
        and 'mt-4" data-kaori-setup-advanced' in setup,
        'Setup Required compact spacing/terminal density drifted',
        errors,
    )
    require(
        '<div class="space-y-5">' in setup and 'lg:grid-cols-2' not in setup and "label='Manual Bootstrap'" in setup,
        'Setup Required manual bootstrap must use full-width advanced content',
        errors,
    )
    require(
        'bash scripts/init_db.sh --bootstrap-admin' not in setup
        and 'flask --app run:app db upgrade' not in setup
        and 'flask --app run:app seed-rbac' not in setup,
        'Production setup must not render obsolete direct migration commands',
        errors,
    )
    require(
        'data-kaori-setup-production-guidance' in setup
        and 'Complete Authorized Database Initialization' in setup
        and 'Database Connection Unavailable' in setup
        and 'if devcontainer_setup' in setup
        and 'else' in setup,
        'Production setup must provide safe, read-only administrator guidance',
        errors,
    )
    require('Readiness Summary' not in setup, 'Setup Required must not duplicate readiness in a summary panel', errors)
    require(
        'components/info_flow.html' not in setup,
        'Setup Required must not return to the vertical Info Flow layout',
        errors,
    )
    require(
        'components/operational_section_card.html' in setup
        and setup.count('operational_section_card.shell_classes(') == setup.count('data-kaori-setup-console')
        and 'data-kaori-setup-outer-frame' not in setup,
        'Setup Required must keep shared action cards local to the console, never the outer workspace',
        errors,
    )

    for required in (
        'data-kaori-terminal-command',
        'data-kaori-copy-button',
        'data-kaori-copy-source',
        'aria-live="polite"',
    ):
        require(required in terminal_command, f'Terminal Command shared copy contract missing: {required}', errors)
    require('x-data=' not in terminal_command, 'Terminal Command must not require Alpine for copy behavior', errors)

    require('username = StringField' in forms and 'Length(max=100)' in forms, 'Username input bound missing', errors)
    require('password = PasswordField' in forms and 'Length(max=1024)' in forms, 'Password input bound missing', errors)
    require('return INVALID_LOGIN_MESSAGE' in services, 'Credential failure normalization missing', errors)
    require(
        'authenticated_actor = user if user is not None and (success or is_logout) else None' in audit,
        'Authentication actor/target audit boundary missing',
        errors,
    )

    for required in (
        'SESSION_COOKIE_SECURE = True',
        'SESSION_COOKIE_HTTPONLY = True',
        "SESSION_COOKIE_SAMESITE = 'Lax'",
        'REMEMBER_COOKIE_SECURE = True',
        'REMEMBER_COOKIE_HTTPONLY = True',
        "REMEMBER_COOKIE_SAMESITE = 'Lax'",
    ):
        require(required in production, f'Production cookie contract missing: {required}', errors)
    for required in (
        'AUTH_REMEMBER_ME_DAYS = _bounded_env_int(',
        "'AUTH_REMEMBER_ME_DAYS',",
        'REMEMBER_COOKIE_DURATION = timedelta(days=AUTH_REMEMBER_ME_DAYS)',
        'AUTH_ALLOW_SUPER_ADMIN_REMEMBER_ME = _env_bool(',
    ):
        require(required in default_config, f'Remember-me configuration contract missing: {required}', errors)

    require('width: min(1060px, 100%);' in login_css, 'Compact login width contract drifted', errors)
    require('height: 44px;' in login_css, 'Compact control height contract drifted', errors)
    require(
        '@media (max-height: 760px) and (min-width: 1024px)' in login_css,
        '14-inch compact-height contract missing',
        errors,
    )
    require('#7C3AED' in login_css and '#A78BFA' in login_css, 'KAORI Violet login palette contract drifted', errors)

    require("filename='js/auth_login.js'" in layout, 'Authentication runtime must use first-party JS', errors)
    require(
        "filename='js/clipboard.js'" in layout, 'Authentication setup must load the shared clipboard runtime', errors
    )
    require(
        'navigator.clipboard?.writeText' in clipboard_js, 'Shared clipboard runtime missing Clipboard API path', errors
    )
    require(
        "document.execCommand('copy')" in clipboard_js, 'Shared clipboard runtime missing fallback copy path', errors
    )
    require(_inline_script_count(layout) == 1, 'Only the pre-paint theme bootstrap may remain inline', errors)
    require("localStorage.getItem('theme')" in layout, 'Pre-paint theme bootstrap missing', errors)
    require(
        "filename='js/password_fields.js'" in layout
        and "'[data-password-input]'" in password_js
        and "'[data-password-toggle]'" in password_js
        and "button.getAttribute('aria-controls')" in password_js
        and 'input.form === button.form' in password_js
        and "button.setAttribute('aria-label'" in password_js,
        'Shared password-toggle runtime missing or unqualified',
        errors,
    )
    require("getElementById('auth-theme-toggle')" in login_js, 'External theme-toggle runtime missing', errors)
    require(
        'const actionLabel = `Switch to ${nextTheme} Mode`' in login_js,
        'Theme-toggle accessible state label missing',
        errors,
    )
    require(
        "themeToggle.setAttribute('aria-label', actionLabel)" in login_js,
        'Theme-toggle aria-label update missing',
        errors,
    )
    require("localStorage.setItem('theme'" in login_js, 'Theme preference persistence missing', errors)

    for relative in LOCK_DOCS:
        require((ROOT / relative).exists(), f'missing Authentication lock artifact: {relative}', errors)
    for required in (
        'Authentication Surface v1 is final-locked',
        'compact 14-inch presentation contract',
        'safe redirect',
        'super-admin remember-me',
        'Integration: N/A',
    ):
        require(required in readme, f'Authentication README final-lock contract missing: {required}', errors)
    require(
        'verify_authentication_surface_final_lock.py' in quality_gate,
        'Authentication Surface Final Lock verifier is not release-gated',
        errors,
    )

    for relative in (
        'tests/unit/access/authentication/test_auth_session_policy.py',
        'tests/access/authentication/test_login_characterization.py',
        'tests/security/access/authentication/test_authentication_security.py',
        'tests/rendering/access/authentication/test_authentication_rendering.py',
        'tests/e2e/access/authentication/test_authentication_smoke.py',
    ):
        require(relative in feature_gate, f'Authentication release evidence is not registered: {relative}', errors)

    if errors:
        print('FAIL — KAORI Authentication Surface Final Lock v1')
        for error in errors:
            print(f'- {error}')
        return 1

    print(f'PASS — KAORI Authentication Surface Final Lock v1 · {len(templates)} templates')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
