from __future__ import annotations

import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
APP_ENV = 'deploy/env/app.env.example'
SECRETS_ENV = 'deploy/env/secrets.env.example'
DEPLOY_ENV = 'deploy/env/deploy.env.example'
RC_ENV = 'example/kaori/.env.example'


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_environment_templates_cover_current_operational_contract() -> None:
    for relative in ('.env.example', APP_ENV):
        source = read(relative)
        for token in (
            'KAORI_PUBLIC_BASE_URL=',
            'AUTH_LOCKOUT_MONITOR_ALLOWED=false',
            'AUTH_LOCKOUT_ENFORCEMENT_ALLOWED=false',
            'AUTH_BREAK_GLASS_RECOVERY_ALLOWED=false',
            'AUTH_ABUSE_SIGNAL_ENABLED=false',
            'AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=false',
            'TLS_CERTIFICATE_RENEWAL_WINDOW_DAYS=30',
            'TLS_CERTIFICATE_CRITICAL_WINDOW_DAYS=7',
            'INTEGRATION_RUNTIME_MONITORING_ENABLED=true',
            'INTEGRATION_RUNTIME_MONITORING_INTERVAL_MINUTES=5',
            'INTEGRATION_RUNTIME_MAX_TASKS_PER_CHILD=500',
            'INTEGRATION_VALIDATION_MAX_TASKS_PER_CHILD=100',
            'ALERT_INTELLIGENCE_NOTIFICATION_ENABLED=true',
            'ALERT_INTELLIGENCE_NOTIFICATION_INTERVAL_MINUTES=1',
            'NOTIFICATION_DELIVERY_TIMEOUT_SECONDS=10',
            'NOTIFICATION_DELIVERY_MAX_ATTEMPTS=3',
            'SOURCE_CONTROL_WEBHOOK_INGRESS_ENABLED=false',
            'SOURCE_CONTROL_WEBHOOK_CONSUMER_ENABLED=false',
        ):
            assert token in source


def test_production_environment_keeps_release_identity_deployment_managed() -> None:
    persistent = '\n'.join(read(relative) for relative in (APP_ENV, SECRETS_ENV, DEPLOY_ENV))
    normalized = f'\n{persistent}'

    for variable in ('KAORI_IMAGE', 'APP_VERSION', 'APP_BUILD_SHA', 'APP_BUILD_DATE'):
        assert f'\n{variable}=' not in normalized

    for relative in ('.env.example', '.env.production.example'):
        for variable in ('KAORI_IMAGE', 'APP_VERSION', 'APP_BUILD_SHA', 'APP_BUILD_DATE'):
            assert f'\n{variable}=' not in read(relative)


def test_canonical_product_template_parity() -> None:
    contract = runpy.run_path(str(ROOT / 'scripts/verify_environment_contract.py'))
    contract['verify_product_template_parity']()


@pytest.mark.parametrize(
    'key,value',
    [
        ('PROXY_FIX_ENABLED', 'true'),
        ('AUTH_LOCKOUT_ENFORCEMENT_ALLOWED', 'true'),
        ('KAORI_PUBLIC_BASE_URL', 'https://other.example.invalid'),
    ],
)
def test_product_template_rejects_non_capacity_drift(monkeypatch, key, value):
    contract = runpy.run_path(str(ROOT / 'scripts/verify_environment_contract.py'))
    validate = contract['verify_product_template_parity']
    original = validate.__globals__['read']

    def changed(path):
        source = original(path)
        if path != '.env.production.example':
            return source
        return (
            '\n'.join(f'{key}={value}' if line.startswith(f'{key}=') else line for line in source.splitlines()) + '\n'
        )

    monkeypatch.setitem(validate.__globals__, 'read', changed)
    with pytest.raises(AssertionError, match='outside reviewed capacity'):
        validate()


def test_environment_contract_uses_canonical_storage_and_public_url_names() -> None:
    sources = '\n'.join(
        (
            read('.env.example'),
            read(APP_ENV),
            read(SECRETS_ENV),
            read(DEPLOY_ENV),
            read('app/config/default.py'),
            read('app/config/development.py'),
            read('app/config/production.py'),
            read('scripts/validate_production_env.py'),
        )
    )
    for legacy in (
        'DEV_REPORT_',
        'DEV_ARCHIVE_',
        'PROD_REPORT_',
        'PROD_ARCHIVE_',
        'REPORT_PUBLIC_BASE_URL',
    ):
        assert legacy not in sources

    production = read(APP_ENV)
    for domain in ('REPORT', 'ARCHIVE'):
        assert f'{domain}_STORAGE_BACKEND=' not in production
        assert f'{domain}_LOCAL_STORAGE_DIR=' not in production
    assert '\nREPORT_S3_BUCKET=' not in production
    assert '\nARCHIVE_S3_BUCKET=' not in production
    assert 'KAORI_PUBLIC_BASE_URL=https://change-me.example.com' in production


def test_split_environment_contract_verifier_passes() -> None:
    result = subprocess.run(
        [sys.executable, 'scripts/verify_environment_contract.py'],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'
    assert 'PASS — KAORI Environment Contract' in result.stdout


def test_vault_alert_hmac_secret_has_worker_only_environment_authority() -> None:
    contract = runpy.run_path(str(ROOT / 'scripts/verify_environment_contract.py'))
    key = 'KAORI_VAULT_ALERT_CORRELATION_HMAC_KEY_HEX'
    worker = 'app/intelligence/alert_signals/vault_jobs.py'
    document = 'app/secrets_pki/TELEMETRY_BINDING.md'
    assert contract['WORKER_ONLY_SECRET_AUTHORITIES'] == {key: (worker, document)}
    assert key in contract['accessed_env_keys'](worker)
    assert key in read(document)
    for template in ('.env.example', APP_ENV, SECRETS_ENV, DEPLOY_ENV, RC_ENV):
        assert key not in contract['documented_env_keys'](template), template
    assert contract['verify_worker_only_secrets'](
        runtime_sources=(worker,),
        shared_documented_keys=set(),
    ) == {key}


def test_vault_alert_hmac_secret_rejects_shared_or_foreign_runtime_readers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = runpy.run_path(str(ROOT / 'scripts/verify_environment_contract.py'))
    key = 'KAORI_VAULT_ALERT_CORRELATION_HMAC_KEY_HEX'
    worker = 'app/intelligence/alert_signals/vault_jobs.py'
    validator = contract['verify_worker_only_secrets']
    with pytest.raises(AssertionError, match='shared environment templates'):
        validator(runtime_sources=(worker,), shared_documented_keys={key})

    rogue = 'app/config/default.py'
    monkeypatch.setitem(
        validator.__globals__,
        'accessed_env_keys',
        lambda path: {key} if path in {worker, rogue} else set(),
    )
    with pytest.raises(AssertionError, match='only .* may read this worker-only secret'):
        validator(runtime_sources=(worker, rogue), shared_documented_keys=set())


def test_devcontainer_tailwind_watcher_starts_only_after_frontend_bootstrap() -> None:
    import json

    tasks = json.loads(read('.vscode/tasks.json'))['tasks']
    watchers = [task for task in tasks if task.get('label') == 'KAORI: Watch Tailwind CSS']
    assert len(watchers) == 1

    watcher = watchers[0]
    assert watcher['command'] == 'npm run watch-css'
    assert watcher['isBackground'] is True
    assert watcher['runOptions']['instanceLimit'] == 1
    # A folderOpen watcher races npm ci when the named node_modules volume is fresh.
    assert 'runOn' not in watcher['runOptions']
    assert 'does **not** run automatically on folder open' in read('docs/RUNNING.md')


def test_environment_contract_verifier_is_a_release_gate() -> None:
    assert 'python scripts/verify_environment_contract.py' in read('scripts/quality_gate.sh')
    assert "('Environment Contract', (PYTHON, 'scripts/verify_environment_contract.py'))" in read(
        'scripts/verify_final_release.py'
    )


def test_rc_example_keeps_only_required_operator_overrides() -> None:
    source = read(RC_ENV)

    for token in (
        'KAORI_IMAGE=',
        'APP_VERSION=',
        'APP_BUILD_SHA=',
        'APP_BUILD_DATE=',
        'KAORI_PORT=',
        'SECRET_KEY=',
        'INTEGRATION_CREDENTIAL_KEY=',
        'POSTGRES_PASSWORD=',
        'REDIS_PASSWORD=',
        'ADMIN_USERNAME=',
        'ADMIN_EMAIL=',
        'ADMIN_PASSWORD=',
        'KAORI_PUBLIC_BASE_URL=',
        'TRUSTED_HOSTS=',
        'PROXY_FIX_ENABLED=false',
    ):
        assert token in source

    for inherited_default in (
        'RATELIMIT_ENABLED=',
        'AUTH_ALLOW_SUPER_ADMIN_REMEMBER_ME=',
        'AUTH_LOCKOUT_MONITOR_ALLOWED=',
        'AUTH_LOCKOUT_ENFORCEMENT_ALLOWED=',
        'AUTH_BREAK_GLASS_RECOVERY_ALLOWED=',
        'AUTH_ABUSE_SIGNAL_ENABLED=',
        'AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=',
        'KUBERNETES_SECRET_REVEAL_ENABLED=',
        'REPORT_STORAGE_BACKEND=',
        'REPORT_LOCAL_STORAGE_DIR=',
        'REPORT_RENDER_STAGING_DIR=',
        'REPORT_DOWNLOAD_CACHE_DIR=',
        'ARCHIVE_DOWNLOAD_CACHE_DIR=',
        'ARCHIVE_STAGING_DIR=',
        'REPORT_SCHEDULE_TIMEZONE=',
        'AUTOMATION_EXECUTION_ENABLED=',
        'CUSTOM_RUNBOOK_AUTHORING_ENABLED=',
    ):
        assert inherited_default not in source


def test_environment_documentation_explains_split_and_minimal_rc_authorities() -> None:
    documentation = read('docs/deployment/ENVIRONMENT_CONFIGURATION.md').lower()

    for authority in (APP_ENV, SECRETS_ENV, DEPLOY_ENV, RC_ENV):
        assert authority.lower() in documentation

    assert 'intentionally minimal' in documentation
    assert 'safe application defaults' in documentation
    assert '.env.production.example' in documentation
    assert 'product installation candidate' in documentation


def test_testing_environment_overrides_remain_test_harness_only() -> None:
    testing = read('app/config/testing.py')
    persistent = '\n'.join(read(relative) for relative in ('.env.example', RC_ENV, APP_ENV, SECRETS_ENV, DEPLOY_ENV))

    for token in (
        'TEST_DATABASE_URL',
        'TEST_SECRET_KEY',
        'TEST_REPORT_STORAGE_BACKEND',
        'TEST_REPORT_LOCAL_STORAGE_DIR',
        'TEST_REPORT_RENDER_STAGING_DIR',
        'TEST_REPORT_DOWNLOAD_CACHE_DIR',
        'TEST_ARCHIVE_LOCAL_STORAGE_DIR',
        'TEST_ARCHIVE_DOWNLOAD_CACHE_DIR',
        'TEST_ARCHIVE_STAGING_DIR',
    ):
        assert token in testing
        assert f'{token}=' not in persistent


def test_fresh_templates_preserve_private_and_mode_specific_ownership() -> None:
    contract = runpy.run_path(str(ROOT / 'scripts/verify_environment_contract.py'))
    development = contract['documented_env_keys']('.env.example')
    persistent = {path: contract['documented_env_keys'](path) for path in contract['PERSISTENT_PRODUCTION_TEMPLATES']}
    owned = contract['verify_mode_specific_ownership'](development, persistent)
    assert {'ADMIN_PASSWORD', 'SECRET_KEY', 'DATABASE_URL', 'DATABASE_MATERIAL_FILE'} <= owned
    assert 'REPORT_S3_BUCKET' in owned
    assert 'ARCHIVE_S3_BUCKET' in owned
    for key in contract['INSTALLER_SELECTION_KEYS']:
        assert key in owned
        assert key not in development
        assert all(key not in values for values in persistent.values())
    scoped_ca = {'INTEGRATION_OPENBAO_CA_BUNDLE', 'INTEGRATION_VAULT_CA_BUNDLE'}
    assert scoped_ca == contract['SCOPED_PROVIDER_CA_KEYS']
    assert scoped_ca <= owned
    assert not scoped_ca & development
    assert all(not scoped_ca & keys for keys in persistent.values())
    scoped_origins = {'INTEGRATION_VAULT_ALLOWED_ORIGINS', 'INTEGRATION_OPENBAO_ALLOWED_ORIGINS'}
    assert scoped_origins == contract['SCOPED_PROVIDER_ORIGIN_KEYS']
    provider_trust = contract['SHARED_PROVIDER_TRUST_KEYS']
    assert len(provider_trust) == 7
    assert not provider_trust & development
    assert all(not provider_trust & keys for keys in persistent.values())
    for key in provider_trust:
        with pytest.raises(AssertionError, match='Private or mode-specific'):
            contract['verify_mode_specific_ownership'](development | {key}, persistent)
        with pytest.raises(AssertionError, match='Mode-specific inputs in normal server templates'):
            contract['verify_mode_specific_ownership'](
                development, {**persistent, APP_ENV: persistent[APP_ENV] | {key}}
            )
    assert 'KAORI_LDAP_CA_BUNDLE' not in development
    assert all('KAORI_LDAP_CA_BUNDLE' not in values for values in persistent.values())
    selectors = {
        'REPORT_STORAGE_BACKEND',
        'REPORT_LOCAL_STORAGE_DIR',
        'ARCHIVE_STORAGE_BACKEND',
        'ARCHIVE_LOCAL_STORAGE_DIR',
    }
    assert selectors == contract['LEGACY_STORAGE_SELECTOR_KEYS']
    assert selectors <= owned
    assert not selectors & development
    assert all(not selectors & keys for keys in persistent.values())
    assert 'KAORI_UNKNOWN_UNDOCUMENTED_KEY' not in owned
    qualification_readers = {
        'app/integrations/secrets_management/secrets_pki/providers/openbao/inventory_scope.py': {
            'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT',
            'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT',
            'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID',
        },
        'app/integrations/secrets_management/secrets_pki/providers/openbao/service.py': {
            'KAORI_SERVER_NATIVE_TARGET',
        },
    }
    for path, keys in qualification_readers.items():
        assert keys <= contract['accessed_env_keys'](path)
        assert keys <= owned
        assert not keys & development
        assert all(not keys & values for values in persistent.values())
    for key in contract['LEGACY_STATIC_CREDENTIAL_KEYS']:
        assert key in owned
        assert all(key not in keys for keys in persistent.values())
    with pytest.raises(AssertionError, match='Private or mode-specific'):
        contract['verify_mode_specific_ownership'](development | {'SECRET_KEY'}, persistent)
    with pytest.raises(AssertionError, match='Mode-specific inputs in normal server templates'):
        contract['verify_mode_specific_ownership'](
            development, {**persistent, APP_ENV: persistent[APP_ENV] | {'DATABASE_MATERIAL_FILE'}}
        )


def test_report_domain_defaults_are_not_environment_inputs() -> None:
    contract = runpy.run_path(str(ROOT / 'scripts/verify_environment_contract.py'))
    keys = {'REPORT_SCHEDULE_TIMEZONE', 'REPORT_PDF_CLASSIFICATION'}
    assert contract['RETIRED_REPORT_DOMAIN_KEYS'] == keys
    for path in ('.env.example', APP_ENV, SECRETS_ENV, DEPLOY_ENV, RC_ENV):
        assert not keys & contract['documented_env_keys'](path), path
    for path in ('app/config/default.py', 'app/reports/domain_policy.py'):
        assert not keys & contract['accessed_env_keys'](path), path
        assert all(key not in read(path) for key in keys), path


def test_fresh_storage_selector_ownership_rejects_template_reintroduction() -> None:
    contract = runpy.run_path(str(ROOT / 'scripts/verify_environment_contract.py'))
    development = contract['documented_env_keys']('.env.example')
    persistent = {path: contract['documented_env_keys'](path) for path in contract['PERSISTENT_PRODUCTION_TEMPLATES']}
    for key in contract['LEGACY_STORAGE_SELECTOR_KEYS']:
        with pytest.raises(AssertionError, match='Private or mode-specific'):
            contract['verify_mode_specific_ownership'](development | {key}, persistent)
        with pytest.raises(AssertionError, match='Mode-specific inputs in normal server templates'):
            contract['verify_mode_specific_ownership'](
                development,
                {**persistent, APP_ENV: persistent[APP_ENV] | {key}},
            )


def test_report_retention_aliases_are_retired() -> None:
    contract = runpy.run_path(str(ROOT / 'scripts/verify_environment_contract.py'))
    keys = {'REPORT_RETENTION_DAYS', 'REPORT_ARCHIVE_RETENTION_DAYS'}
    assert contract['RETIRED_REPORT_RETENTION_KEYS'] == keys
    for path in ('.env.example', APP_ENV, SECRETS_ENV, DEPLOY_ENV, RC_ENV):
        assert not keys & contract['documented_env_keys'](path), path
    for path in ('app/config/default.py', 'app/reports/storage/health.py'):
        assert not keys & contract['accessed_env_keys'](path), path
        assert all(f"'{key}'" not in read(path) for key in keys), path


@pytest.mark.parametrize(
    ('line', 'key'),
    [
        ('REPORT_STORAGE_BACKEND=local', 'REPORT_STORAGE_BACKEND'),
        ('export ARCHIVE_S3_BUCKET = sensitive-value', 'ARCHIVE_S3_BUCKET'),
        (" 'REPORT_PDF_CLASSIFICATION' = secret-value", 'REPORT_PDF_CLASSIFICATION'),
        ('ARCHIVE_S3_SECRET_ACCESS_KEY=', 'ARCHIVE_S3_SECRET_ACCESS_KEY'),
        ('KAORI_REPORT_NATIVE_ACTIVE=false', 'KAORI_REPORT_NATIVE_ACTIVE'),
        ('AWS_CA_BUNDLE=/some/path', 'AWS_CA_BUNDLE'),
        ('\ufeffREPORT_RETENTION_DAYS=90', 'REPORT_RETENTION_DAYS'),
    ],
)
def test_fresh_storage_env_rejects_actual_retired_assignments(tmp_path, line, key):
    path = tmp_path / 'app.env'
    path.write_text(line + '\n', encoding='utf-8')
    result = subprocess.run(
        [sys.executable, str(ROOT / 'scripts/verify_environment_contract.py'), '--fresh-storage-env', str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert key in result.stderr
    assert 'sensitive-value' not in result.stderr
    assert 'secret-value' not in result.stderr
    assert '/some/path' not in result.stderr


def test_fresh_storage_env_accepts_platform_and_lifecycle_settings(tmp_path):
    path = tmp_path / 'app.env'
    path.write_text(
        '# REPORT_STORAGE_BACKEND=local\nAPP_ENV=production\n'
        'REPORT_RENDER_STAGING_DIR=/app/instance/report-render-staging\n'
        'GENERATED_REPORT_RETENTION_DAYS=90\nREPORT_S3_CONNECT_TIMEOUT_SECONDS=2\n',
        encoding='utf-8',
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / 'scripts/verify_environment_contract.py'), '--fresh-storage-env', str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert 'FRESH_STORAGE_ENV=PASS' in result.stdout


def test_fresh_installers_gate_application_env_before_database_start():
    local = read('scripts/devcontainer/fresh-install.sh')
    server = read('deploy/server/native-lifecycle.sh')
    environment_gate = local.index('--fresh-storage-env /workspace/.env')
    database_stage = local.index('stage database-redis-start')
    database_start = local.index('up -d --build --wait db redis')
    assert environment_gate < database_stage < database_start
    install_anchor = '\n  --native-install)\n'
    assert server.count(install_anchor) == 1
    install = server.split(install_anchor, 1)[1].split('\n    ;;', 1)[0]
    assert install.index('--fresh-storage-env') < install.index('record "$pending" "$binding"')
    assert install.index('--fresh-storage-env') < install.index('up -d --no-deps --pull never postgres redis')


def test_fresh_application_env_rejects_all_provider_trust_inputs(tmp_path):
    contract = runpy.run_path(str(ROOT / 'scripts/verify_environment_contract.py'))
    path = tmp_path / 'app.env'
    for key in contract['SHARED_PROVIDER_TRUST_KEYS']:
        path.write_text(key + '=\n', encoding='utf-8')
        with pytest.raises(AssertionError, match='retired provider trust inputs'):
            contract['verify_fresh_storage_env'](path)
