"""Real historical inventory requalification in disposable persisted scope.

The historical provider readback is a fixture representation, not a provider
publication or live lease. The exact canonical inventory is actually parsed
by the pinned EE, then independently rederived by the unchanged owner reader.
"""

from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.inventory_document import build_inventory_document, digest
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference, stored_document
from app.infrastructure_automation.kubernetes.inventory_receipt import committed_inventory_receipt_review
from app.infrastructure_automation.kubernetes.source_policy import ANSIBLE_CORE_VERSION
from app.models.automation import AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.models.vault import VaultInstance


def seed_fixture_inventory_receipt(connection_id, provider_id, parser):
    """Only exact disposable DB and public canonical document; no provider call."""
    from sqlalchemy import text
    from sqlalchemy.orm import load_only

    def inventory():
        connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True)
        assignments = (
            AutomationInventoryAssignment.query.filter_by(integration_instance_id=connection_id, enabled=True)
            .order_by(AutomationInventoryAssignment.id)
            .all()
        )
        assert connection is not None and connection.enabled is False
        return connection, build_inventory_document(
            connection,
            assignments,
            pod_cidr='10.233.64.0/18',
            service_cidr='10.233.0.0/18',
            allow_source_only_preparation=True,
        )

    with db.session.begin():
        assert db.session.execute(text('SELECT current_database()')).scalar_one() == 'kaori_test'
        assert db.session.execute(text('SELECT current_schema()')).scalar_one().startswith('activation_5184_')
        _, document = inventory()
    db.session.remove()
    # Native parser happens before any signed freshness or DB lock.
    reference_digest = sha256(canonical_statement(document)).hexdigest()
    assert parser(document) == reference_digest
    with db.session.begin():
        connection, actual = inventory()
        assert actual == document
        provider = db.session.get(IntegrationInstance, provider_id, populate_existing=True)
        row = (
            VaultInstance.query.options(load_only(VaultInstance.endpoint, VaultInstance.verify_ssl))
            .filter_by(integration_instance_id=provider_id)
            .one()
        )
        assert provider.provider_key == 'vault' and row.endpoint == 'https://vault.invalid' and row.verify_ssl
        reference = InventoryStoreReference(provider_id, 'vault', str(uuid4()), 'kv', connection_id, '')
        fingerprint = digest(stored_document(reference, actual))
        receipt = {
            'schema_version': 1,
            'provider_origin_sha256': sha256(row.endpoint.encode('utf-8')).hexdigest(),
            'source_repository': actual['source_repository'],
            'source_sha': actual['source_sha'],
            'pod_cidr': actual['config']['pod_cidr'],
            'service_cidr': actual['config']['service_cidr'],
            'provider_id': provider_id,
            'provider_key': 'vault',
            'cluster_id': reference.cluster_id,
            'mount': reference.mount,
            'fingerprint': fingerprint,
            'host_registry_fingerprint': actual['host_registry_fingerprint'],
            'version': 1,
            'observed_at': datetime.now(UTC).isoformat(),
            'execution_authorized': False,
            'ansible_inventory_parser': 'verified',
            'ansible_core_version': ANSIBLE_CORE_VERSION,
        }
        assert 'local_inventory_store_receipt' not in connection.metadata_json
        connection.metadata_json = {**connection.metadata_json, 'local_inventory_store_receipt': receipt}
    db.session.remove()
    with db.session.begin():
        connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True)
        observed = committed_inventory_receipt_review(connection)
        assert observed.state == 'historical_aligned' and observed.fingerprint == fingerprint
        assert observed.parser_verified and observed.execution_authorized is False
    db.session.remove()
    return observed
