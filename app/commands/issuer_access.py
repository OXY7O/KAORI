"""Canonical installer-facing issuer Access diagnostic; never writes state."""

import click
from flask.cli import with_appcontext
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.extensions.db import db
from app.secrets_pki.issuer_access_bootstrap import IssuerAccessBootstrapDenied, prepare_initial_issuer_access_plan


@click.command('plan-initial-issuer-access')
@click.option('--deployment-ref', required=True, help='Exact signed deployment receipt selector.')
@with_appcontext
def plan_initial_issuer_access(deployment_ref: str) -> None:
    """Read current canonical Access eligibility and print an authorization digest only."""
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise click.ClickException('Clean installer diagnostic session required.')
    try:
        if db.engine.dialect.name != 'postgresql':
            raise IssuerAccessBootstrapDenied('PostgreSQL diagnostic session required.')
        db.session.execute(text('SET TRANSACTION READ ONLY'))
        plan = prepare_initial_issuer_access_plan(deployment_ref)
        click.echo('INITIAL_ISSUER_ACCESS_PLAN=' + ('AUTHORIZATION_REQUIRED' if plan.assignments else 'NO_CHANGE'))
        click.echo('PLAN_SHA256=' + plan.authorization_digest)
        click.echo('PROPOSED_ROLE_ASSIGNMENTS=' + str(len(plan.assignments)))
        click.echo('ROLE_ASSIGNMENT_AUTHORIZED=NO')
    except (IssuerAccessBootstrapDenied, SQLAlchemyError):
        raise click.ClickException('Initial issuer Access plan unavailable; no changes made.') from None
    finally:
        db.session.rollback()


@click.command('assign-initial-issuer-access')
@click.option('--deployment-ref', required=True)
@click.option('--plan-sha256', required=True)
@click.option('--nonce', required=True)
@with_appcontext
def assign_initial_issuer_access_command(deployment_ref: str, plan_sha256: str, nonce: str) -> None:
    """Assign only the exact independently signed initial issuer role plan."""
    from app.secrets_pki.issuer_access_writer import assign_initial_issuer_access

    try:
        count = assign_initial_issuer_access(deployment_ref, plan_sha256, nonce)
    except (ValueError, SQLAlchemyError):
        raise click.ClickException('Initial issuer Access assignment denied; no changes made.') from None
    click.echo(f'INITIAL_ISSUER_ACCESS_ASSIGNMENTS={count}')
    click.echo('SCOPED_GRANTS_CREATED=0')


@click.command('prepare-initial-issuer-access-intent')
@click.option('--deployment-ref', required=True)
@click.option('--plan-sha256', required=True)
@click.option('--nonce', required=True)
@click.option('--verify', is_flag=True)
@with_appcontext
def prepare_initial_issuer_access_intent(deployment_ref: str, plan_sha256: str, nonce: str, verify: bool) -> None:
    """Read-only exact intent proposal or protected signed-intent readback."""
    from datetime import UTC, datetime

    from app.secrets_pki.issuer_access_bootstrap import (
        initial_role_intent_statement,
        inspect_initial_role_authorization,
        refuse_consumed_initial_role_authorization,
    )
    from app.secrets_pki.issuer_access_writer import _read_operator_authority

    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise click.ClickException('Clean diagnostic session required.')
    try:
        if db.engine.dialect.name != 'postgresql':
            raise ValueError('PostgreSQL required')
        session.execute(text('SET TRANSACTION READ ONLY'))
        now = datetime.now(UTC)
        plan = prepare_initial_issuer_access_plan(deployment_ref, now=now)
        if plan.authorization_digest != plan_sha256 or not plan.assignments:
            raise ValueError('Plan changed')
        if verify:
            pin, raw = _read_operator_authority(plan_sha256, nonce)
            proof = inspect_initial_role_authorization(raw, pin, plan, now=now)
            if proof.nonce != nonce:
                raise ValueError('Nonce changed')
            refuse_consumed_initial_role_authorization(proof)
            click.echo('INITIAL_ISSUER_ACCESS_INTENT_VERIFIED=' + proof.evidence_ref)
        else:
            click.echo(initial_role_intent_statement(plan, nonce, now=now).decode('ascii'), nl=False)
    except (ValueError, SQLAlchemyError):
        raise click.ClickException('Initial issuer Access intent unavailable; no changes made.') from None
    finally:
        session.rollback()
