"""Synthetic disposable workspace protocol entry (no provider tokens or SSH)."""

import os
import sys
from pathlib import Path

from flask import Flask

from app.extensions.db import db
from app.infrastructure_automation.provider_operations import (
    AUTOMATION_PROVIDER_OPERATIONS_EXTENSION,
    AutomationProviderOperations,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    local_inventory_deployment_ref,
)
from app.secrets_pki import issuer_authority
from scripts.devcontainer.managed_ssh_evidence_protocol import write
from scripts.devcontainer.managed_ssh_evidence_workspace_job import workspace_job


def main():
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_SEPARATE_FIXTURE') == '1'
    os.environ.update(
        APP_ENV='development',
        KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW='1',
        KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID='1',
        KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT='kaori-automation',
        KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT='development',
        KAORI_INTERNAL_SECRET_STORE_PROVIDER='openbao',
        KAORI_INTERNAL_SECRET_STORE_ENDPOINT='https://secret-store:8200',
    )
    app = Flask(__name__)
    app.config.update(
        APP_ENV='development',
        TESTING=True,
        SQLALCHEMY_DATABASE_URI='postgresql://postgres:fixture-only@postgres:5432/kaori_fixture',
        SQLALCHEMY_ENGINE_OPTIONS={'isolation_level': 'READ COMMITTED', 'connect_args': {'connect_timeout': 5}},
    )
    db.init_app(app)
    issuer_authority._AUTHORITY_DIR = Path('/run/kaori/issuer-authority')

    def deny(*args, **kwargs):
        raise AssertionError('Unrelated operation prohibited')

    app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION] = AutomationProviderOperations(
        local_inventory_deployment_ref, deny, deny
    )
    with app.app_context():
        mode = os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_METADATA_WORKSPACE')
        if mode == 'status':
            from datetime import UTC, datetime

            from scripts.devcontainer.managed_ssh_evidence_protocol import frame
            from scripts.devcontainer.managed_ssh_metadata_status import status

            write(sys.stdout.buffer, status(frame(sys.stdin.buffer), now=datetime.now(UTC)))
            return
        if mode == 'collect':
            from datetime import datetime

            from app.commands.openbao import _read_deployment_metadata_token
            from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory import (
                collect_local_inventory,
            )
            from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
                resolve_local_inventory_scope,
            )
            from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import (
                EnrolledSSHVersion,
            )

            assert len(sys.argv) == 5
            _, instance, cluster, record, created = sys.argv
            scope = resolve_local_inventory_scope(int(instance), 'kaori-automation')
            result = collect_local_inventory(
                scope,
                token=_read_deployment_metadata_token(),
                expected_ssh=EnrolledSSHVersion(cluster, record, datetime.fromisoformat(created)),
            )
            print(
                f'Committed metadata: {result.observed_secret_count} records, including the verified enrolled version.'
            )
            print('Metadata only; access grants, trust, and execution unchanged.')
            return
        if os.getenv('KAORI_MANAGED_SSH_PREWARM') == '1':
            write(sys.stdout.buffer, {'schema': 'kaori.local.managed_ssh_job.ready.v1', 'job': 'workspace'})
        workspace_job(sys.stdin.buffer, sys.stdout.buffer)


if __name__ == '__main__':
    main()
