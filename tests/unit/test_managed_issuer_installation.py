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


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'bad-signature',
        'wrong-project',
        'wrong-source',
        'wrong-installed-source',
        'wrong-cluster',
        'wrong-key',
        'expired',
        'extra-purpose',
        'duplicate-leaf',
        'cohort-conflict',
    ],
)
def test_existing_issuer_upgrade_requires_signed_cohort_and_preserves_existing_key(monkeypatch, fault, capsys):
    from dataclasses import asdict
    from types import SimpleNamespace

    from app.access.scope_policy import CredentialIssuerScope
    from app.common.credential_version_proof import canonical_statement
    from app.secrets_pki.issuer_authority import DeploymentAuthority
    from scripts import managed_issuer_upgrade_recovery as upgrade

    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_LOCAL_ISSUER_RECOVERY', '1')
    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    source = 'a' * 40
    cluster = '12345678-1234-4234-9234-123456789abc'
    now = datetime.now(UTC)
    root = Ed25519PrivateKey.generate()
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', cluster, '', 'kaori-x300-issuer', 'kubespray-issuer', 1, 'e' * 64
    )
    scope = CredentialIssuerScope(1, 'openbao', '', 'kaori-automation', 'd' * 64)
    authority = DeploymentAuthority(
        scope, binding, 1, 2, now - timedelta(minutes=1), now + timedelta(hours=1), 'f' * 64
    )
    monkeypatch.setattr(
        upgrade, '_read_authority_file', lambda name: root.public_key().public_bytes_raw().hex().encode()
    )
    monkeypatch.setattr(
        upgrade, 'resolve_deployment_authority', lambda selected, now: authority if selected == scope else None
    )
    value = {
        'schema': upgrade.SCHEMA,
        'state': 'active',
        'project': project,
        'source_sha': source,
        'installed_source_sha': 'c' * 40,
        'cluster_id': cluster,
        'scope': asdict(scope),
        'deployment_evidence_ref': authority.evidence_ref,
        'key_sha256': binding.key_sha256,
        'certificates': {p: leaf(p) for p in ('owner', 'checker', 'possession')},
        'issued_at': (now - timedelta(seconds=1)).isoformat(),
        'expires_at': (now + timedelta(minutes=5)).isoformat(),
    }
    if fault == 'wrong-project':
        value['project'] = 'kaori-dev-fresh-vscode-abcdef0123456789'
    if fault == 'wrong-source':
        value['source_sha'] = 'b' * 40
    if fault == 'wrong-installed-source':
        value['installed_source_sha'] = 'b' * 40
    if fault == 'wrong-cluster':
        value['cluster_id'] = '00000000-0000-4000-8000-000000000001'
    if fault == 'wrong-key':
        value['key_sha256'] = '9' * 64
    if fault == 'expired':
        value['issued_at'] = (now - timedelta(minutes=2)).isoformat()
        value['expires_at'] = (now - timedelta(minutes=1)).isoformat()
    if fault == 'extra-purpose':
        value['certificates']['other'] = leaf('other')
    if fault == 'duplicate-leaf':
        value['certificates']['possession'] = value['certificates']['owner']
    signing = Ed25519PrivateKey.generate() if fault == 'bad-signature' else root
    envelope = {'payload': value, 'signature': signing.sign(canonical_statement(value)).hex()}
    recovery = upgrade.ManagedIssuerUpgradeRecovery(cluster, project, source, envelope, installed_source='c' * 40)
    writes = []

    def check_authority(transport, token, observed):
        assert observed == binding

    def pending(transport, token, plans):
        assert [p.purpose for p in plans] == ['owner', 'checker', 'possession']
        if fault == 'cohort-conflict':
            raise ValueError('conflicting possession role')
        return [] if writes else [('/v1/sys/policies/acl/fixture', {'policy': 'fixture'})]

    monkeypatch.setattr(upgrade, '_authority', check_authority)
    monkeypatch.setattr(upgrade, '_pending', pending)
    monkeypatch.setattr(upgrade.bootstrap, '_write', lambda transport, token, path, data: writes.append(path))
    monkeypatch.setattr(upgrade, '_require_current_cluster', lambda *a, **k: None)
    transport = SimpleNamespace(endpoint=binding.endpoint, namespace='')
    if fault:
        with pytest.raises(ValueError):
            recovery.enroll(transport, 'fixture-root')
        assert not writes
    else:
        recovery.enroll(transport, 'fixture-root')
        assert recovery.completed and len(writes) == 1
        recovery.present(transport)
        assert 'existing key preserved' in capsys.readouterr().out
        with pytest.raises(ValueError):
            recovery.enroll(transport, 'fixture-root')


@pytest.mark.parametrize('fault', [None, 'different-public-ca', 'partial-existing', 'foreign-config'])
def test_existing_ca_prepares_distinct_purpose_leaves_without_rotation(tmp_path, fault):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa

    from scripts.devcontainer.managed_issuer_leaf_prepare import prepare_leaves

    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    now = datetime.now(UTC)
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    (state / 'ca').mkdir(mode=0o700)
    (state / 'proxy-identities').mkdir(mode=0o700)
    config = tmp_path / 'config'
    config.mkdir()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, project + ' local UAT CA')])
    ca = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = ca.public_bytes(serialization.Encoding.PEM)
    ca_key = state / 'ca/ca.key'
    ca_key.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    ca_key.chmod(0o600)
    before = ca_key.read_bytes()
    (state / 'ca/ca.crt').write_bytes(pem)
    (state / 'public-ca.crt').write_bytes(leaf('foreign').encode() if fault == 'different-public-ca' else pem)
    for purpose in ('owner', 'checker', 'possession'):
        (config / f'issuer-{purpose}-proxy.hcl').write_text('fixture-' + purpose)
    if fault == 'partial-existing':
        (state / 'proxy-identities/issuer-owner').mkdir(mode=0o700)
    if fault in ('different-public-ca', 'partial-existing'):
        with pytest.raises(ValueError):
            prepare_leaves(state, project, config, now=now)
    else:
        first = prepare_leaves(state, project, config, now=now)
        assert set(first) == {'owner', 'checker', 'possession'}
        assert len(set(first.values())) == 3
        if fault == 'foreign-config':
            (config / 'issuer-possession-proxy.hcl').write_text('changed')
            with pytest.raises(ValueError):
                prepare_leaves(state, project, config, now=now)
        else:
            assert prepare_leaves(state, project, config, now=now) == first
        assert all('PRIVATE KEY' not in cert for cert in first.values())
        assert all(
            (state / f'proxy-identities/issuer-{purpose}/client.key').stat().st_mode & 0o777 == 0o600
            for purpose in first
        )
    assert ca_key.read_bytes() == before


@pytest.mark.parametrize('fault', [None, 'wrong-digest', 'scope-changed', 'expired', 'private-leaf'])
def test_upgrade_plan_signs_only_exact_approved_public_payload(monkeypatch, tmp_path, fault):
    from app.common.credential_version_proof import canonical_statement
    from app.secrets_pki.issuer_authority import inspect_signed_authority
    from scripts.devcontainer import managed_issuer_upgrade_plan as planner

    root = Ed25519PrivateKey.generate()
    now = datetime.now(UTC)
    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    source = 'a' * 40
    cluster = '12345678-1234-4234-9234-123456789abc'
    current = {
        'scope': {
            'instance_id': 1,
            'provider_key': 'openbao',
            'provider_namespace': '',
            'mount': 'kaori-automation',
            'deployment_ref': 'd' * 64,
        },
        'deployment_evidence_ref': 'e' * 64,
        'cluster_id': cluster,
        'key_sha256': 'f' * 64,
        'key_version': 1,
        'expires_at': (now + timedelta(hours=1)).isoformat(),
        'source_owner_id': 1,
        'checker_id': 2,
    }
    leaves = {p: leaf(p) for p in ('owner', 'checker', 'possession')}
    plan = planner.prepare_plan(
        project=project,
        source=source,
        installed_source='c' * 40,
        cluster=cluster,
        current=current,
        leaves=leaves,
        now=now,
    )
    digest = sha256(canonical_statement(plan)).hexdigest()
    calls = []
    monkeypatch.setattr(planner, 'read_existing_host_pin', lambda path: root.public_key().public_bytes_raw())

    def signer(directory, statement, pin):
        calls.append(statement)
        return root.sign(statement)

    monkeypatch.setattr(planner, 'sign_with_existing_host_key', signer)
    if fault == 'wrong-digest':
        digest = '0' * 64
    if fault == 'private-leaf':
        leaves['owner'] = '-----BEGIN PRIVATE KEY-----fixture'
    count = [0]

    def current_reader():
        count[0] += 1
        return {**current, 'key_sha256': '0' * 64} if fault == 'scope-changed' and count[0] > 1 else current

    args = dict(
        project=project,
        source=source,
        installed_source='c' * 40,
        cluster=cluster,
        read_current=current_reader,
        read_leaves=lambda: leaves,
        approved_sha256=digest,
        issued_at=now,
        now=now + timedelta(minutes=16) if fault == 'expired' else now,
    )
    if fault:
        with pytest.raises(ValueError):
            planner.sign_approved_plan(tmp_path, **args)
        assert len(calls) == (1 if fault == 'scope-changed' else 0)
    else:
        signed = planner.sign_approved_plan(tmp_path, **args)
        verified = inspect_signed_authority(
            signed,
            root.public_key().public_bytes_raw().hex().encode(),
            schema='kaori.secrets.managed_issuer_upgrade.v1',
            now=now,
        )
        assert verified[0] == plan and len(calls) == 1


def test_deployment_orchestration_leaf_job_binds_only_existing_ca_and_role_directory():
    from scripts.devcontainer import managed_issuer_deployment as deploy

    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    image = 'sha256:' + 'a' * 64
    args = deploy.leaf_job(project, image)
    mounts = [args[i + 1] for i, value in enumerate(args[:-1]) if value == '--mount']
    assert len(mounts) == 3 and all('volume-subpath=' + project + '/' in item for item in mounts)
    assert mounts[0].endswith(',readonly') and mounts[1].endswith(',readonly')
    assert 'proxy-identities' in mounts[2] and not mounts[2].endswith(',readonly')
    assert all('docker.sock' not in item and 'root.key' not in item for item in args)
    assert args[args.index('--network') + 1] == 'none' and args[args.index('--user') + 1] == '1000:1000'


def test_deployment_controller_permit_contains_only_existing_actor_binding():
    from scripts.devcontainer import managed_issuer_deployment as deploy

    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    source = 'a' * 40
    cluster = '12345678-1234-4234-9234-123456789abc'
    current = {
        'scope': {
            'instance_id': 1,
            'provider_key': 'openbao',
            'provider_namespace': '',
            'mount': 'kaori-automation',
            'deployment_ref': 'd' * 64,
        },
        'cluster_id': cluster,
        'key_version': 1,
        'source_owner_id': 1,
        'checker_id': 2,
        'key_sha256': 'e' * 64,
    }
    image = 'sha256:' + 'b' * 64
    permit = deploy.controller_payload(project, source, cluster, 2, current, image, image, image, datetime.now(UTC))
    assert (
        permit['source_owner_id'] == 1 and permit['checker_id'] == 2 and permit['key_sha256'] == current['key_sha256']
    )
    assert (
        permit['purpose'] == 'publish-issuer-evidence' and permit['authority_volume'] == project + '-issuer-authority'
    )
    with pytest.raises(ValueError):
        deploy.controller_payload(
            project, source, cluster, 2, {**current, 'checker_id': 1}, image, image, image, datetime.now(UTC)
        )


def test_recovery_completion_receipt_is_exact_and_write_once(tmp_path):
    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import managed_issuer_upgrade_receipt as receipt

    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    source = 'a' * 40
    cluster = '12345678-1234-4234-9234-123456789abc'
    (tmp_path / 'installed-source').write_text('c' * 40 + '\n')
    (tmp_path / 'native-local-recovery-verified').write_text('c' * 40 + ' ' + cluster + '\n')
    (tmp_path / 'native-local-recovery-verified').chmod(0o600)
    (tmp_path / 'cluster-id').write_text(cluster)
    for name in ('installed-source', 'cluster-id'):
        (tmp_path / name).chmod(0o600)
    key = Ed25519PrivateKey.generate()
    now = datetime.now(UTC)
    payload = {
        'schema': 'kaori.secrets.managed_issuer_upgrade.v1',
        'state': 'active',
        'project': project,
        'source_sha': source,
        'installed_source_sha': 'c' * 40,
        'cluster_id': cluster,
        'scope': {'deployment_ref': 'd' * 64},
        'key_sha256': 'e' * 64,
        'issued_at': (now - timedelta(seconds=1)).isoformat(),
        'expires_at': (now + timedelta(minutes=5)).isoformat(),
    }
    raw = canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})
    pin = key.public_key().public_bytes_raw().hex().encode()
    receipt.record(tmp_path, project, source, cluster, raw, pin, now)
    verified = receipt.verify(tmp_path, project, source, cluster)
    receipt.record(tmp_path, project, source, cluster, raw, pin, now)
    assert receipt.verify(tmp_path, project, source, cluster) == verified
    assert (tmp_path / 'installed-source').read_text().strip() == 'c' * 40
    assert (tmp_path / 'native-local-recovery-verified').read_text().strip() == 'c' * 40 + ' ' + cluster
    (tmp_path / 'native-local-recovery-verified').write_text('b' * 40 + ' ' + cluster + '\n')
    with pytest.raises(ValueError):
        receipt.verify(tmp_path, project, source, cluster)
    (tmp_path / 'native-local-recovery-verified').write_text('c' * 40 + ' ' + cluster + '\n')
    with pytest.raises(ValueError):
        receipt.verify(tmp_path, project, 'b' * 40, cluster)
    (tmp_path / 'installed-source').write_text('b' * 40 + '\n')
    (tmp_path / 'native-local-recovery-verified').write_text('b' * 40 + ' ' + cluster + '\n')
    with pytest.raises(ValueError):
        receipt.verify(tmp_path, project, source, cluster)
    with pytest.raises(ValueError):
        receipt.record(tmp_path, project, source, cluster, raw, pin, now)
    (tmp_path / 'installed-source').write_text('c' * 40 + '\n')
    (tmp_path / 'native-local-recovery-verified').write_text('c' * 40 + ' ' + cluster + '\n')
    next_payload = {**payload, 'key_sha256': 'f' * 64}
    other = canonical_statement(
        {'payload': next_payload, 'signature': key.sign(canonical_statement(next_payload)).hex()}
    )
    with pytest.raises(ValueError):
        receipt.record(tmp_path, project, source, cluster, other, pin, now)
    assert receipt.verify(tmp_path, project, source, cluster) == verified


def test_managed_recovery_mounts_only_exact_readonly_installation_proof(monkeypatch, tmp_path):
    from scripts.devcontainer import managed_issuer_deployment as deploy

    recovery = deploy.sys.modules['portable_issuer_recovery']
    job = deploy.job
    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    target = job.Target(project, 'sha256:' + 'a' * 64, 'c' * 40, '12345678-1234-4234-9234-123456789abc')
    monkeypatch.setattr(job, '_docker', lambda *args: 'local|' + project)
    args = recovery.recovery_args(target, tmp_path / 'intake', 'managed-install', tmp_path, source='b' * 40)
    mounts = [args[i + 1] for i, value in enumerate(args[:-1]) if value == '--mount']
    for name in ('installed-source', 'native-local-recovery-verified'):
        assert job._state_mount(project, name, '/run/kaori/managed-issuer-' + name) in mounts
    assert all('readonly' in mount for mount in mounts)
    assert 'KAORI_MANAGED_ISSUER_SOURCE_SHA=' + 'b' * 40 in args
