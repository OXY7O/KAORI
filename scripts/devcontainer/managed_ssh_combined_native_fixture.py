"""Synthetic disposable native root ceremony, not an operator implementation."""

import os

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from scripts.managed_ssh_combined_install_recovery import read_intake


def main():
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_COMBINED_FIXTURE') == '1'
    root = os.environ.pop('FIXTURE_ROOT')
    assert root.startswith('fixture-')
    project = os.environ['FIXTURE_PROJECT']
    source = os.environ['FIXTURE_SOURCE']
    image = os.environ['FIXTURE_JOB_IMAGE']
    cluster = os.environ['FIXTURE_CLUSTER']
    recovery = read_intake(project, source, image, cluster)
    transport = KV2HTTPTransport(
        endpoint=native.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env,
        ),
    )
    native._require_current_cluster(transport, cluster_id=cluster)
    code, data = transport._request(
        '/v1/auth/token/create',
        method='POST',
        token=root,
        payload={'policies': ['root'], 'ttl': '300s', 'explicit_max_ttl': '300s', 'renewable': False},
    )
    assert code == 200
    temporary = data['auth']['client_token']
    try:
        recovery.enroll(transport, temporary)
    finally:
        native._write(transport, temporary, '/v1/auth/token/revoke-self', {})
        assert transport._request('/v1/auth/token/lookup-self', token=temporary)[0] == 403
    recovery.present(transport)


if __name__ == '__main__':
    main()
