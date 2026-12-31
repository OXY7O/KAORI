from __future__ import annotations

import os
import stat
from typing import TextIO

import click
from flask.cli import with_appcontext

from app.access.authentication.password_policy import (
    LOCAL_PASSWORD_MAX_LENGTH,
    LOCAL_PASSWORD_MIN_LENGTH,
    local_password_policy_error,
)
from app.access.rbac.policy import role_is_access_admin_level
from app.access.rbac.service import seed_default_rbac
from app.extensions.db import db
from app.models import Role, User


def _clean_env_value(value: str | None) -> str:
    return (value or '').strip()


def _validate_admin_password(password: str | None) -> str:
    normalized = _clean_env_value(password)

    if not normalized:
        raise click.ClickException('ADMIN_PASSWORD is not configured')

    policy_error = local_password_policy_error(normalized)
    if policy_error is not None:
        raise click.ClickException(f'ADMIN_PASSWORD policy violation: {policy_error}')

    return normalized


def _protected_installer_password(stream: TextIO) -> str:
    """Accept one bounded, closed native installer pipe, never a replay file."""
    try:
        if stream.isatty() or not stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode):
            raise ValueError
        raw = stream.buffer.read(4 * LOCAL_PASSWORD_MAX_LENGTH + 2)
        if not raw.endswith(b'\n') or len(raw) > 4 * LOCAL_PASSWORD_MAX_LENGTH + 1:
            raise ValueError
        password = raw[:-1].decode('utf-8', errors='strict')
        if password != password.strip() or not password.isprintable():
            raise ValueError
    except (AttributeError, OSError, UnicodeError, ValueError):
        raise click.ClickException('Invalid protected installer input.') from None
    return _validate_admin_password(password)


def _prompt_initial_admin_password() -> str:
    """Retry user input errors without abandoning completed infrastructure setup."""
    click.echo(
        f'Password policy: {LOCAL_PASSWORD_MIN_LENGTH}-{LOCAL_PASSWORD_MAX_LENGTH} characters; '
        'known default passwords are not allowed.'
    )
    while True:
        candidate = click.prompt('Initial admin password', hide_input=True, confirmation_prompt=True)
        normalized = _clean_env_value(candidate)
        error = local_password_policy_error(normalized)
        if error is None:
            return normalized
        click.echo(f'Invalid password: {error} Please try again.', err=True)


def _active_super_admin_exists() -> bool:
    return (
        User.query.filter(
            User.is_super_admin.is_(True),
            User.account_is_active.is_(True),
            User.deleted_at.is_(None),
        ).first()
        is not None
    )


def _get_admin_role() -> Role | None:
    return Role.query.filter_by(name='admin').first()


def _is_admin_level_user(user: User) -> bool:
    return bool(user.is_super_admin or role_is_access_admin_level(user.role_record))


def _new_initial_admin(username: str, email: str, password: str) -> User:
    if _active_super_admin_exists():
        raise click.ClickException(
            'Active super administrator already exists. Refusing to create another bootstrap admin.'
        )

    if User.query.filter(User.username == username, User.deleted_at.is_(None)).first():
        raise click.ClickException(f'Active user with username {username!r} already exists')

    if User.query.filter(User.email == email, User.deleted_at.is_(None)).first():
        raise click.ClickException(f'Active user with email {email!r} already exists')

    admin_role = _get_admin_role()

    user = User()
    user.username = username
    user.email = email
    user.display_name = 'Super Administrator'
    user.role_id = admin_role.id if admin_role else None
    user.account_is_active = True
    user.is_super_admin = True
    user.auth_source = 'database'
    user.set_password(password)
    user.must_change_password = True

    return user


@click.command(
    'bootstrap-admin',
    short_help='Bootstrap the first local super administrator using approved operator material.',
    help=(
        'Bootstrap the first local database-backed break-glass super administrator. '
        'The command reads ADMIN_USERNAME and ADMIN_EMAIL from ENV; use ADMIN_PASSWORD or the explicit private operator prompt. '
        'It seeds default RBAC data first, refuses to run when an active super administrator already exists, '
        'and never resets an existing password. Use reset-admin-password for explicit credential recovery.'
    ),
)
@click.option('--prompt-password', is_flag=True, help='Enter the first local admin password privately; no ENV value.')
@click.option('--protected-installer-stdin', is_flag=True, hidden=True)
@with_appcontext
def bootstrap_admin(prompt_password: bool = False, protected_installer_stdin: bool = False) -> None:
    """Create the first local break-glass super administrator.

    This command is intentionally one-time by default. It refuses to create
    another bootstrap administrator when an active super administrator already
    exists. Use reset-admin-password for explicit credential recovery.
    """

    username = _clean_env_value(os.getenv('ADMIN_USERNAME'))
    email = _clean_env_value(os.getenv('ADMIN_EMAIL'))
    password = os.getenv('ADMIN_PASSWORD')
    if _active_super_admin_exists():
        raise click.ClickException('Active super administrator already exists; no password input required.')
    if protected_installer_stdin:
        from sys import stdin

        if (
            prompt_password
            or 'ADMIN_PASSWORD' in os.environ
            or os.getenv('APP_ENV') != 'development'
            or os.getenv('DATABASE_URL_SOURCE') != 'protected-file'
            or os.getenv('KAORI_NATIVE_FRESH_BOOTSTRAP') != '1'
            or db.engine.dialect.name != 'postgresql'
            or User.query.first() is not None
            or not username
            or not email
        ):
            raise click.ClickException('Protected installer requires virgin native Development bootstrap.')
        password = _protected_installer_password(stdin)
    elif prompt_password:
        from sys import stdin

        native_server = os.getenv('APP_ENV') == 'production' and os.getenv('DATABASE_URL_SOURCE') == 'protected-file'
        if (os.getenv('APP_ENV') != 'development' and not native_server) or password or not stdin.isatty():
            raise click.ClickException(
                'Private first-admin prompt requires an interactive admitted target and no ADMIN_PASSWORD.'
            )
        password = _prompt_initial_admin_password()

    if not username:
        raise click.ClickException('ADMIN_USERNAME is not configured')

    if not email:
        raise click.ClickException('ADMIN_EMAIL is not configured')

    password = _validate_admin_password(password)

    if not protected_installer_stdin:
        seed_default_rbac()
        user = _new_initial_admin(username, email, password)

    # The first PostgreSQL administrator and the two verified Local storage
    # selectors share one database transaction. Never initialize storage for
    # an existing user estate or use a legacy ENV destination for fresh setup.
    if protected_installer_stdin or (db.engine.dialect.name == 'postgresql' and User.query.first() is None):
        from app.artifact_storage.configuration import stage_fresh_local_storage
        from app.artifact_storage.runtime_lock import storage_runtime_pair_lock

        with storage_runtime_pair_lock():
            committed = False
            try:
                if User.query.first() is not None:
                    raise click.ClickException('First administrator bootstrap is no longer virgin.')
                if protected_installer_stdin:
                    # Keep even RBAC baseline writes in the virgin transaction.
                    seed_default_rbac(commit=False)
                    user = _new_initial_admin(username, email, password)
                db.session.add(user)
                db.session.flush()
                stage_fresh_local_storage(actor_id=user.id)
                db.session.commit()
                committed = True
            finally:
                if not committed:
                    # Discard the staged admin and selectors before releasing either fence.
                    db.session.rollback()
    else:
        db.session.add(user)
        db.session.commit()

    click.echo(f'Super administrator {username} created')


@click.command(
    'reset-admin-password',
    short_help='Reset a local database admin password explicitly.',
    help=(
        'Reset the password for an existing local database-managed admin or super administrator. '
        'This command does not create users, does not work for LDAP/SSO users, and is intended for controlled recovery only. '  # noqa: E501
        'The new password can come from --password, ADMIN_PASSWORD, or an interactive hidden prompt.'
    ),
)
@click.option(
    '--username',
    envvar='ADMIN_USERNAME',
    required=True,
    help='Existing local admin username to reset. Defaults to ADMIN_USERNAME when available.',
)
@click.option(
    '--password',
    envvar='ADMIN_PASSWORD',
    help='New password. Defaults to ADMIN_PASSWORD when available; prompts securely when omitted.',
)
@with_appcontext
def reset_admin_password(username: str, password: str | None) -> None:
    """Explicitly reset a local database administrator password."""

    username = _clean_env_value(username)
    if not username:
        raise click.ClickException('Username is required')

    if password is None:
        password = click.prompt('New admin password', hide_input=True, confirmation_prompt=True)

    password = _validate_admin_password(password)

    user = User.query.filter(
        User.username == username,
        User.deleted_at.is_(None),
    ).first()

    if user is None:
        raise click.ClickException(f'Active user {username!r} was not found')

    if user.auth_source != 'database':
        raise click.ClickException('Password reset is only supported for database-managed users')

    if not _is_admin_level_user(user):
        raise click.ClickException('Password reset through this command is restricted to admin-level users')

    user.set_password(password)
    db.session.commit()

    click.echo(f'Password reset completed for admin user {username}; existing sessions revoked')
