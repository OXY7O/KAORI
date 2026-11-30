from __future__ import annotations

import os

from flask import Flask, render_template
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import CONFIG_MAP
from app.extensions import db, init_celery, limiter, login_manager, migrate, register_rate_limit_handlers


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
    from app.integrations.resolver_bootstrap import init_resolver_registry

    db.init_app(app)
    login_manager.init_app(app)
    migrate.init_app(app, db)
    limiter.init_app(app)
    register_rate_limit_handlers(app)

    # The registry must be identical in web and worker processes before Celery
    # imports task modules or request handlers enqueue resolver work.
    init_resolver_registry(app)
    init_celery(app)


def create_app(config_name: str | None = None, *, _migration_database_url: str | None = None) -> Flask:
    """Create one fully initialized KAORI Flask application."""
    app = Flask(__name__)
    environment = config_name or os.getenv('APP_ENV', 'development')
    if environment not in CONFIG_MAP:
        choices = ', '.join(CONFIG_MAP)
        raise ValueError(f'Invalid APP_ENV: {environment}. Must be one of: {choices}')

    app.config.from_object(CONFIG_MAP[environment])
    if environment == 'production':
        from app.security.native_server_startup import native_startup_selected, read_native_startup_material

        if native_startup_selected(os.environ):
            read_native_startup_material(os.environ)
    if app.config.get('SECRET_KEY_SOURCE', 'env') != 'env':
        from app.security.flask_signing_key import select_startup_signing_key

        app.config['SECRET_KEY'] = select_startup_signing_key(app.config)

    from app.security.credentials import init_integration_keyring

    init_integration_keyring(app)
    if (
        app.config.get('DATABASE_URL_SOURCE', 'env') != 'env'
        or app.config.get('REDIS_CONNECTION_SOURCE', 'env') != 'env'
    ):
        from app.security.runtime_connection_material import init_runtime_connections

        init_runtime_connections(app)
    if _migration_database_url is not None:
        # Only the dedicated server migration entrypoint supplies this argument.
        # Never read a migrator override from the normal runtime ENV.
        if environment != 'production' or app.config.get('DATABASE_URL_SOURCE') != 'protected-file':
            raise ValueError('Native migration requires a qualified production runtime contract.')
        from scripts.server_database_boundary import ensure_same_target, parsed_url

        migration_url = parsed_url('KAORI_DB_MIGRATION_URL', 'kaori_migrator', supplied=_migration_database_url)
        ensure_same_target(str(app.config['SQLALCHEMY_DATABASE_URI']), migration_url)
        app.config['SQLALCHEMY_DATABASE_URI'] = migration_url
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
