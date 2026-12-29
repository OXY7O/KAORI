"""Disposable native installer admission; never a live recovery command."""

from __future__ import annotations

import json
import os
import sys

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from scripts.managed_ssh_evidence_install_recovery import ManagedSSHInstallRecovery


def main():
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_INSTALLER_FIXTURE') == '1'
    root = os.environ.pop('FIXTURE_ROOT')
    assert root.startswith('fixture-')
    message = json.load(sys.stdin)
    packet = message['packet']
    transport = KV2HTTPTransport(
        endpoint=native.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env,
        ),
    )
    native._require_current_cluster(transport, cluster_id=packet['cluster'])
    code, data = transport._request(
        '/v1/auth/token/create',
        method='POST',
        token=root,
        payload={'policies': ['root'], 'ttl': '120s', 'explicit_max_ttl': '120s', 'renewable': False},
    )
    assert code == 200
    temporary = data['auth']['client_token']
    recovery = ManagedSSHInstallRecovery(
        packet['project'], packet['source'], packet['image'], packet['cluster'], message
    )
    try:
        recovery.enroll(transport, temporary)
        # Reconcile exact complete installation within the same synthetic
        # authorized root lifetime; the second call is no-op, not a retry.
        exact = ManagedSSHInstallRecovery(
            packet['project'], packet['source'], packet['image'], packet['cluster'], message
        )
        exact.enroll(transport, temporary)
    finally:
        native._write(transport, temporary, '/v1/auth/token/revoke-self', {})
        assert transport._request('/v1/auth/token/lookup-self', token=temporary)[0] == 403
    _, installed, _ = recovery.validate()
    recovery.present(transport)
    print(
        canonical_statement(
            dict(
                schema='kaori.local.managed_ssh_native_installed.v1',
                install_ref=installed.evidence_ref,
                plan_ref=installed.plan_fingerprint,
                temporary_authority='retired',
            )
        ).decode(),
        flush=True,
    )


if __name__ == '__main__':
    main()
