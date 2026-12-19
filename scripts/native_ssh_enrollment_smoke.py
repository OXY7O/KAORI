import os
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from flask import Flask

from app.bootstrap.ssh_credential_enrollment import (
    SSHEnrollmentScope,
    enroll_ssh_credential,
    enrollment_policies,
)
from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.ssh_credential_material import SCHEMA

os.environ['APP_ENV'] = 'development'
os.environ['INTEGRATION_OPENBAO_ALLOWED_ORIGINS'] = 'https://secret-store:8200'
os.environ['INTEGRATION_OPENBAO_CA_BUNDLE'] = '/qa-ca.pem'
app = Flask(__name__)
app.config['APP_ENV'] = 'development'
session = requests.Session()
session.verify = '/qa-ca.pem'
session.trust_env = False
root = None


def request(method, path, data=None, *, token=None, statuses=(200, 204)):
    response = session.request(
        method,
        'https://secret-store:8200/v1/' + path,
        json=data,
        headers={'X-Vault-Token': token or root} if (token or root) else {},
        timeout=3,
    )
    if response.status_code not in statuses:
        raise RuntimeError(f'{method} {path.split("/")[0]} unexpected HTTP {response.status_code}')
    return response.json() if response.content else {}


for _ in range(30):
    try:
        request('GET', 'sys/health', statuses=(501,))
        break
    except requests.exceptions.SSLError:
        raise RuntimeError('Disposable OpenBao could not establish verified TLS') from None
    except requests.ConnectionError:
        time.sleep(0.3)
else:
    raise RuntimeError('Disposable OpenBao did not become reachable')

bootstrap = request('PUT', 'sys/init', {'secret_shares': 1, 'secret_threshold': 1})
root = bootstrap['root_token']
request('PUT', 'sys/unseal', {'key': bootstrap['keys'][0]})
del bootstrap
cluster = request('GET', 'sys/health')['cluster_id']
request('POST', 'sys/mounts/kaori-automation', {'type': 'kv', 'options': {'version': '2'}})
request('POST', 'kaori-automation/config', {'cas_required': True})
receipt_scope = SSHEnrollmentScope(cluster, str(uuid4()), datetime.now(UTC) + timedelta(seconds=150))
policies = enrollment_policies(receipt_scope)
record = 'kaori-automation/data/ssh-enrollment/' + receipt_scope.record_id
metadata = 'kaori-automation/metadata/ssh-enrollment/' + receipt_scope.record_id
for name, acl in policies.values():
    request('PUT', 'sys/policies/acl/' + name, {'policy': acl})
request('PUT', 'sys/policies/acl/qa-metadata-only', {'policy': 'path "' + metadata + '" { capabilities = ["read"] }'})


def token(policy):
    return request(
        'POST',
        'auth/token/create',
        {
            'policies': [policy],
            'no_default_policy': True,
            'renewable': False,
            'ttl': '140s',
        },
    )['auth']['client_token']


key = Ed25519PrivateKey.generate()
payload = {
    'schema': SCHEMA,
    'username': 'qa-operator',
    'private_key': key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
    ).decode('ascii'),
}
with app.app_context():

    def run(verify_existing=False):
        writer, verifier = [token(policies[p][0]) for p in ('writer', 'verifier')]
        request('GET', record, token=writer, statuses=(403,))
        request('GET', 'kaori-automation/data/unrelated', token=verifier, statuses=(403,))
        receipt = enroll_ssh_credential(
            receipt_scope,
            writer_token=writer,
            verifier_token=verifier,
            load_payload=lambda: payload,
            authority_current=lambda: True,
            verify_existing=verify_existing,
        )
        for used in (writer, verifier):
            request('GET', 'auth/token/lookup-self', token=used, statuses=(403,))
        return receipt

    assert run().created and not run(verify_existing=True).created
    try:
        run()
    except SecretProviderError:
        pass
    else:
        raise AssertionError('Existing record accepted for creation')
    read_metadata = token('qa-metadata-only')
    assert request('GET', metadata, token=read_metadata)['data']['current_version'] == 1
    request('GET', record + '?version=1', token=read_metadata, statuses=(403,))
    request('POST', 'auth/token/revoke', {'token': read_metadata})
print(
    'PASS: OpenBao 2.7.3 TLS, CAS v1, verification-only repeat, existing-create refusal, exact scope, retirement, metadata cannot read key'
)
