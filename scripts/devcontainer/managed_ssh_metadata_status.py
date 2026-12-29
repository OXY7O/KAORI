"""Read-only exact committed metadata status; no provider or operational action."""

import os
import runpy
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import select

from app.extensions.db import db
from app.infrastructure_automation.host_access_reference import _current_collection, _current_secret_version
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    require_local_inventory_source,
    resolve_local_inventory_scope,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import (
    EnrolledSSHVersion,
    require_enrolled_scope,
)
from app.models.integration import IntegrationInstance
from app.models.secrets_pki import (
    SecretInventoryCollectionState,
    SecretProviderRepresentation,
    SecretVersionObservation,
)
from app.secrets_pki.issuer_authority import _read_authority_file
from scripts.devcontainer.managed_issuer_host_controller import verify_install_permit
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_protocol import decode, frame, write
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import Receipt
from scripts.devcontainer.managed_ssh_metadata_plan import verify_metadata_permit

SCHEMA = 'kaori.local.managed_ssh_metadata.status.v1'
RESULT = 'kaori.local.managed_ssh_metadata.status_result.v1'


def _deny():
    return ValueError('Managed SSH metadata status refused; preserve target.')


def _utc(value):
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise _deny()
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def collection_status(issuer, receipt, collection, representation, version, *, rows, now):
    """Generation is stable across observations; refresh before 24h gate."""
    state = (
        None
        if collection is None
        else dict(
            status=collection.status,
            count=collection.observed_count,
            observed=str(_utc(collection.last_observed_at)),
            committed=str(_utc(collection.last_committed_at)),
        )
    )
    row = (
        None
        if representation is None
        else dict(
            id=representation.id,
            current=representation.current_version,
            observed=str(_utc(representation.last_observed_at)),
            status=representation.observation_status,
        )
    )
    revision = (
        None
        if version is None
        else dict(
            version=version.version,
            observed=str(_utc(version.last_observed_at)),
            destroyed=version.destroyed,
            deletion=version.provider_deletion_time,
            created=version.provider_created_time,
        )
    )
    generation = sha256(
        canonical_statement(
            dict(
                schema='kaori.local.managed_ssh_metadata_generation.v1',
                instance=issuer.issuer_instance_id,
                receipt_ref=receipt.ref,
                collection=state,
                observed_rows=[
                    dict(
                        id=entry.id,
                        path=entry.path,
                        current=entry.current_version,
                        observed=str(_utc(entry.last_observed_at)),
                        status=entry.observation_status,
                    )
                    for entry in sorted(rows, key=lambda entry: entry.id)
                ],
                representation=row,
                version=revision,
            )
        )
    ).hexdigest()
    current = (
        collection is not None
        and type(collection.observed_count) is int
        and 0 < len(rows) == collection.observed_count <= 200
        and all(
            entry.last_observed_at == collection.last_observed_at and entry.observation_status == 'observed'
            for entry in rows
        )
        and representation is not None
        and version is not None
        and representation.path == 'ssh-enrollment/' + receipt.record
        and representation.observation_status == 'observed'
        and representation.current_version == 1
        and _current_collection(representation, collection, now)
        and _current_secret_version(representation, version, now)
        and datetime.fromisoformat(version.provider_created_time) == datetime.fromisoformat(receipt.created_at)
    )
    due = not current or any(
        now - _utc(v) >= timedelta(hours=12) for v in (collection.last_observed_at, collection.last_committed_at)
    )
    return dict(schema=RESULT, generation=generation, due=due)


def status(message, *, now):
    try:
        if (
            type(message) is not dict
            or set(message) != {'schema', 'project', 'source', 'issuer_install', 'receipt', 'permit', 'identity_pin'}
            or message['schema'] != SCHEMA
        ):
            raise _deny()
        pin = bytes.fromhex(_read_authority_file('root.pub').decode('ascii').strip())
        issuer = verify_install_permit(
            decode(message['issuer_install'], 16384), pin, project=message['project'], source=message['source'], now=now
        )
        receipt = Receipt(**message['receipt'])
        verify_metadata_permit(decode(message['permit'], 16384), pin, issuer, receipt, message['identity_pin'], now=now)
        scope = resolve_local_inventory_scope(issuer.issuer_instance_id, 'kaori-automation')
        # The canonical collector serializes on provider identity then native
        # provider row. Take the same locks for this rollback-only projection:
        # never hash a mixed collection/representation generation mid-commit.
        identity = db.session.get(
            IntegrationInstance, issuer.issuer_instance_id, populate_existing=True, with_for_update=True
        )
        require_local_inventory_source(scope, identity=identity, lock=True)
        require_enrolled_scope(
            scope, EnrolledSSHVersion(receipt.cluster, receipt.record, datetime.fromisoformat(receipt.created_at))
        )
        collection = db.session.scalar(
            select(SecretInventoryCollectionState).where(
                SecretInventoryCollectionState.integration_instance_id == issuer.issuer_instance_id,
                SecretInventoryCollectionState.provider_namespace == '',
                SecretInventoryCollectionState.mount == 'kaori-automation',
            )
        )
        representations = db.session.scalars(
            select(SecretProviderRepresentation)
            .where(
                SecretProviderRepresentation.integration_instance_id == issuer.issuer_instance_id,
                SecretProviderRepresentation.provider_namespace == '',
                SecretProviderRepresentation.mount == 'kaori-automation',
                SecretProviderRepresentation.provider_key == 'openbao',
                SecretProviderRepresentation.representation_role == 'material_authority',
                SecretProviderRepresentation.observation_status == 'observed',
            )
            .order_by(SecretProviderRepresentation.id)
            .limit(201)
        ).all()
        records = [row for row in representations if row.path == 'ssh-enrollment/' + receipt.record]
        if len(records) > 1:
            raise _deny()
        representation = records[0] if records else None
        version = None
        if representation is not None:
            version = db.session.scalar(
                select(SecretVersionObservation).where(
                    SecretVersionObservation.representation_id == representation.id,
                    SecretVersionObservation.version == 1,
                )
            )
        return collection_status(issuer, receipt, collection, representation, version, rows=representations, now=now)
    except Exception:
        raise _deny() from None
    finally:
        db.session.rollback()


def main():
    try:
        if (
            sys.argv[1:]
            or os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW') != '1'
            or os.getenv('KAORI_MANAGED_SSH_METADATA_STATUS_JOB') != '1'
            or os.geteuid() != 1000
            or sys.stdin.isatty()
            or sys.stdout.isatty()
        ):
            raise _deny()
        os.environ.update(runpy.run_path('.vscode/automation-review.py')['publisher_review_scope']())
        from contextlib import redirect_stdout

        with redirect_stdout(sys.stderr):
            from run import app
        with app.app_context():
            write(sys.stdout.buffer, status(frame(sys.stdin.buffer), now=datetime.now(UTC)))
        return 0
    except Exception:
        print('MANAGED_SSH_METADATA_STATUS=REFUSED; preserve target.', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
