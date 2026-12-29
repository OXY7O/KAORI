"""Signed installation binding and durable no-retry controller tests."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer.managed_issuer_protocol import canonical_statement

NOW = datetime(2026, 12, 29, 6, tzinfo=UTC)
PROJECT = 'kaori-dev-fresh-vscode-0123456789abcdef'
SOURCE = 'a' * 40


def payload():
    return {
        'schema': 'kaori.issuer.managed_controller.v1',
        'purpose': 'publish-issuer-evidence',
        'project': PROJECT,
        'source_sha': SOURCE,
        'workspace_image': 'sha256:' + 'a' * 64,
        'job_image': 'sha256:' + 'b' * 64,
        'provider_image': 'sha256:' + 'c' * 64,
        'cluster_id': '12345678-1234-4234-9234-123456789abc',
        'connection_id': 2,
        'issuer_instance_id': 2,
        'key_version': 1,
        'deployment_ref': 'd' * 64,
        'key_sha256': 'e' * 64,
        'source_owner_id': 1,
        'checker_id': 2,
        'authority_volume': PROJECT + '-issuer-authority',
        'issued_at': (NOW - timedelta(minutes=1)).isoformat(),
        'expires_at': (NOW + timedelta(days=1)).isoformat(),
    }


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'wrong-project',
        'wrong-source',
        'unknown-field',
        'wrong-purpose',
        'wrong-volume',
        'same-actor',
        'expired',
        'wrong-key',
        'too-long',
        'noncanonical',
    ],
)
def test_signed_install_permit_cannot_expand_scope(fault):
    from scripts.devcontainer import managed_issuer_host_controller as host

    key = Ed25519PrivateKey.generate()
    value = payload()
    if fault == 'wrong-project':
        value['project'] = 'kaori-dev-fresh-vscode-fedcba9876543210'
    if fault == 'wrong-source':
        value['source_sha'] = 'b' * 40
    if fault == 'unknown-field':
        value['execute'] = True
    if fault == 'wrong-purpose':
        value['purpose'] = 'apply'
    if fault == 'wrong-volume':
        value['authority_volume'] = 'foreign-authority'
    if fault == 'same-actor':
        value['checker_id'] = 1
    if fault == 'expired':
        value['expires_at'] = NOW.isoformat()
    if fault == 'too-long':
        value['expires_at'] = (NOW + timedelta(days=31)).isoformat()
    signing = Ed25519PrivateKey.generate() if fault == 'wrong-key' else key
    raw = canonical_statement({'payload': value, 'signature': signing.sign(canonical_statement(value)).hex()})
    if fault == 'noncanonical':
        raw = b' ' + raw
    if fault is None:
        permit = host.verify_install_permit(
            raw, key.public_key().public_bytes_raw(), project=PROJECT, source=SOURCE, now=NOW
        )
        assert permit.connection_id == 2 and permit.deployment_ref == 'd' * 64
    else:
        with pytest.raises(ValueError):
            host.verify_install_permit(
                raw, key.public_key().public_bytes_raw(), project=PROJECT, source=SOURCE, now=NOW
            )


@pytest.mark.parametrize(
    'fault',
    [None, 'no-pending', 'changed', 'publish-failure', 'uncertain-existing', 'complete-existing', 'wrong-binding'],
)
def test_one_cycle_is_bound_and_never_retries_uncertain_signing(tmp_path, fault):
    from scripts.devcontainer import managed_issuer_host_controller as host

    key = Ed25519PrivateKey.generate()
    value = payload()
    raw = canonical_statement({'payload': value, 'signature': key.sign(canonical_statement(value)).hex()})
    permit = host.verify_install_permit(
        raw, key.public_key().public_bytes_raw(), project=PROJECT, source=SOURCE, now=NOW
    )
    bundle = {
        'possession': {
            'schema': 'kaori.secrets.issuer_possession.v1',
            'target': {
                'integration_instance_id': 2,
                'provider_key': 'openbao',
                'provider_namespace': '',
                'mount': 'kaori-automation',
                'deployment_ref': 'd' * 64,
                'revision_number': 3,
            },
            'challenge_sha256': 'f' * 64,
            'key_sha256': 'e' * 64,
            'source_owner_id': 1,
            'issued_at': (NOW - timedelta(minutes=1)).isoformat(),
            'expires_at': (NOW + timedelta(minutes=3)).isoformat(),
        },
        'public_key_hex': '1' * 64,
        'key_version': 1,
        'deployment_evidence_ref': '2' * 64,
        'checker_id': 2,
    }
    # Exact public key digest pinned by installation permit and request.
    value['key_sha256'] = sha256(bytes.fromhex(bundle['public_key_hex'])).hexdigest()
    bundle['possession']['key_sha256'] = value['key_sha256']
    raw = canonical_statement({'payload': value, 'signature': key.sign(canonical_statement(value)).hex()})
    permit = host.verify_install_permit(
        raw, key.public_key().public_bytes_raw(), project=PROJECT, source=SOURCE, now=NOW
    )
    if fault == 'wrong-binding':
        bundle['checker_id'] = 9
    calls = []
    reads = []
    published = []

    def read_pending():
        reads.append(1)
        if fault == 'no-pending':
            return None
        return bundle | ({'checker_id': 9} if fault == 'changed' and len(reads) > 1 else {})

    def native_sign(exact):
        calls.append('sign')
        assert exact == bundle
        return 'vault:v1:' + 'A' * 86 + '=='

    def publish(exact, signature):
        calls.append('publish')
        assert exact == bundle
        if fault == 'publish-failure':
            raise ValueError('fixture refusal')
        published.append('3' * 64)
        return '3' * 64

    def current_evidence(exact):
        return published[0] if published else None

    directory = tmp_path / 'attempts'
    directory.mkdir(mode=0o700)
    if fault == 'uncertain-existing':
        host.claim_attempt(directory, permit, bundle, now=NOW)
    if fault == 'complete-existing':
        published.append('3' * 64)
    args = dict(
        permit=permit,
        attempt_directory=directory,
        read_pending=read_pending,
        read_published=current_evidence,
        native_sign=native_sign,
        publish=publish,
        now=lambda: NOW,
    )
    if fault in (None, 'complete-existing'):
        assert host.run_controller_cycle(**args) == 'ready'
        assert host.run_controller_cycle(**args) == 'ready'
        assert calls == (['sign', 'publish'] if fault is None else [])
    elif fault == 'no-pending':
        assert host.run_controller_cycle(**args) == 'idle' and calls == []
    else:
        with pytest.raises(ValueError):
            host.run_controller_cycle(**args)
        if fault == 'publish-failure':
            with pytest.raises(ValueError):
                host.run_controller_cycle(**args)
            assert calls == ['sign', 'publish']
        else:
            assert calls == []


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'foreign-project',
        'wrong-image',
        'exposed-port',
        'wrong-namespace',
        'wrong-config',
        'mount-rw',
        'extra-mount',
        'job-image-drift',
    ],
)
def test_runtime_binding_refuses_drift_before_possession_launch(fault):
    from scripts.devcontainer import managed_issuer_host_controller as host

    key = Ed25519PrivateKey.generate()
    value = payload()
    raw = canonical_statement({'payload': value, 'signature': key.sign(canonical_statement(value)).hex()})
    permit = host.verify_install_permit(
        raw, key.public_key().public_bytes_raw(), project=PROJECT, source=SOURCE, now=NOW
    )
    workspace_id = 'a' * 64
    workspace = {
        'Id': workspace_id,
        'Image': permit.workspace_image,
        'State': {'Running': True},
        'Config': {'Labels': {'com.docker.compose.project': PROJECT, 'com.docker.compose.service': 'workspace'}},
        'HostConfig': {},
        'Mounts': [
            {
                'Type': 'volume',
                'Name': permit.authority_volume,
                'Destination': '/run/kaori/issuer-authority',
                'RW': False,
            }
        ],
    }
    proxies = {}
    for purpose, index in [('owner', 'b'), ('checker', 'c'), ('possession', 'd')]:
        service = f'native-issuer-{purpose}-proxy'
        target = f'/run/kaori/issuer-{purpose}-proxy'
        proxies[purpose] = {
            'Id': index * 64,
            'Image': permit.provider_image,
            'State': {'Running': True},
            'Config': {
                'Labels': {'com.docker.compose.project': PROJECT, 'com.docker.compose.service': service},
                'User': 'openbao',
                'Entrypoint': ['bao', 'proxy', f'-config={target}/proxy.hcl'],
            },
            'HostConfig': {
                'ReadonlyRootfs': True,
                'Privileged': False,
                'CapDrop': ['ALL'],
                'PortBindings': {},
                'NetworkMode': f'container:{workspace_id}' if purpose != 'possession' else PROJECT + '_default',
            },
            'Mounts': [
                {
                    'Type': 'bind',
                    'Source': '/fixture/proxy-identities/issuer-' + purpose,
                    'Destination': target,
                    'RW': False,
                }
            ],
        }
    job = {'Id': permit.job_image, 'Config': {'Labels': {'org.opencontainers.image.revision': SOURCE}}}
    volume = {
        'Name': permit.authority_volume,
        'Driver': 'local',
        'Options': None,
        'Labels': {'org.kaori.issuer-authority.project': PROJECT},
    }
    if fault == 'foreign-project':
        proxies['possession']['Config']['Labels']['com.docker.compose.project'] = 'foreign'
    if fault == 'wrong-image':
        proxies['possession']['Image'] = 'sha256:' + 'f' * 64
    if fault == 'exposed-port':
        proxies['possession']['HostConfig']['PortBindings'] = {'8104/tcp': [{'HostPort': '8104'}]}
    if fault == 'wrong-namespace':
        proxies['possession']['HostConfig']['NetworkMode'] = 'container:' + workspace_id
    if fault == 'wrong-config':
        proxies['possession']['Config']['Entrypoint'] = ['bao', 'server']
    if fault == 'mount-rw':
        proxies['checker']['Mounts'][0]['RW'] = True
    if fault == 'extra-mount':
        proxies['owner']['Mounts'].append(
            {'Type': 'bind', 'Source': '/var/run/docker.sock', 'Destination': '/var/run/docker.sock', 'RW': True}
        )
    if fault == 'job-image-drift':
        job['Config']['Labels']['org.opencontainers.image.revision'] = 'f' * 40
    if fault is None:
        binding = host.verify_runtime_binding(permit, workspace, proxies, job, volume)
        assert binding.workspace == workspace_id and binding.possession_proxy == 'd' * 64
    else:
        with pytest.raises(ValueError):
            host.verify_runtime_binding(permit, workspace, proxies, job, volume)


def test_host_adapters_use_bound_docker_jobs_and_public_packets_only():
    import json

    from scripts.devcontainer import managed_issuer_host_controller as host

    key = Ed25519PrivateKey.generate()
    value = payload()
    raw = canonical_statement({'payload': value, 'signature': key.sign(canonical_statement(value)).hex()})
    permit = host.verify_install_permit(
        raw, key.public_key().public_bytes_raw(), project=PROJECT, source=SOURCE, now=NOW
    )
    pin = sha256(key.public_key().public_bytes_raw()).hexdigest()
    binding = host.RuntimeBinding('a' * 64, 'b' * 64, 'c' * 64, 'd' * 64)
    bundle = {
        'possession': {'challenge_sha256': 'f' * 64},
        'public_key_hex': '1' * 64,
        'key_version': 1,
        'deployment_evidence_ref': '2' * 64,
        'checker_id': 2,
    }
    signature = 'vault:v1:' + 'A' * 86 + '=='
    calls = []

    def invoke(args, data, timeout):
        calls.append((args, data))
        if args[0] == 'exec':
            assert args[-4:] == ['scripts.devcontainer.issuer_custody', 'observe', '--connection', '2']
            assert binding.workspace in args and data == b''
            return canonical_statement({'schema': 'kaori.issuer.controller_pending.v1', 'bundle': bundle})
        assert isinstance(json.loads(data), dict)
        assert '--network' in args and args[args.index('--network') + 1] == 'none'
        assert permit.job_image in args and 'scripts.devcontainer.managed_issuer_publisher' in args
        mount = args[args.index('--mount') + 1]
        assert permit.authority_volume in mount and mount.endswith(',readonly')
        return canonical_statement(
            {'schema': 'kaori.issuer.publisher_result.v1', 'root_pin_sha256': pin, 'digest': None}
        )

    def runner(command, *, expected, read_pending, timeout):
        assert command[:3] == ['docker', '--context', 'fixture']
        assert command[command.index('--network') + 1] == 'container:' + binding.possession_proxy
        assert command[command.index('--mount') + 1].endswith(',readonly')
        assert command[-3:] == ['-m', 'scripts.devcontainer.managed_issuer_job', 'f' * 64]
        assert expected == bundle and read_pending() == bundle
        return signature

    adapters = host.ManagedHostAdapters(
        permit=permit,
        root_pin_sha256=pin,
        docker_context='fixture',
        runtime=lambda: binding,
        invoke=invoke,
        process_runner=runner,
        independent_sign=lambda content: pytest.fail('No deployment signing for readback'),
    )
    assert adapters.read_pending() == bundle
    assert adapters.read_published(bundle) is None
    assert adapters.native_sign(bundle) == signature
    assert all('root.key' not in ' '.join(command) for command, _ in calls)


def test_protected_host_permit_is_write_once_and_does_not_create_signing_key(tmp_path):
    from cryptography.hazmat.primitives import serialization

    from scripts.devcontainer import managed_issuer_host_controller as host

    key = Ed25519PrivateKey.generate()
    value = payload()
    directory = tmp_path / 'host'
    directory.mkdir(mode=0o700)
    pin = key.public_key().public_bytes_raw()
    (directory / 'root.pub').write_bytes(pin.hex().encode() + b'\n')
    (directory / 'root.pub').chmod(0o600)
    raw = canonical_statement({'payload': value, 'signature': key.sign(canonical_statement(value)).hex()})
    host.install_controller_permit(directory, raw, project=PROJECT, source=SOURCE, now=NOW)
    host.install_controller_permit(directory, raw, project=PROJECT, source=SOURCE, now=NOW)
    assert host.read_controller_permit(directory, project=PROJECT, source=SOURCE, now=NOW).connection_id == 2
    with pytest.raises(ValueError):
        host.sign_with_existing_host_key(directory, b'fixture', pin)
    assert not (directory / 'root.key').exists()
    (directory / 'root.key').write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    (directory / 'root.key').chmod(0o600)
    assert len(host.sign_with_existing_host_key(directory, b'fixture', pin)) == 64
    value['expires_at'] = (NOW + timedelta(days=2)).isoformat()
    changed = canonical_statement({'payload': value, 'signature': key.sign(canonical_statement(value)).hex()})
    with pytest.raises(ValueError):
        host.install_controller_permit(directory, changed, project=PROJECT, source=SOURCE, now=NOW)
    assert (directory / f'managed-issuer-{SOURCE}.json').read_bytes() == raw


@pytest.mark.parametrize('bad', ['/tmp/evil\nExecStart=/bin/sh', '/tmp/evil%user', 'relative/path', '/tmp/evil"quoted'])
def test_controller_service_unit_rejects_unsafe_checkout_path(bad):
    from scripts.devcontainer.managed_issuer_host_service import service_unit

    with pytest.raises(ValueError):
        service_unit(bad, '/usr/bin/python3')


def test_controller_service_unit_is_fixed_no_shell_no_credential():
    from scripts.devcontainer.managed_issuer_host_service import service_unit

    text = service_unit('/home/fixture/KAORI/Application', '/usr/bin/python3')
    assert 'WorkingDirectory=/home/fixture/KAORI/Application' in text
    assert (
        'ExecStart=/usr/bin/python3 -I -B /home/fixture/KAORI/Application/scripts/devcontainer/managed_issuer_host_service.py --loop'
        in text
    )
    assert '/bin/sh' not in text and 'TOKEN' not in text and 'root.key' not in text
    assert 'Restart=on-failure' in text and 'NoNewPrivileges=true' in text
