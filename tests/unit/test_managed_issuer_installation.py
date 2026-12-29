"""Installer plan is narrowly scoped and cannot overwrite native authority."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding


def leaf(label, key=None):
    key = key or Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=True)
        .sign(key, None)
        .public_bytes(serialization.Encoding.PEM)
        .decode()
    )


def test_exact_inspection_plan_has_distinct_never_signing_identities():
    from scripts.devcontainer import managed_issuer_installation as installer

    plan = installer.inspection_identity_plan(leaf('owner'), leaf('checker'))
    assert [row.purpose for row in plan] == ['owner', 'checker']
    assert len({row.mount for row in plan}) == 2
    assert len({row.policy for row in plan}) == 2
    for row in plan:
        assert row.mount == f'kaori-issuer-{row.purpose}-cert'
        assert row.policy == f'kaori-issuer-{row.purpose}-native'
        from app.integrations.secrets_management.secrets_pki.providers.openbao.policy_contract import _policy

        assert row.acl == _policy(
            ('auth/token/lookup-self', ('read',)),
            ('auth/token/renew-self', ('update',)),
            ('kaori-x300-issuer/keys/kubespray-issuer', ('read',)),
        )
        assert row.role_payload['token_policies'] == [row.policy]
        assert row.role_payload['token_no_default_policy'] is True
        assert row.role_payload['token_explicit_max_ttl'] == 900


def test_distinct_certificates_using_same_private_key_are_refused():
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
    from scripts.devcontainer import managed_issuer_installation as installer

    key = Ed25519PrivateKey.generate()
    with pytest.raises(SecretProviderError):
        installer.inspection_identity_plan(leaf('owner', key), leaf('checker', key))


@pytest.mark.parametrize(
    'fault', [None, 'bad-policy', 'bad-role', 'extra-role', 'wrong-cluster', 'wrong-key', 'nonroot']
)
def test_reconcile_is_create_only_and_rejects_drift_before_writes(monkeypatch, fault):
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
    from scripts.devcontainer import managed_issuer_installation as installer

    monkeypatch.setenv('APP_ENV', 'development')
    cluster = '12345678-1234-4234-9234-123456789abc'
    key = b'x' * 32
    binding = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        cluster,
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        sha256(key).hexdigest(),
    )
    plan = installer.inspection_identity_plan(leaf('owner'), leaf('checker'))
    owner, checker = plan

    class Transport:
        endpoint = 'https://secret-store:8200'
        namespace = ''

        def __init__(self):
            self.auth = {}
            self.data = {}
            self.writes = []

        def _request(self, path, *, token=None, method='GET', payload=None):
            if path == '/v1/sys/health':
                return 200, {
                    'initialized': True,
                    'sealed': False,
                    'standby': False,
                    'version': '2.7.3',
                    'cluster_id': 'different' if fault == 'wrong-cluster' else cluster,
                }
            if path == '/v1/auth/token/lookup-self':
                return 200, {'data': {'policies': ['other'] if fault == 'nonroot' else ['root']}}
            if path == '/v1/kaori-x300-issuer/keys/kubespray-issuer':
                import base64

                return 200, {
                    'data': {
                        'name': 'kubespray-issuer',
                        'type': 'ed25519',
                        'supports_signing': True,
                        'derived': False,
                        'exportable': fault == 'wrong-key',
                        'allow_plaintext_backup': False,
                        'deletion_allowed': False,
                        'imported_key': False,
                        'auto_rotate_period': 0,
                        'latest_version': 1,
                        'min_decryption_version': 1,
                        'min_encryption_version': 0,
                        'keys': {'1': {'public_key': base64.b64encode(key).decode()}},
                    }
                }
            if path == '/v1/sys/auth':
                return 200, {'data': dict(self.auth)}
            if method == 'LIST':
                prefix = path + '/'
                values = [name[len(prefix) :] for name in self.data if name.startswith(prefix)]
                return (200, {'data': {'keys': values}}) if values else (404, {})
            if method == 'POST':
                self.writes.append(path)
                if path.startswith('/v1/sys/auth/'):
                    self.auth[path.removeprefix('/v1/sys/auth/') + '/'] = payload
                else:
                    self.data[path] = payload
                return 204, {}
            return (200, {'data': self.data[path]}) if path in self.data else (404, {})

    transport = Transport()
    if fault == 'bad-policy':
        transport.data[f'/v1/sys/policies/acl/{checker.policy}'] = {'policy': 'path "*" { capabilities = ["sudo"] }'}
    if fault in ('bad-role', 'extra-role'):
        transport.auth[checker.mount + '/'] = {'type': 'cert'}
        transport.data[f'/v1/sys/policies/acl/{checker.policy}'] = {'policy': checker.acl}
        transport.data[f'/v1/auth/{checker.mount}/certs/{checker.purpose}'] = checker.role_payload | (
            {'token_policies': ['root']} if fault == 'bad-role' else {}
        )
        if fault == 'extra-role':
            transport.data[f'/v1/auth/{checker.mount}/certs/unexpected'] = checker.role_payload
    if fault is None:
        installer.reconcile_managed_inspection(transport, 'fixture-root', binding, plan)
        assert len(transport.writes) == 6
        installer.reconcile_managed_inspection(transport, 'fixture-root', binding, plan)
        assert len(transport.writes) == 6
    else:
        with pytest.raises(SecretProviderError):
            installer.reconcile_managed_inspection(transport, 'fixture-root', binding, plan)
        assert transport.writes == []


def test_possession_identity_is_distinct_and_only_signs_exact_key():
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
    from app.integrations.secrets_management.secrets_pki.providers.openbao.policy_contract import _policy
    from scripts.devcontainer import managed_issuer_installation as installer

    first_key = Ed25519PrivateKey.generate()
    inspection = installer.inspection_identity_plan(leaf('owner', first_key), leaf('checker'))
    with pytest.raises(SecretProviderError):
        installer.possession_identity_plan(inspection, leaf('same-key', first_key))
    row = installer.possession_identity_plan(inspection, leaf('possession'))
    assert row.purpose == 'possession' and row.mount == 'kaori-issuer-possession-cert'
    assert row.policy == 'kaori-issuer-possession-native'
    assert row.acl == _policy(
        ('auth/token/lookup-self', ('read',)),
        ('auth/token/renew-self', ('update',)),
        ('kaori-x300-issuer/keys/kubespray-issuer', ('read',)),
        ('kaori-x300-issuer/sign/kubespray-issuer', ('update',)),
    )
    assert 'token/create' not in row.acl and '*' not in row.acl and 'rotate' not in row.acl


def test_managed_compose_keeps_signer_behind_independent_namespace():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    overlay = yaml.safe_load((root / '.devcontainer/compose.managed-issuer.yml').read_text())
    services = overlay['services']
    for purpose in ('owner', 'checker', 'possession'):
        proxy = services[f'native-issuer-{purpose}-proxy']
        assert proxy['profiles'] == ['managed-issuer'] and proxy['read_only'] is True
        assert proxy['cap_drop'] == ['ALL'] and 'ports' not in proxy and 'privileged' not in proxy
        assert len(proxy['volumes']) == 1 and proxy['volumes'][0]['read_only'] is True
        assert proxy['volumes'][0]['source'].endswith('/issuer-' + purpose)
        if purpose != 'possession':
            assert proxy['network_mode'] == 'service:workspace'
        else:
            assert proxy.get('network_mode') is None
    job = services['managed-issuer-possession-job']
    assert job['network_mode'] == 'service:native-issuer-possession-proxy'
    assert job['entrypoint'] == ['python', '-B', '-m', 'scripts.devcontainer.managed_issuer_job']
    assert job['read_only'] is True and job['stdin_open'] is True and job['tty'] is False
    assert job['volumes'] == [
        {
            'type': 'volume',
            'source': 'managed_issuer_authority',
            'target': '/run/kaori/issuer-authority',
            'read_only': True,
            'volume': {'nocopy': True},
        }
    ]
    assert 'workspace' not in services and overlay['volumes']['managed_issuer_authority']['external'] is True


def test_startup_managed_identity_intake_uses_only_three_public_leaves(monkeypatch):
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration as native
    from scripts.devcontainer import managed_issuer_installation as installer

    certs = {purpose: leaf(purpose) for purpose in ('owner', 'checker', 'possession')}
    seen = []

    def read(path):
        seen.append(path)
        purpose = path.split('/')[3].removeprefix('issuer-').removesuffix('-public')
        return certs[purpose]

    monkeypatch.setattr(native, 'read_public_leaf', read)
    inspection, possession = installer.read_startup_managed_leaves()
    assert seen == [
        '/run/kaori/issuer-owner-public/client.crt',
        '/run/kaori/issuer-checker-public/client.crt',
        '/run/kaori/issuer-possession-public/client.crt',
    ]
    assert [item.purpose for item in inspection] == ['owner', 'checker'] and possession.purpose == 'possession'


def test_managed_fresh_pki_generates_three_additional_distinct_leaves(tmp_path):
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    subprocess.run(
        [
            'bash',
            str(root / 'scripts/setup/internal-pki.sh'),
            'kaori-dev-fresh-vscode-0123456789abcdef',
            str(tmp_path / 'ca'),
            str(tmp_path / 'pg'),
            'db',
            str(tmp_path / 'bao'),
            str(tmp_path / 'proxy'),
            '--managed-issuer',
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    keys = []
    for name in ('registration', 'checkpoint', 'issuer-owner', 'issuer-checker', 'issuer-possession'):
        directory = tmp_path / 'proxy' / name
        key = directory / 'client.key'
        assert key.stat().st_mode & 0o777 == 0o600
        cert = x509.load_pem_x509_certificate((directory / 'client.crt').read_bytes())
        keys.append(
            cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        )
    assert len(set(keys)) == 5


def test_fresh_installer_prepares_only_public_leaves_without_runtime_activation():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    prepare = yaml.safe_load((root / '.devcontainer/compose.managed-issuer-prepare.yml').read_text())
    assert set(prepare['services']) == {'native-startup-provision'}
    job = prepare['services']['native-startup-provision']
    assert job['environment'] == {'KAORI_MANAGED_ISSUER_PREPARE': '1'}
    assert len(job['volumes']) == 3
    for volume in job['volumes']:
        assert volume['source'].endswith('/client.crt')
        assert volume['read_only'] is True and volume['bind']['create_host_path'] is False
    installer = (root / 'scripts/devcontainer/fresh-install.sh').read_text()
    compose = (root / 'scripts/devcontainer/fresh-compose.sh').read_text()
    assert '--native-managed-issuer' in installer and 'managed-issuer-prepared-source' in installer
    assert 'compose.managed-issuer-prepare.yml' in compose
    lifecycle = (root / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'fresh-native-managed-issuer' in lifecycle and 'options=(--native-managed-issuer)' in lifecycle
    assert 'KAORI_MANAGED_ISSUER_WORKFLOW' not in installer + compose
