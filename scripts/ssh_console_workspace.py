"""Read-only exact console target preparation for the independent operator.

This deliberately does not require a still-current credential-use grant to
prepare public console evidence. A console envelope is not authorization;
the existing trust writer still requires the current exact active grant.
"""
from __future__ import annotations

import argparse
import os
import runpy
import sys
from contextlib import redirect_stdout
from dataclasses import asdict
from datetime import UTC, datetime

from sqlalchemy import select

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.host_enrollment import get_enrollment_connection, get_scoped_host_assignment
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.security_review import is_local_super_checker, local_security_review_enabled
from app.infrastructure_automation.ssh_trust_authority import console_target
from app.infrastructure_automation.ssh_trust_lifecycle import latest_host_trust_revision
from app.models.automation import AutomationHostAccessBinding, AutomationInventoryAssignment
from app.models.user import User


def console_checker_query(checker_id: int):
    # User has eager joined relationships; PostgreSQL must lock only the
    # canonical User row, as the existing permission checker already does.
    return select(User).where(User.id == checker_id).with_for_update(of=User).execution_options(populate_existing=True)


def prepare_targets(connection_id: int, checker_id: int) -> bytes:
    now = datetime.now(UTC)
    connection = get_enrollment_connection(connection_id)
    checker = db.session.execute(console_checker_query(checker_id)).scalar_one_or_none()
    if (
        not local_security_review_enabled() or connection is None
        or not is_source_only_inventory_preparation(connection)
        or checker is None or not is_local_super_checker(checker)
        or not lock_explicit_permissions(
            checker_id, {'integrations.manage', 'inventory.view', 'secrets_pki.view', 'roles.manage', 'users.manage'}
        )
    ):
        raise ValueError('Exact console review scope unavailable.')
    assignments = db.session.scalars(
        select(AutomationInventoryAssignment)
        .where(AutomationInventoryAssignment.integration_instance_id == connection_id,
               AutomationInventoryAssignment.enabled.is_(True))
        .order_by(AutomationInventoryAssignment.id).limit(33)
    ).all()
    if not 0 < len(assignments) <= 32:
        raise ValueError('Bounded registered host set required.')
    result = []
    for row in assignments:
        assignment = get_scoped_host_assignment(connection_id, row.host_id, lock=True)
        if assignment is None:
            raise ValueError('Current host assignment changed.')
        binding = db.session.get(AutomationHostAccessBinding, assignment.id, populate_existing=True, with_for_update=True)
        if binding is None or not lock_explicit_permissions(binding.recorded_by_user_id, {'integrations.manage', 'inventory.view'}):
            raise ValueError('Reviewed host reference unavailable.')
        latest = latest_host_trust_revision(assignment.id, lock=True)
        if latest is not None and latest.lifecycle_status != 'revoked':
            raise ValueError('Existing trust must be preserved; explicit lifecycle transition required.')
        next_revision = 1 if latest is None else latest.revision_number + 1
        target = console_target(assignment, binding, revision_number=next_revision,
                                requester_id=binding.recorded_by_user_id, verifier_id=checker_id)
        if target is None or binding.recorded_at.utcoffset() is None or binding.recorded_at > now:
            raise ValueError('Exact independent console target unavailable.')
        result.append({'host': assignment.host.name, 'binding_recorded_at': binding.recorded_at.isoformat(),
                       'target': asdict(target)})
    return canonical_statement({'connection_id': connection_id, 'targets': result})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--connection', type=int, required=True)
    parser.add_argument('--checker', type=int, required=True)
    args = parser.parse_args()
    try:
        if os.getenv('APP_ENV') != 'development' or min(args.connection, args.checker) <= 0:
            raise ValueError('Development review required.')
        os.environ.update(runpy.run_path('.vscode/automation-review.py')['publisher_review_scope']())
        with redirect_stdout(sys.stderr):
            from run import app
            with app.app_context():
                try:
                    result = prepare_targets(args.connection, args.checker)
                finally:
                    db.session.rollback()
        sys.stdout.buffer.write(result)
    except Exception:
        raise SystemExit('Console target preparation refused; no state changed.') from None


if __name__ == '__main__':
    main()
