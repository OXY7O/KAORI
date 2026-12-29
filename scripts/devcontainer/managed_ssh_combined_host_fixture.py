"""Disposable host integration: metadata + proof roles in one native ceremony.

Actual networkless custody jobs, private child exchange and PostgreSQL
workspace collection; synthetic native root is used only in the fixture.
No installed service or systemd, source checkout or real data mutation.
"""

import base64
import os
import re
import secrets
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from scripts.devcontainer import managed_ssh_evidence_deployment as deployment
from scripts.devcontainer import managed_ssh_metadata_host as metadata_module
from scripts.devcontainer.managed_issuer_host_controller import read_controller_permit, read_existing_host_pin
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_combined_transition import SCHEMA, coordinate_combined
from scripts.devcontainer.managed_ssh_evidence_host_installation import read_installation, verify_bound_receipt
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import read_receipt
from scripts.devcontainer.managed_ssh_metadata_host import MetadataHost, PreparedMetadata
from scripts.devcontainer.managed_ssh_metadata_plan import verify_metadata_permit
from scripts.devcontainer.managed_ssh_metadata_readback import read_bound

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16


def main():
    name, folder, image, host_folder = sys.argv[1:5]
    source = Path(folder)
    fixture = Path(host_folder)
    assert re.fullmatch(r'kaori-ssh-fixture-[a-f0-9]{10}', name)
    assert source.resolve() == source and source.name.startswith('managed-ssh-metadata.')
    assert (
        fixture.resolve() == fixture
        and fixture.parent == Path('/tmp')
        and fixture.name.startswith('kaori-ssh-host-fixture.')
    )
    assert re.fullmatch(r'sha256:[a-f0-9]{64}', image)
    root = os.environ.pop('FIXTURE_ROOT')
    assert root.startswith('fixture-')
    custody = fixture / 'host-signers'
    receipt = next((fixture / 'historical-receipts').glob('local-ssh-enrollment-*.verified'))
    ca = fixture / 'fixture-ca.pem'
    pin = read_existing_host_pin(custody)
    issuer = read_controller_permit(custody, project=PROJECT, source='a' * 40, now=datetime.now(UTC))
    assert issuer.job_image == image
    binding = SimpleNamespace(workspace='fixture-workspace')

    def mapped(args):
        result = [
            arg.replace('source=kaori-dev-native-portable-state-v1,', 'source=' + name + '-state,').replace(
                'source=' + PROJECT + '-issuer-authority,', 'source=' + name + '-authority,'
            )
            for arg in args
        ]
        position = result.index('--network') + 1
        if result[position] == PROJECT + '_default':
            result[position] = name
        assert result[position] in ('none', name)
        pos = result.index('--entrypoint')
        result[pos:pos] = ['--mount', f'type=bind,source={source},target=/workspace/kaori,readonly']
        return result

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
                    '-v',
                    f'{ca}:/fixture-ca.pem:ro',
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
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.pem',
                ]
                arguments = []
                if 'collect-enrolled-openbao-ssh' in args:
                    command += ['-e', 'KAORI_SYNTHETIC_MANAGED_SSH_METADATA_WORKSPACE=collect']
                    arguments = [
                        args[args.index(flag) + 1]
                        for flag in ('--instance-id', '--cluster-id', '--record-id', '--created-at')
                    ]
                elif 'scripts.devcontainer.managed_ssh_metadata_status' in args:
                    command += ['-e', 'KAORI_SYNTHETIC_MANAGED_SSH_METADATA_WORKSPACE=status']
                command += [
                    '--entrypoint',
                    'python',
                    image,
                    '-B',
                    '-m',
                    'scripts.devcontainer.managed_ssh_evidence_workspace_fixture',
                    *arguments,
                ]
            elif args[0] == 'run':
                command = ['docker', *mapped(args)]
            else:
                raise AssertionError('unexpected synthetic host operation')
            result = subprocess.run(command, input=data, capture_output=True, timeout=timeout, check=False)
            if result.returncode:
                for line in result.stderr.decode('utf-8', errors='replace').splitlines():
                    if re.fullmatch(r'MANAGED_[A-Z_]+=REFUSED; preserve target\.', line):
                        print(line, flush=True)
                raise ValueError('Synthetic combined job failed: ' + args[0])
            return result.stdout

    # All fixture-only mappings are scoped to the synthetic project, network,
    # signer, receipt and disposable state volume. No actual checkout or service.
    deployment._receipt_path = lambda _: receipt
    original_command = metadata_module.metadata_command
    metadata_module.metadata_command = lambda base, operation: (
        mapped(original_command(base, operation)) if operation == 'collect' else original_command(base, operation)
    )

    def fixture_current(self, prepared):
        try:
            return (
                self.installer.runtime() == binding
                and prepared.packet == self.packet()
                and read_receipt(receipt) == self.receipt
                and read_controller_permit(custody, project=PROJECT, source=issuer.source_sha, now=datetime.now(UTC))
                == issuer
                and verify_metadata_permit(
                    prepared.permit.raw, pin, issuer, self.receipt, prepared.permit.identity_pin, now=datetime.now(UTC)
                )
                == prepared.permit
            )
        except Exception:
            return False

    metadata_module.MetadataHost.current = fixture_current

    class Units:
        active_unit = None

        def prepare(self):
            return 'fixture.service'

        def start(self, unit):
            assert read_installation(custody, pin, issuer, now=datetime.now(UTC)) is None
            assert (custody / f'managed-ssh-metadata-readback-{issuer.source_sha}.json').is_file()
            self.active_unit = unit

        def active(self, unit):
            return self.active_unit == unit

    def combined(installer, metadata, prepared):
        session = secrets.token_hex(32)
        exchange = fixture / 'exchange'
        exchange.mkdir(mode=0o700)
        requests = exchange / 'requests'
        results = exchange / 'results'
        requests.mkdir(mode=0o700)
        results.mkdir(mode=0o700)
        intake = exchange / 'intake.json'
        intake.write_bytes(
            canonical_statement(
                dict(
                    schema=SCHEMA,
                    session_ref=session,
                    metadata_packet=prepared.packet,
                    metadata_public=prepared.public,
                    metadata_permit=base64.b64encode(prepared.permit.raw).decode('ascii'),
                )
            )
        )
        intake.chmod(0o400)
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
            f'{ca}:/fixture-ca.pem:ro',
            '-v',
            f'{receipt}:/run/kaori/ssh-evidence/{receipt.name}:ro',
            '-v',
            f'{intake}:/run/kaori/managed-ssh-installer/intake.json:ro',
            '-v',
            f'{requests}:/run/kaori/managed-ssh-installer-requests:ro',
            '-v',
            f'{results}:/run/kaori/managed-ssh-installer-result',
            '-w',
            '/candidate',
            '-e',
            'PYTHONPATH=/candidate',
            '-e',
            'PYTHONDONTWRITEBYTECODE=1',
            '-e',
            'APP_ENV=production',
            '-e',
            'KAORI_SYNTHETIC_MANAGED_SSH_COMBINED_FIXTURE=1',
            '-e',
            'KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY=1',
            '-e',
            'KAORI_LOCAL_MANAGED_SSH_COMBINED_INSTALL=1',
            '-e',
            'KAORI_MANAGED_SSH_INSTALL_READBACK=1',
            '-e',
            'FIXTURE_ROOT=' + root,
            '-e',
            'FIXTURE_PROJECT=' + PROJECT,
            '-e',
            'FIXTURE_SOURCE=' + issuer.source_sha,
            '-e',
            'FIXTURE_JOB_IMAGE=' + image,
            '-e',
            'FIXTURE_CLUSTER=' + issuer.cluster_id,
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.pem',
            '--entrypoint',
            'python',
            image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_combined_native_fixture',
        ]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                outcome = coordinate_combined(
                    installer, metadata, prepared, process, requests, results, session, timeout=280
                )
                return outcome
            finally:
                if process.poll() is None:
                    from scripts.devcontainer.managed_ssh_metadata_rendezvous import publish_frame

                    publish_frame(
                        requests,
                        'abort.json',
                        {'schema': 'kaori.local.managed_ssh_metadata.abort.v1', 'session_ref': session},
                    )
                    process.wait(timeout=250)
                out, err = process.communicate()
                for line in out.decode('utf-8', 'replace').splitlines():
                    if re.fullmatch(r'(?:MANAGED_|NATIVE_MANAGED_)[A-Z_]+=PASS; [a-zA-Z0-9; =_-]+', line):
                        print(line, flush=True)
                if process.returncode:
                    print('SYNTHETIC_COMBINED_NATIVE_REFUSED', flush=True)

    host = Host()
    proof = deployment.install_after_enrollment(host, authorized_native_installer=combined, units=Units())
    assert proof == read_installation(custody, pin, issuer, now=datetime.now(UTC))
    installer = deployment.InstallerHost(host)
    assert verify_bound_receipt(custody, pin, issuer, proof, installer.receipt, now=datetime.now(UTC)) == read_receipt(
        receipt
    )
    permit = read_bound(custody, pin, issuer, installer.receipt, proof, now=datetime.now(UTC))
    assert permit is not None
    metadata = MetadataHost(installer)
    assert metadata.maybe_refresh(PreparedMetadata(metadata.packet(), {}, permit)) is None
    print(
        'MANAGED_COMBINED_HOST_INSTALL=PASS; stale-to-fresh, one native ceremony, exact metadata and proof activation, no repeat collection',
        flush=True,
    )


if __name__ == '__main__':
    main()
