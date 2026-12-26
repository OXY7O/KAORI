from __future__ import annotations

import os
from typing import TYPE_CHECKING

from flask import Flask, render_template
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import CONFIG_MAP
from app.extensions import db, init_celery, limiter, login_manager, migrate, register_rate_limit_handlers

if TYPE_CHECKING:
    from app.access.authentication.protected_review_session import ProtectedInventoryReviewSession
    from app.infrastructure_automation.kubernetes.inventory_review_confirmation import CanonicalInventoryReviewAuthority


def _apply_proxy_fix(app: Flask) -> None:
    if not app.config.get('PROXY_FIX_ENABLED'):
        return
    app.wsgi_app = ProxyFix(
        app.wsgi_app,
        x_for=app.config.get('PROXY_FIX_X_FOR', 1),
        x_proto=app.config.get('PROXY_FIX_X_PROTO', 1),
        x_host=app.config.get('PROXY_FIX_X_HOST', 1),
        x_port=app.config.get('PROXY_FIX_X_PORT', 1),
        x_prefix=app.config.get('PROXY_FIX_X_PREFIX', 0),
    )


def _initialize_extensions(app: Flask) -> None:
    from app.access.authentication.identity_provider.openbao_credentials import IDENTITY_CREDENTIAL_RESOLVER_EXTENSION
    from app.artifact_storage.runtime_lock import storage_job_dispatch_guard
    from app.bootstrap.automation_operations import register_automation_provider_operations
    from app.bootstrap.storage_operations import register_storage_operations
    from app.integrations.delivery.notification_channels.contracts import RECOMMENDATION_ADMISSION_EXTENSION
    from app.integrations.resolver_bootstrap import init_resolver_registry
    from app.integrations.secrets_management.secrets_pki.providers.openbao.identity_runtime_credentials import (
        read_identity_service_credential,
    )
    from app.intelligence.alert_intelligence.delivery_mode import recommendation_event_allowed
    from app.platform_operations.jobs.constants import STORAGE_DISPATCH_GUARD_EXTENSION

    db.init_app(app)
    login_manager.init_app(app)
    migrate.init_app(app, db)
    limiter.init_app(app)
    register_rate_limit_handlers(app)

    # The registry must be identical in web and worker processes before Celery
    # imports task modules or request handlers enqueue resolver work.
    init_resolver_registry(app)
    # The storage owner supplies admission for both web and Celery producers.
    app.extensions[STORAGE_DISPATCH_GUARD_EXTENSION] = storage_job_dispatch_guard
    app.extensions[RECOMMENDATION_ADMISSION_EXTENSION] = recommendation_event_allowed
    app.extensions[IDENTITY_CREDENTIAL_RESOLVER_EXTENSION] = read_identity_service_credential
    register_storage_operations(app)
    register_automation_provider_operations(app)
    init_celery(app)


def _configure_migration_database(
    app: Flask,
    environment: str,
    _migration_database_url: str | None,
    _external_migration: tuple[str, tuple[str, int, str, str, str], tuple[str, int, str, str, str], str] | None,
) -> None:
    """Apply the dedicated migration authority before initializing database extensions."""
    if _migration_database_url is not None:
        # Only the dedicated server migration entrypoint supplies this argument.
        # Never read a migrator override from the normal runtime ENV.
        if environment != 'production' or app.config.get('DATABASE_URL_SOURCE') != 'protected-file':
            raise ValueError('Native migration requires a qualified production runtime contract.')
        from scripts.server_database_boundary import ensure_same_target, parsed_url

        if _external_migration is None:
            migration_url = parsed_url('KAORI_DB_MIGRATION_URL', 'kaori_migrator', supplied=_migration_database_url)
            ensure_same_target(str(app.config['SQLALCHEMY_DATABASE_URI']), migration_url)
            app.config['SQLALCHEMY_DATABASE_URI'] = migration_url
        else:
            from app.security.runtime_connection_material import external_database_identity, parse_external_database_url
            from scripts.server_database_boundary import external_migrator_connection

            system_id, runtime_identity, migrator_identity, storage_database = _external_migration
            runtime = parse_external_database_url(str(app.config['SQLALCHEMY_DATABASE_URI']), runtime=True)
            migrator = parse_external_database_url(_migration_database_url)
            if (
                external_database_identity(runtime) != runtime_identity
                or external_database_identity(migrator) != migrator_identity
                or runtime_identity[:3] != migrator_identity[:3]
                or runtime['user'] == migrator['user']
                or runtime['password'] == migrator['password']
                or storage_database == runtime['dbname']
            ):
                raise ValueError('External migration authority differs from runtime material.')

            first_connection = True

            def creator():
                nonlocal first_connection
                connection = external_migrator_connection(
                    _migration_database_url,
                    system_id=system_id,
                    runtime_identity=runtime_identity,
                    migrator_identity=migrator_identity,
                    storage_database=storage_database,
                    require_virgin=first_connection,
                )
                first_connection = False
                return connection

            app.config['SQLALCHEMY_DATABASE_URI'] = _migration_database_url
            app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
                **app.config.get('SQLALCHEMY_ENGINE_OPTIONS', {}),
                'creator': creator,
            }


def _configure_external_runtime(
    app: Flask,
    external_runtime: tuple[str, tuple[str, int, str, str, str], str] | None,
    external_material: tuple[str, tuple[str, int, str, str, str]] | None,
    external_normal_runtime: tuple[str, tuple[str, int, str, str, str], str] | None,
    _external_registration: tuple[str, tuple[str, int, str, str, str], str] | None,
    _external_first_admin: tuple[str, tuple[str, int, str, str, str], str] | None,
    _external_registration_readonly: bool,
) -> None:
    """Bind runtime-only and explicit operator connections without changing their authority."""
    if external_runtime is not None:
        if app.config.get('DATABASE_URL_SOURCE') != 'protected-file':
            raise ValueError('External runtime operator requires protected material.')
        from scripts.server_database_boundary import external_runtime_connection

        system_id, runtime_identity, storage_database = external_runtime
        if _external_registration is not None:
            # Only an explicitly authorized registration operator sets this
            # in-process context; not an environment or public runtime selector.
            app.extensions['kaori_external_registration_material'] = external_material
        runtime_url = str(app.config['SQLALCHEMY_DATABASE_URI'])

        def runtime_creator():
            if external_normal_runtime is not None:
                from scripts.server_database_boundary import external_normal_runtime_connect

                return external_normal_runtime_connect(runtime_url)
            return external_runtime_connection(
                runtime_url,
                system_id=system_id,
                runtime_identity=runtime_identity,
                storage_database=storage_database,
                require_admin=_external_first_admin is None,
                **({'readonly': True} if _external_registration_readonly else {}),
            )

        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
            **app.config.get('SQLALCHEMY_ENGINE_OPTIONS', {}),
            'creator': runtime_creator,
        }


def _validate_operator_authority(
    environment: str,
    _migration_database_url: str | None,
    _external_migration: tuple[str, tuple[str, int, str, str, str], tuple[str, int, str, str, str], str] | None,
    _external_first_admin: tuple[str, tuple[str, int, str, str, str], str] | None,
    _external_registration: tuple[str, tuple[str, int, str, str, str], str] | None,
    _external_registration_readonly: bool,
) -> None:
    """Reject mixed or unauthorized operator contexts before loading startup material."""
    if _external_migration is not None and (environment != 'production' or _migration_database_url is None):
        raise ValueError('External migration requires explicit production operator authority.')
    if _external_first_admin is not None and (
        environment != 'production' or _migration_database_url is not None or _external_migration is not None
    ):
        raise ValueError('External first administrator requires separate production runtime authority.')
    if _external_registration is not None and (
        environment != 'production'
        or _migration_database_url is not None
        or _external_migration is not None
        or _external_first_admin is not None
    ):
        raise ValueError('External registration requires separate production runtime authority.')
    if _external_registration_readonly and _external_registration is None:
        raise ValueError('Read-only registration requires explicit registration authority.')


def create_app(
    config_name: str | None = None,
    *,
    _migration_database_url: str | None = None,
    _external_migration: tuple[str, tuple[str, int, str, str, str], tuple[str, int, str, str, str], str] | None = None,
    _external_first_admin: tuple[str, tuple[str, int, str, str, str], str] | None = None,
    _external_registration: tuple[str, tuple[str, int, str, str, str], str] | None = None,
    _external_registration_readonly: bool = False,
    _protected_inventory_session: ProtectedInventoryReviewSession | None = None,
    _protected_inventory_authority: CanonicalInventoryReviewAuthority | None = None,
) -> Flask:
    """Create one fully initialized KAORI Flask application."""
    app = Flask(__name__)
    environment = config_name or os.getenv('APP_ENV', 'development')
    if environment not in CONFIG_MAP:
        choices = ', '.join(CONFIG_MAP)
        raise ValueError(f'Invalid APP_ENV: {environment}. Must be one of: {choices}')

    if _protected_inventory_session is not None or _protected_inventory_authority is not None:
        from app.access.authentication.protected_review_session import ProtectedInventoryReviewSession
        from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
            CanonicalInventoryReviewAuthority,
        )

        if (
            type(_protected_inventory_session) is not ProtectedInventoryReviewSession
            or type(_protected_inventory_authority) is not CanonicalInventoryReviewAuthority
            or not callable(_protected_inventory_authority.observe_snapshot)
            or not callable(_protected_inventory_authority.deliver_decision)
            or (
                _protected_inventory_authority.intent.connection_id,
                _protected_inventory_authority.checker_id,
                _protected_inventory_authority.request_event_id,
                _protected_inventory_authority.request_fingerprint,
            ) != (
                _protected_inventory_session.connection_id,
                _protected_inventory_session.checker_id,
                _protected_inventory_session.request_event_id,
                _protected_inventory_session.request_fingerprint,
            )
            or environment != 'development' or any(value is not None for value in (
                _migration_database_url, _external_migration, _external_first_admin, _external_registration,
            )) or _external_registration_readonly
        ):
            raise ValueError('Immutable canonical Authentication requires an isolated application review runtime.')

    _validate_operator_authority(
        environment,
        _migration_database_url,
        _external_migration,
        _external_first_admin,
        _external_registration,
        _external_registration_readonly,
    )
    external_normal_runtime = None
    profile = os.getenv('KAORI_POSTGRES_DEPLOYMENT_PROFILE', 'bundled')
    if profile not in ('bundled', 'external'):
        raise ValueError('Unsupported PostgreSQL deployment profile.')
    if profile == 'external':
        if environment != 'production' or any(
            value is not None
            for value in (
                _migration_database_url,
                _external_migration,
                _external_first_admin,
                _external_registration,
            )
        ):
            raise ValueError('External normal runtime requires separate runtime-only authority.')
        from scripts.server_database_boundary import external_normal_runtime_authority

        _, external_normal_runtime = external_normal_runtime_authority()
    external_runtime = _external_first_admin or _external_registration or external_normal_runtime
    external_material = (
        _external_migration[:2]
        if _external_migration is not None
        else external_runtime[:2]
        if external_runtime is not None
        else None
    )
    app.config.from_object(CONFIG_MAP[environment])
    if environment == 'production':
        from app.security.native_server_startup import native_startup_selected, read_native_startup_material

        if native_startup_selected(os.environ):
            if external_material is None:
                read_native_startup_material(os.environ)
            else:
                read_native_startup_material(os.environ, external_migration=external_material)
    if app.config.get('SECRET_KEY_SOURCE', 'env') != 'env':
        from app.security.flask_signing_key import select_startup_signing_key

        app.config['SECRET_KEY'] = select_startup_signing_key(app.config)

    if _protected_inventory_session is not None:
        from app.infrastructure_automation.kubernetes.inventory_review_confirmation import CANONICAL_REVIEW_AUTHORITY

        _protected_inventory_session.install(app)
        app.extensions[CANONICAL_REVIEW_AUTHORITY] = _protected_inventory_authority

    from app.security.credentials import init_integration_keyring

    init_integration_keyring(app)
    if (
        app.config.get('DATABASE_URL_SOURCE', 'env') != 'env'
        or app.config.get('REDIS_CONNECTION_SOURCE', 'env') != 'env'
        or app.config.get('AUTH_LOGIN_BUDGET_MATERIAL_FILE') not in (None, '')
    ):
        from app.security.runtime_connection_material import init_runtime_connections

        if external_material is None:
            init_runtime_connections(app)
        else:
            init_runtime_connections(app, external_migration=external_material)
    _configure_migration_database(app, environment, _migration_database_url, _external_migration)
    _configure_external_runtime(
        app,
        external_runtime,
        external_material,
        external_normal_runtime,
        _external_registration,
        _external_first_admin,
        _external_registration_readonly,
    )
    _apply_proxy_fix(app)
    _initialize_extensions(app)

    from app.bootstrap.blueprints import register_blueprints
    from app.bootstrap.presentation import register_presentation
    from app.bootstrap.security import register_security_headers
    from app.commands import register_commands
    from app.extensions.login import register_initial_password_gate

    register_security_headers(app)
    register_presentation(app)
    register_blueprints(app)
    register_initial_password_gate(app)

    @app.errorhandler(403)
    def forbidden(_error):
        return render_template('errors/403.html'), 403

    register_commands(app)
    return app
