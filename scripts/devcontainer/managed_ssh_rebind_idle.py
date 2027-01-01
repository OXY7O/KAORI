"""Maintenance idle proof, independent of expired SSH publication evidence.

This read-only proof permits no key, signing, proof, host or execution action.
The protected installer separately qualifies the installed runtime and stops
its controllers. Never use this proof to authorize a credential request.
"""

from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
import sys
from datetime import UTC, datetime, timedelta

from app.common.credential_version_proof import canonical_statement


def _deny():
    return ValueError('Managed SSH rebind idle proof refused')


def _time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() != timedelta(0) or stamp.isoformat() != value:
        raise _deny()
    return stamp


def require_inactive(*, events, marker, project, connection_id, now):
    from app.infrastructure_automation.managed_ssh_evidence_status import FIELDS, SCHEMA

    try:
        if (
            now.utcoffset() != timedelta(0)
            or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project)
            or type(connection_id) is not int
            or connection_id <= 0
            or type(events) is not list
            or len(events) > 4096
        ):
            raise _deny()
        for row in events:
            if (
                type(row) is not dict
                or row.get('schema') != 'kaori.local.managed_ssh_evidence_request.v1'
                or row.get('purpose') != 'prepare-public-ssh-evidence'
                or row.get('state') != 'requested'
                or type(row.get('connection_id')) is not int
                or row.get('connection_id') != connection_id
            ):
                raise _deny()
            requested, expiry = _time(row['requested_at']), _time(row['expires_at'])
            if not requested < expiry <= requested + timedelta(minutes=10) or requested > now or expiry > now:
                raise _deny()
        if marker is not None:
            value = json.loads(marker)
            if (
                type(marker) is not bytes
                or len(marker) > 4096
                or canonical_statement(value) != marker
                or set(value) != FIELDS
                or value['schema'] != SCHEMA
                or value['project'] != project
                or value['connection_id'] != connection_id
                or value['status'] not in ('idle', 'ready', 'attention', 'preparing')
                or not all(
                    re.fullmatch(r'[a-f0-9]{64}', value[k])
                    for k in (
                        'deployment_ref',
                        'key_sha256',
                        'plan_ref',
                        'install_ref',
                    )
                )
                or not re.fullmatch(r'[a-f0-9]{40}', value['source_sha'])
                or not re.fullmatch(r'sha256:[a-f0-9]{64}', value['job_image'])
            ):
                raise _deny()
            observed = _time(value['observed_at'])
            # Fresh idle/ready could admit a request; preparing might own a
            # live attempt. A stale marker cannot admit a new request. A
            # fresh attention marker is non-admitting.
            if observed > now or (observed >= now - timedelta(minutes=2) and value['status'] != 'attention'):
                raise _deny()
        return {'state': 'inactive'}
    except Exception:
        raise _deny() from None


def observe(packet, *, now):
    from sqlalchemy import select

    from app.extensions.db import db
    from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
    from app.infrastructure_automation.managed_ssh_evidence_request import _ACTION, _TARGET
    from app.infrastructure_automation.managed_ssh_evidence_status import DIRECTORY, controller_marker
    from app.infrastructure_automation.security_review import begin_security_review_transaction
    from app.models.audit import AuditEvent
    from app.models.integration import IntegrationInstance

    try:
        if (
            type(packet) is not dict
            or set(packet) != {'schema', 'project', 'source', 'connection_id'}
            or packet['schema'] != 'kaori.automation.managed_ssh_rebind_idle.v1'
            or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', packet['project'])
            or not re.fullmatch(r'[a-f0-9]{40}', packet['source'])
            or type(packet['connection_id']) is not int
            or not 0 < packet['connection_id'] <= 2147483647
            or subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True, timeout=5).strip() != packet['source']
            or subprocess.check_output(
                ['git', 'status', '--porcelain', '--untracked-files=all'], text=True, timeout=5
            ).strip()
        ):
            raise _deny()
        cid = packet['connection_id']
        # Request writers hold this exact advisory transaction across the
        # admission check and committed audit append. Wait for those writers
        # before inspecting history; lock timeout refuses maintenance.
        begin_security_review_transaction()
        connection = db.session.get(IntegrationInstance, cid, populate_existing=True)
        if (
            connection is None
            or connection.environment != 'development'
            or not is_source_only_inventory_preparation(connection)
        ):
            raise _deny()
        # A failed current-publication selection is NOT evidence of idle.
        # Inspect all committed owner request records (bounded) directly.
        events = list(
            db.session.scalars(
                select(AuditEvent.metadata_json)
                .where(
                    AuditEvent.target_type == _TARGET,
                    AuditEvent.target_id == str(cid),
                    AuditEvent.action == _ACTION,
                )
                .limit(4097)
            )
        )
        marker = controller_marker(cid)
        if marker is None:
            try:
                (DIRECTORY / f'managed-ssh-status-{cid}.json').lstat()
            except FileNotFoundError:
                pass
            else:
                raise _deny()
        result = require_inactive(events=events, marker=marker, project=packet['project'], connection_id=cid, now=now)
        if controller_marker(cid) != marker:
            raise _deny()
        return result
    except Exception:
        raise _deny() from None
    finally:
        db.session.rollback()


def main():
    try:
        if (
            os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW') != '1'
            or os.getenv('KAORI_MANAGED_SSH_REBIND_IDLE') != '1'
            or os.geteuid() != 1000
            or sys.stdin.isatty()
            or sys.stdout.isatty()
        ):
            raise _deny()
        raw = sys.stdin.buffer.read(4097)
        if not raw.endswith(b'\n') or len(raw) > 4096:
            raise _deny()
        packet = json.loads(raw)
        if canonical_statement(packet) + b'\n' != raw:
            raise _deny()
        os.environ.update(runpy.run_path('.vscode/automation-review.py')['publisher_review_scope']())
        from contextlib import redirect_stdout

        with redirect_stdout(sys.stderr):
            from run import app
        with app.app_context():
            result = observe(packet, now=datetime.now(UTC))
        sys.stdout.buffer.write(canonical_statement(result) + b'\n')
        sys.stdout.buffer.flush()
        return 0
    except Exception:
        print('MANAGED_SSH_REBIND_IDLE=REFUSED', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
