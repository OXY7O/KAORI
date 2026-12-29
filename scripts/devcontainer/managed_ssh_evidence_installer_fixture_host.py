"""Run actual protected installer orchestration against disposable services.

Only synthetic fixture volumes, network and keys. Unit files are created in
the fixture directory; no installed service, systemd or real provider action.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from scripts.devcontainer import managed_ssh_evidence_deployment as deployment
from scripts.devcontainer.managed_issuer_host_controller import (
    activation_bytes,
    read_controller_permit,
    read_existing_host_pin,
    sign_with_existing_host_key,
    verify_install_permit,
)
from scripts.devcontainer.managed_issuer_installer import install_unit_definition, install_wsl_identity
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_host_installation import read_installation, verify_bound_receipt
from scripts.devcontainer.managed_ssh_evidence_host_service import service_unit
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import read_receipt

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16


def main():
    name, folder, image = sys.argv[1:4]
    targeted = os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_REBIND_SEED') == '1'
    source = Path(folder)
    assert (
        re.fullmatch(r'kaori-ssh-fixture-[a-f0-9]{10}', name)
        and (
            (source.parent == Path('/tmp') and source.name.startswith('kaori-ssh-native.'))
            or (
                targeted
                and source.parent.name == 'kaori-review-candidates'
                and source.name.startswith('managed-ssh-metadata.')
            )
        )
        and source.resolve() == source
    )
    assert re.fullmatch(r'sha256:[a-f0-9]{64}', image)
    if targeted:
        host_folder = Path(sys.argv[4])
        assert (
            host_folder.parent == Path('/tmp')
            and host_folder.name.startswith('kaori-ssh-host-fixture.')
            and host_folder.resolve() == host_folder
        )
        assert 'FIXTURE_ROOT' not in os.environ
        root = None
    else:
        host_folder = source
        root = os.environ.pop('FIXTURE_ROOT')
        assert root.startswith('fixture-')
    custody = host_folder / 'host-signers'
    receipt = next((host_folder / 'historical-receipts').glob('local-ssh-enrollment-*.verified'))
    pin = read_existing_host_pin(custody)
    issuer = read_controller_permit(
        custody, project=PROJECT, source=('b' if targeted else 'a') * 40, now=datetime.now(UTC)
    )
    assert issuer.job_image == image
    binding = SimpleNamespace(workspace='fixture-workspace')

    class Host:
        directory = custody
        permit = issuer
        context = 'default'

        def __init__(self):
            self.pin = pin

        def runtime(self):
            return binding

        def invoke(self, args, data=b'', timeout=30):
            if args[0] == 'exec':
                assert 'fixture-workspace' in args
                metadata_status = 'scripts.devcontainer.managed_ssh_metadata_status' in args
                assert metadata_status or 'KAORI_MANAGED_SSH_INSTALLER_JOB=1' in args
                assert 'collect-enrolled-openbao-ssh' not in args
                command = [
                    'docker',
                    'run',
                    '--rm',
                    '-i',
                    '--pull',
                    'never',
                    '--log-driver',
                    'none',
                    '--read-only',
                    '--cap-drop',
                    'ALL',
                    '--security-opt',
                    'no-new-privileges:true',
                    '--user',
                    '1000:1000',
                    '--network',
                    name,
                    '--tmpfs',
                    '/tmp:rw,noexec,nosuid,nodev,size=32m',
                    '-v',
                    f'{source}:/candidate:ro',
                    '-v',
                    f'{name}-authority:/run/kaori/issuer-authority:ro',
                    '-w',
                    '/candidate',
                    '-e',
                    'PYTHONPATH=/candidate',
                    '-e',
                    'PYTHONDONTWRITEBYTECODE=1',
                    '-e',
                    'APP_ENV=development',
                    '-e',
                    'KAORI_SYNTHETIC_MANAGED_SSH_SEPARATE_FIXTURE=1',
                    '-e',
                    'KAORI_MANAGED_SSH_INSTALLER_JOB=1',
                    *(['-e', 'KAORI_SYNTHETIC_MANAGED_SSH_METADATA_WORKSPACE=status'] if metadata_status else []),
                    '--entrypoint',
                    'python',
                    image,
                    '-B',
                    '-m',
                    'scripts.devcontainer.managed_ssh_evidence_workspace_fixture',
                ]
            else:
                assert args[0] == 'run' and args[args.index('--network') + 1] == 'none'
                mapped = [
                    arg.replace('source=kaori-dev-native-portable-state-v1,', 'source=' + name + '-state,').replace(
                        'source=' + PROJECT + '-issuer-authority,', 'source=' + name + '-authority,'
                    )
                    for arg in args
                ]
                pos = mapped.index('--entrypoint')
                mapped[pos:pos] = ['--mount', f'type=bind,source={source},target=/workspace/kaori,readonly']
                command = ['docker', *mapped]
            result = subprocess.run(command, input=data, capture_output=True, timeout=timeout, check=False)
            if result.returncode:
                for line in result.stderr.decode('utf-8', errors='replace').splitlines():
                    if re.fullmatch(r'MANAGED_[A-Z_]+=REFUSED; preserve target\.', line):
                        print(line, flush=True)
                raise ValueError('Synthetic installer job failed')
            return result.stdout

    # The synthetic host points exclusively at the temporary historical receipt.
    deployment._receipt_path = lambda _: receipt
    installer = deployment.InstallerHost(Host())

    def native(message, installation):
        command = [
            'docker',
            'run',
            '--rm',
            '-i',
            '--pull',
            'never',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--log-driver',
            'none',
            '--security-opt',
            'no-new-privileges:true',
            '--user',
            '1000:1000',
            '--network',
            name,
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
            '-v',
            f'{source}:/candidate:ro',
            '-v',
            f'{name}-authority:/run/kaori/issuer-authority:ro',
            '-v',
            f'{receipt}:/run/kaori/ssh-evidence/{receipt.name}:ro',
            '-w',
            '/candidate',
            '-e',
            'PYTHONPATH=/candidate',
            '-e',
            'PYTHONDONTWRITEBYTECODE=1',
            '-e',
            'APP_ENV=production',
            '-e',
            'KAORI_SYNTHETIC_MANAGED_SSH_INSTALLER_FIXTURE=1',
            '-e',
            'KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY=1',
            '-e',
            'FIXTURE_ROOT=' + root,
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/candidate/fixture-ca.pem',
            '--entrypoint',
            'python',
            image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_evidence_installer_fixture_native',
        ]
        result = subprocess.run(
            command,
            input=canonical_statement(message),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=90,
            check=False,
        )
        if result.returncode:
            raise ValueError('Synthetic native installer refused')
        lines = result.stdout.decode('ascii').splitlines()
        assert any('temporary_authority=retired' in line for line in lines)
        return json.loads(lines[-1])

    class Units:
        active_unit = None

        def prepare(self):
            directory = (host_folder if targeted else source) / 'units'
            directory.mkdir(mode=0o700, exist_ok=True)
            name = install_unit_definition(
                directory, PROJECT, service_unit('/synthetic/Application', '/usr/bin/python3'), kind='ssh-evidence'
            )
            install_wsl_identity(directory, name, 'Fixture')
            print('MANAGED_INSTALLER_UNIT_DEFINITION=PASS; fixture only', flush=True)
            return name

        def start(self, unit):
            assert read_installation(custody, pin, issuer, now=datetime.now(UTC)) is None
            if targeted:
                assert (custody / f'managed-ssh-metadata-readback-{issuer.source_sha}.json').is_file()
            self.active_unit = unit

        def active(self, unit):
            return self.active_unit == unit

    if targeted:
        original = read_receipt(receipt)
        old = read_controller_permit(custody, project=PROJECT, source='a' * 40, now=datetime.now(UTC))
        previous = read_installation(custody, pin, old, now=datetime.now(UTC))
        from scripts.devcontainer import managed_ssh_metadata_host as metadata_module
        from scripts.devcontainer import managed_ssh_metadata_readback as metadata_record_module
        from scripts.devcontainer.managed_ssh_metadata_host import MetadataHost
        from scripts.devcontainer.managed_ssh_metadata_plan import verify_metadata_permit
        from scripts.devcontainer.managed_ssh_metadata_readback import read_bound

        previous_metadata = read_bound(custody, pin, old, original, previous, now=datetime.now(UTC))
        assert previous_metadata is not None

        def fixture_current(self, prepared):
            now = datetime.now(UTC)
            return (
                self.installer.runtime() == binding
                and prepared.packet == self.packet()
                and read_receipt(receipt) == self.receipt
                and read_controller_permit(custody, project=PROJECT, source=issuer.source_sha, now=now) == issuer
                and verify_metadata_permit(
                    prepared.permit.raw, pin, issuer, self.receipt, prepared.permit.identity_pin, now=now
                )
                == prepared.permit
            )

        metadata_module.MetadataHost.current = fixture_current

        # Fixture diagnostics are stage names only, never keys or envelope data.
        def trace(label, operation):
            def invoke(*args, **kwargs):
                try:
                    result = operation(*args, **kwargs)
                except Exception:
                    print('SYNTHETIC_REBIND_STAGE=' + label + '; status=refused', flush=True)
                    raise
                print('SYNTHETIC_REBIND_STAGE=' + label + '; status=ok', flush=True)
                return result

            return invoke

        for label in ('find_native_origin', 'rebound_payload', 'persist'):
            setattr(metadata_record_module, label, trace(label, getattr(metadata_record_module, label)))
        metadata_module.MetadataHost.health = trace('metadata-health', metadata_module.MetadataHost.health)
        metadata_module.MetadataHost.current = trace('metadata-current', metadata_module.MetadataHost.current)
        renewed = deployment.rebind_existing_after_issuer_upgrade(installer.host, units=Units())
        current_metadata = read_bound(custody, pin, issuer, original, renewed, now=datetime.now(UTC))
        assert current_metadata is not None
        assert (
            current_metadata.plan == previous_metadata.plan
            and current_metadata.identity_pin == previous_metadata.identity_pin
        )
        metadata_record = json.loads(
            (custody / f'managed-ssh-metadata-readback-{issuer.source_sha}.json').read_bytes()
        )['payload']
        assert metadata_record['kind'] == 'rebind' and metadata_record['native_source'] == old.source_sha
        assert MetadataHost(installer).health(current_metadata.identity_pin)
        assert renewed.plan_ref == previous.plan_ref and renewed.identity_pins == previous.identity_pins
        assert renewed.install_ref != previous.install_ref and read_receipt(receipt) == original
        record = json.loads((custody / f'managed-ssh-evidence-readback-{issuer.source_sha}.json').read_bytes())[
            'payload'
        ]
        assert record['kind'] == 'rebind' and record['native_source'] == old.source_sha
        print(
            'MANAGED_INSTALLER_SOURCE_UPGRADE=PASS; three exact identities reused, historical receipt unchanged, no root/native recovery or collection; synthetic origin fixture',
            flush=True,
        )
        return
    installed = installer.install(native_installer=native, units=Units())
    assert installed == read_installation(custody, pin, issuer, now=datetime.now(UTC))
    original = read_receipt(receipt)
    assert (
        original.source == 'f' * 40
        and verify_bound_receipt(custody, pin, issuer, installed, original, now=datetime.now(UTC)) == original
    )
    print(
        'MANAGED_INSTALLER_END_TO_END=PASS; zero drafts; exact role custody; historical receipt preserved; native authority retired; simulated unit activation',
        flush=True,
    )
    # Source upgrade reuses exact role plan and local key pair under the
    # current independently signed issuer permit. No provider callback.
    old = issuer
    old_payload = json.loads((custody / f'managed-issuer-{old.source_sha}.json').read_bytes())['payload']
    now = datetime.now(UTC)
    new_source = 'b' * 40
    payload = {
        **old_payload,
        'source_sha': new_source,
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=30)).isoformat(),
    }
    raw = canonical_statement(
        {'payload': payload, 'signature': sign_with_existing_host_key(custody, canonical_statement(payload), pin).hex()}
    )
    issuer = verify_install_permit(raw, pin, project=PROJECT, source=new_source, now=now)
    for name, data in (
        (f'managed-issuer-{new_source}.json', raw),
        (f'managed-issuer-active-{new_source}.json', activation_bytes(issuer)),
    ):
        path = custody / name
        with path.open('xb') as stream:
            stream.write(data)
        path.chmod(0o600)
    Host.permit = issuer
    rebind = deployment.InstallerHost(Host())
    renewed = rebind.install(units=Units())
    assert (
        renewed.identity_pins == installed.identity_pins
        and renewed.plan_ref == installed.plan_ref
        and renewed.install_ref != installed.install_ref
    )
    assert read_receipt(receipt) == original
    record = json.loads((custody / f'managed-ssh-evidence-readback-{new_source}.json').read_bytes())['payload']
    assert record['kind'] == 'rebind' and record['native_source'] == old.source_sha
    print(
        'MANAGED_INSTALLER_SOURCE_UPGRADE=PASS; exact identities reused, historical receipt unchanged, no root/native recovery',
        flush=True,
    )


if __name__ == '__main__':
    main()
