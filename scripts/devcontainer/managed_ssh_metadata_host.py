"""Protected metadata controller; no root, material, signing or execution access."""

from __future__ import annotations

import base64
import re
import secrets
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer.managed_issuer_host_controller import (
    controller_activation_ready,
    read_controller_permit,
    read_existing_host_pin,
    sign_with_existing_host_key,
)
from scripts.devcontainer.managed_issuer_protocol import _DeadlineReader, _DeadlineWriter, canonical_statement
from scripts.devcontainer.managed_ssh_evidence_commands import ManagedSSHCommands
from scripts.devcontainer.managed_ssh_evidence_protocol import decode
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import read_receipt
from scripts.devcontainer.managed_ssh_metadata_commands import metadata_command
from scripts.devcontainer.managed_ssh_metadata_exchange import START, drive_collection
from scripts.devcontainer.managed_ssh_metadata_plan import (
    MetadataPermit,
    metadata_payload,
    metadata_plan,
    verify_metadata_permit,
)

ROOT = Path(__file__).resolve().parents[2]


def _deny():
    return ValueError('Managed SSH metadata host refused; preserve target.')


def _encode(raw):
    return base64.b64encode(raw).decode('ascii')


def validate_prepared(result, issuer, receipt, *, now):
    try:
        plan = metadata_plan(issuer, receipt, now=now)
        if (
            type(result) is not dict
            or set(result) != {'schema', 'plan_ref', 'public', 'payload'}
            or result['schema'] != 'kaori.local.managed_ssh_metadata.prepared.v1'
            or result['plan_ref'] != plan.fingerprint
            or type(result['public']) is not dict
            or set(result['public']) != {'public_der', 'public_sha256'}
        ):
            raise _deny()
        public = result['public']
        pin = sha256(decode(public['public_der'], 4096)).hexdigest()
        payload = result['payload']
        issued = datetime.fromisoformat(payload['issued_at'])
        if (
            pin != public['public_sha256']
            or not now - timedelta(minutes=2) <= issued <= now
            or payload != metadata_payload(issuer, receipt, pin, now=issued)
        ):
            raise _deny()
        return payload, pin
    except Exception:
        raise _deny() from None


def workspace_collect_args(workspace, issuer, receipt):
    if not isinstance(workspace, str) or not workspace or receipt.cluster != issuer.cluster_id:
        raise _deny()
    return [
        'exec',
        '-i',
        '--user',
        '1000:1000',
        '--workdir',
        '/workspace/kaori',
        '-e',
        'APP_ENV=development',
        '-e',
        'FLASK_SKIP_DOTENV=1',
        '-e',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID=' + str(issuer.issuer_instance_id),
        '-e',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT=kaori-automation',
        '-e',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT=development',
        '-e',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
        '-e',
        'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/openbao-ca.crt',
        workspace,
        'python',
        '-B',
        '-m',
        'flask',
        '--app',
        'run',
        'collect-enrolled-openbao-ssh',
        '--instance-id',
        str(issuer.issuer_instance_id),
        '--cluster-id',
        issuer.cluster_id,
        '--record-id',
        receipt.record,
        '--created-at',
        receipt.created_at,
    ]


def parse_collection(raw):
    try:
        lines = raw.decode('utf-8').splitlines()
        counts = [
            int(match.group(1))
            for line in lines
            if (
                match := re.fullmatch(
                    r'Committed metadata: ([0-9]+) records, including the verified enrolled version\.', line
                )
            )
        ]
        marker = 'Metadata only; access grants, trust, and execution unchanged.'
        if len(counts) != 1 or not 0 < counts[0] <= 200 or lines.count(marker) != 1:
            raise _deny()
        return counts[0]
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class PreparedMetadata:
    packet: dict
    public: dict
    permit: MetadataPermit


class MetadataHost:
    def __init__(self, installer):
        self.installer = installer
        self.host = installer.host
        self.issuer = installer.issuer
        self.receipt = installer.receipt
        self.plan = metadata_plan(self.issuer, self.receipt, now=datetime.now(UTC))
        self.commands = ManagedSSHCommands(
            self.issuer.project, self.issuer.job_image, self.plan.fingerprint, installer.receipt_path
        )

    def packet(self):
        return dict(
            schema='kaori.local.managed_ssh_metadata_packet.v1',
            project=self.issuer.project,
            source=self.issuer.source_sha,
            image=self.issuer.job_image,
            cluster=self.issuer.cluster_id,
            receipt_name=self.receipt.name,
            receipt_ref=self.receipt.ref,
            issuer_install=_encode(self.installer.issuer_raw),
            plan_ref=self.plan.fingerprint,
        )

    def prepare(self, *, allow_create=True):
        self.installer.runtime()
        if allow_create:
            result = self.installer.invoke_json(
                metadata_command(self.commands, 'root'), {'schema': 'kaori.local.managed_ssh_metadata.root.v1'}
            )
            if result != {'schema': 'kaori.local.managed_ssh_metadata.root_ready.v1'}:
                raise _deny()
        packet = self.packet()
        result = self.installer.invoke_json(
            metadata_command(self.commands, 'prepare' if allow_create else 'prepare-reuse'), packet, timeout=60
        )
        payload, pin = validate_prepared(result, self.issuer, self.receipt, now=datetime.now(UTC))
        if not self.health(pin):
            raise _deny()
        self.installer.runtime()
        raw = canonical_statement(
            {
                'payload': payload,
                'signature': sign_with_existing_host_key(
                    self.host.directory, canonical_statement(payload), self.host.pin
                ).hex(),
            }
        )
        permit = verify_metadata_permit(raw, self.host.pin, self.issuer, self.receipt, pin, now=datetime.now(UTC))
        return PreparedMetadata(packet, result['public'], permit)

    def health(self, pin):
        result = self.installer.invoke_json(
            metadata_command(self.commands, 'health'),
            {'schema': 'kaori.local.managed_ssh_metadata.health.v1', 'public_sha256': pin},
        )
        return result == {'schema': 'kaori.local.managed_ssh_metadata.healthy.v1', 'public_sha256': pin}

    def current(self, prepared):
        """Fast host-only check; full Docker binding is required at phase boundaries."""
        try:
            now = datetime.now(UTC)
            head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, check=False, timeout=5)
            clean = subprocess.run(
                ['git', 'status', '--porcelain', '--untracked-files=no'],
                cwd=ROOT,
                capture_output=True,
                check=False,
                timeout=5,
            )
            return (
                head.returncode == 0
                and head.stdout.decode('ascii').strip() == self.issuer.source_sha
                and clean.returncode == 0
                and not clean.stdout
                and read_controller_permit(
                    self.host.directory, project=self.issuer.project, source=self.issuer.source_sha, now=now
                )
                == self.issuer
                and controller_activation_ready(self.host.directory, self.issuer)
                and read_existing_host_pin(self.host.directory) == self.host.pin
                and read_receipt(self.installer.receipt_path) == self.receipt
                and prepared.packet == self.packet()
                and verify_metadata_permit(
                    prepared.permit.raw, self.host.pin, self.issuer, self.receipt, prepared.permit.identity_pin, now=now
                )
                == prepared.permit
            )
        except Exception:
            return False

    def status(self, prepared):
        """Read-only workspace generation before needing an operational cohort."""
        if not self.current(prepared):
            raise _deny()
        binding = self.installer.runtime()
        args = workspace_collect_args(binding.workspace, self.issuer, self.receipt)
        args = args[: args.index(binding.workspace)] + [
            '-e',
            'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1',
            '-e',
            'KAORI_MANAGED_SSH_METADATA_STATUS_JOB=1',
            binding.workspace,
            'python',
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_metadata_status',
        ]
        request = dict(
            schema='kaori.local.managed_ssh_metadata.status.v1',
            project=self.issuer.project,
            source=self.issuer.source_sha,
            issuer_install=_encode(self.installer.issuer_raw),
            receipt=asdict(self.receipt),
            permit=_encode(prepared.permit.raw),
            identity_pin=prepared.permit.identity_pin,
        )
        result = self.installer.invoke_json(args, request)
        if (
            set(result) != {'schema', 'generation', 'due'}
            or result['schema'] != 'kaori.local.managed_ssh_metadata.status_result.v1'
            or not re.fullmatch(r'[a-f0-9]{64}', result['generation'])
            or type(result['due']) is not bool
            or not self.current(prepared)
        ):
            raise _deny()
        return result

    def maybe_refresh(self, prepared):
        """Refresh an aged generation once; no blind retry even after crash."""
        from scripts.devcontainer.managed_ssh_metadata_refresh_ledger import (
            complete_refresh,
            require_refresh_clear,
            reserve_refresh,
        )

        try:
            previous = self.status(prepared)
            if previous['due'] is False:
                require_refresh_clear(self.host.directory, self.plan.fingerprint)
                return None
            claim = reserve_refresh(self.host.directory, self.plan.fingerprint, previous['generation'])
            count = self.collect(prepared)
            current = self.status(prepared)
            if current['due'] is not False or current['generation'] == previous['generation']:
                raise _deny()
            complete_refresh(self.host.directory, claim, current['generation'])
            return count
        except Exception:
            raise _deny() from None

    def _stop_owned(self, name, nonce):
        result = subprocess.run(
            [
                'docker',
                '--context',
                self.host.context,
                'inspect',
                '--type',
                'container',
                '--format',
                '{{index .Config.Labels "org.kaori.metadata-refresh.attempt"}}',
                name,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5,
        )
        if result.returncode:
            return
        if result.stdout.decode('ascii').strip() != nonce:
            raise _deny()
        self.host.invoke(['rm', '-f', name], timeout=10)

    def collect(self, prepared):
        """One scoped refresh; failure holds, no token output or hidden retries."""
        if type(prepared) is not PreparedMetadata or not self.current(prepared):
            raise _deny()
        binding = self.installer.runtime()
        if not self.health(prepared.permit.identity_pin):
            raise _deny()
        now = datetime.now(UTC)
        deadline = min(now + timedelta(seconds=149), prepared.permit.expires_at)
        if deadline - now < timedelta(seconds=30):
            raise _deny()
        limit = time.monotonic() + (deadline - now).total_seconds()
        nonce = secrets.token_hex(32)
        name = self.issuer.project + '-metadata-' + nonce[:16]
        args = metadata_command(self.commands, 'collect')
        command = [
            'docker',
            '--context',
            self.host.context,
            *args[:1],
            '--name',
            name,
            '--label',
            'org.kaori.metadata-refresh.attempt=' + nonce,
            *args[1:],
        ]
        message = dict(
            schema=START,
            packet=prepared.packet,
            permit=_encode(prepared.permit.raw),
            identity_pin=prepared.permit.identity_pin,
            deadline=deadline.isoformat(),
        )

        def collect(token):
            if self.installer.runtime() != binding or not self.current(prepared):
                raise _deny()
            output = self.host.invoke(
                workspace_collect_args(binding.workspace, self.issuer, self.receipt),
                (token + '\n').encode('ascii'),
                timeout=min(100, max(1, int(limit - time.monotonic()) - 5)),
            )
            return parse_collection(output)

        child = None
        try:
            child = subprocess.Popen(
                command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
            )
            if child.stdin is None or child.stdout is None:
                raise _deny()
            count = drive_collection(
                _DeadlineReader(child.stdout.fileno(), limit),
                _DeadlineWriter(child.stdin.fileno(), limit),
                request=message,
                permit_ref=prepared.permit.evidence_ref,
                current=lambda: self.current(prepared),
                collect=collect,
            )
            if child.wait(timeout=max(0.01, limit - time.monotonic())) != 0 or self.installer.runtime() != binding:
                raise _deny()
            return count
        except Exception:
            # Closing the private pipe gives the isolated job a chance to
            # retire its parent and any child before killing a stuck process.
            if child is not None and child.poll() is None:
                if child.stdin is not None:
                    child.stdin.close()
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
            self._stop_owned(name, nonce)
            raise _deny() from None
        finally:
            if child is not None:
                if child.stdin is not None and not child.stdin.closed:
                    child.stdin.close()
                if child.stdout is not None:
                    child.stdout.close()
