"""Optional installed managed SSH evidence controller on the protected host.

Uses the already-qualified issuer HostService runtime and independently
activated SSH installation. An uninstalled controller never acts. The
application receives only an informational heartbeat. No host/worker access,
approval or execution is possible in this component.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.devcontainer.managed_issuer_host_controller import (  # noqa: E402
    controller_activation_ready,
    read_existing_host_pin,
    sign_with_existing_host_key,
)
from scripts.devcontainer.managed_issuer_protocol import _DeadlineReader, _DeadlineWriter, canonical_statement  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_commands import ManagedSSHCommands  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_failure_context import (  # noqa: E402
    FailureStage,
    mark_stage,
    reject_failure_frame,
)
from scripts.devcontainer.managed_ssh_evidence_host_attempt import prepare_attempt  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_host_finish import (  # noqa: E402
    drive_installer,
    encode,
    finish_publication,
    public_deadline,
    public_workspace_session,
)  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_host_installation import read_installation, verify_bound_receipt  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_ledger import claim, reserve_preparation, scope_claimed  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_protocol import (  # noqa: E402
    drive_exchange,
    frame,
    write,
)  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import read_receipt  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_warm_jobs import READY, warm_jobs  # noqa: E402


def _deny():
    return ValueError('Managed SSH installed controller refused; preserve target.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def _receipt_path(issuer):
    """Discover exactly one historical protected receipt; never follow links."""
    directory = Path.home() / '.kaori-dev' / 'portable-ssh-receipts' / issuer.project
    for part in (directory.parent.parent, directory.parent, directory):
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise _deny()
    if os.path.lexists(directory / 'enrollment.pending'):
        raise _deny()
    matches = tuple(directory.glob('local-ssh-enrollment-*.verified'))
    if len(matches) != 1:
        raise _deny()
    return matches[0]


def _receipt(issuer, installation, pin, directory):
    path = _receipt_path(issuer)
    receipt = read_receipt(path)
    verify_bound_receipt(directory, pin, issuer, installation, receipt, now=datetime.now(UTC))
    return path


class ManagedSSHHostService:
    def __init__(self, host, installation, receipt):
        self.host = host
        self.installation = installation
        self.issuer = host.permit
        self.commands = ManagedSSHCommands(self.issuer.project, self.issuer.job_image, installation.plan_ref, receipt)
        self.receipt = receipt
        self.attempts = host.directory / 'managed-ssh-evidence-attempts'
        self.binding = None

    def runtime(self):
        """Full exact installed runtime and activation check before boundaries."""
        if (
            not controller_activation_ready(self.host.directory, self.issuer)
            or read_existing_host_pin(self.host.directory) != self.host.pin
            or read_installation(self.host.directory, self.host.pin, self.issuer, now=datetime.now(UTC))
            != self.installation
        ):
            raise _deny()
        binding = self.host.runtime()
        if self.binding is not None and binding != self.binding:
            raise _deny()
        self.binding = binding
        self.commands._qualify()
        if _receipt(self.issuer, self.installation, self.host.pin, self.host.directory) != self.receipt:
            raise _deny()
        return binding

    def current_installation(self):
        """Fast host-only recheck; full Docker binding at phase boundaries."""
        try:
            mark_stage('install-source')
            root = Path(__file__).resolve().parents[2]
            head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, capture_output=True, check=False, timeout=5)
            clean = subprocess.run(
                ['git', 'status', '--porcelain', '--untracked-files=no'],
                cwd=root,
                capture_output=True,
                check=False,
                timeout=5,
            )
            if (
                head.returncode != 0
                or head.stdout.decode('ascii').strip() != self.issuer.source_sha
                or clean.returncode != 0
                or clean.stdout
            ):
                return False
            mark_stage('install-activation')
            if not controller_activation_ready(self.host.directory, self.issuer):
                return False
            mark_stage('install-pin')
            if read_existing_host_pin(self.host.directory) != self.host.pin:
                return False
            mark_stage('install-permit')
            if (
                read_installation(self.host.directory, self.host.pin, self.issuer, now=datetime.now(UTC))
                != self.installation
            ):
                return False
            mark_stage('install-receipt')
            return _receipt(self.issuer, self.installation, self.host.pin, self.host.directory) == self.receipt
        except Exception:
            return False

    def workspace_args(self, *, warm=False):
        if self.binding is None:
            raise _deny()
        args = [
            'exec',
            '-i',
            '--user',
            '1000:1000',
            '--workdir',
            '/workspace/kaori',
            '-e',
            'APP_ENV=development',
            '-e',
            'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1',
            '-e',
            'KAORI_MANAGED_SSH_WORKSPACE_JOB=1',
        ]
        if warm is True:
            args += ['-e', 'KAORI_MANAGED_SSH_PREWARM=1']
        return args + [
            self.binding.workspace,
            'python',
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_evidence_workspace_job',
        ]

    def invoke_json(self, args, message, timeout=20):
        raw = self.host.invoke(args, canonical_statement(message) + b'\n', timeout)
        result = json.loads(raw)
        if type(result) is not dict or canonical_statement(result) + b'\n' != raw:
            raise _deny()
        return result

    def observe(self, *, prepared_job=None):
        message = dict(
            schema='kaori.local.managed_ssh_observe.v1',
            project=self.issuer.project,
            connection_id=self.issuer.connection_id,
            source=self.issuer.source_sha,
            image=self.issuer.job_image,
            identity_pins=list(self.installation.identity_pins),
            install=encode(self.installation.raw),
        )
        request = {
            'schema': 'kaori.local.managed_ssh_workspace.observe.v1',
            'packet': encode(canonical_statement(message)),
        }
        if prepared_job is None:
            result = self.invoke_json(self.workspace_args(), request)
        else:
            # One dedicated, already READY, read-only workspace process.
            # App startup is outside this observation's existing 20s budget.
            mark_stage('reobserve-transport')
            result = prepared_job.execute(request, deadline=time.monotonic() + 20)
            mark_stage('reobserve-response')
        if (
            type(result) is not dict
            or set(result) != {'schema', 'plan_ref', 'install_ref', 'bundle', 'publication_ready', 'request'}
            or result['schema'] != 'kaori.local.managed_ssh_observation.v1'
            or result['plan_ref'] != self.installation.plan_ref
            or result['install_ref'] != self.installation.install_ref
            or type(result['publication_ready']) is not bool
        ):
            raise _deny()
        return result

    def rebind_idle(self):
        """Read actual committed requests and non-admitting heartbeat, even if evidence expired."""
        binding = self.runtime()
        packet = dict(
            schema='kaori.automation.managed_ssh_rebind_idle.v1',
            project=self.issuer.project,
            source=self.issuer.source_sha,
            connection_id=self.issuer.connection_id,
        )
        args = [
            'exec',
            '-i',
            '--user',
            '1000:1000',
            '--workdir',
            '/workspace/kaori',
            '-e',
            'APP_ENV=development',
            '-e',
            'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1',
            '-e',
            'KAORI_MANAGED_SSH_REBIND_IDLE=1',
            binding.workspace,
            'python',
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_rebind_idle',
        ]
        result = self.invoke_json(args, packet, timeout=45)
        if result != {'state': 'inactive'} or self.runtime() != binding:
            raise _deny()
        return result

    def status(self, observation, status):
        self.runtime()
        message = dict(
            schema='kaori.local.managed_ssh_public_status.v1',
            project=self.issuer.project,
            connection_id=self.issuer.connection_id,
            source=self.issuer.source_sha,
            image=self.issuer.job_image,
            identity_pins=list(self.installation.identity_pins),
            install=encode(self.installation.raw),
            cluster=self.issuer.cluster_id,
            bundle=observation['bundle'],
            status=status,
        )
        result = self.invoke_json(self.commands.public('status'), message)
        if (
            set(result) != {'schema', 'status_ref'}
            or result['schema'] != 'kaori.local.managed_ssh_public_status_written.v1'
            or not _hex(result['status_ref'])
        ):
            raise _deny()

    def sign(self, statement):
        self.runtime()
        return sign_with_existing_host_key(self.host.directory, statement, self.host.pin)

    def _docker(self, args):
        return ['docker', '--context', self.host.context, *args]

    def _owned(self, args, ref, purpose):
        if not _hex(ref) or purpose not in (
            'producer',
            'sign-login',
            'inspect-login',
            'sign-retire',
            'inspect-retire',
            'public-install',
            'public-qualify',
        ):
            raise _deny()
        name = self.issuer.project + '-managed-ssh-' + ref[:16] + '-' + purpose
        return [*args[:1], '--name', name, '--label', 'org.kaori.managed-ssh.attempt=' + ref, *args[1:]], name

    def _stop_owned(self, name, ref):
        # Only the exact attempt-labelled container can be removed. Missing
        # means no cleanup action. A collision or changed label never removes.
        result = subprocess.run(
            self._docker(
                [
                    'inspect',
                    '--type',
                    'container',
                    '--format',
                    '{{index .Config.Labels "org.kaori.managed-ssh.attempt"}}',
                    name,
                ]
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5,
        )
        if result.returncode:
            return
        if result.stdout.decode('ascii').strip() != ref:
            raise _deny()
        self.host.invoke(['rm', '-f', name], timeout=10)

    def warm_specs(self):
        """No attempt exists yet; isolated jobs only import and wait for input."""
        self.runtime()
        warm_ref = secrets.token_hex(32)
        specs = {
            'workspace': (
                self._docker(self.workspace_args(warm=True)),
                {'schema': READY, 'job': 'workspace'},
                lambda: None,
            )
        }
        for purpose in ('sign', 'inspect'):
            for operation in ('login', 'retire'):
                name = purpose + '-' + operation
                args, container = self._owned(
                    self.commands.role(purpose, operation=operation, warm=True), warm_ref, name
                )
                specs[name] = (
                    self._docker(args),
                    {'schema': READY, 'job': name},
                    lambda container=container: self._stop_owned(container, warm_ref),
                )
        args, container = self._owned(self.commands.producer(warm=True), warm_ref, 'producer')
        specs['producer'] = (
            self._docker(args),
            {'schema': READY, 'job': 'producer'},
            lambda: self._stop_owned(container, warm_ref),
        )
        return specs

    def warm_public_specs(self):
        """Four idle public-only processes, initially no proof or signer input."""
        self.runtime()
        warm_ref = secrets.token_hex(32)
        specs = {
            'public-observe': (
                self._docker(self.workspace_args(warm=True)),
                {'schema': READY, 'job': 'workspace'},
                lambda: None,
            ),
            'public-workspace': (
                self._docker(self.workspace_args(warm=True)),
                {'schema': READY, 'job': 'workspace'},
                lambda: None,
            ),
        }
        for operation in ('qualify', 'install'):
            name = 'public-' + operation
            args, container = self._owned(self.commands.public(operation, warm=True), warm_ref, name)
            specs[name] = (
                self._docker(args),
                {'schema': READY, 'job': name},
                lambda container=container: self._stop_owned(container, warm_ref),
            )
        return specs

    def produce_warm(self, pool, packet, ticket, lease):
        """Use only already-ready one-use jobs within the exact 90s attempt."""
        ref = ticket.evidence_ref
        encoded = encode(packet)
        deadline = time.monotonic() + max(0, min(90, (ticket.expires_at - datetime.now(UTC)).total_seconds()))
        mark_stage('workspace-stream')
        wreader, wwriter = pool['workspace'].streams(deadline=deadline)
        mark_stage('producer-stream')
        preader, pwriter = pool['producer'].streams(deadline=deadline)
        mark_stage('workspace-start')
        write(wwriter, {'schema': 'kaori.local.managed_ssh_workspace.start.v1', 'attempt_ref': ref, 'packet': encoded})
        seq = 0
        observed_at = None

        def current():
            nonlocal seq
            mark_stage('lease-current')
            if not lease.current(ref, now=datetime.now(UTC)) or not self.current_installation():
                return False
            mark_stage('workspace-current')
            seq += 1
            write(
                wwriter,
                {
                    'schema': 'kaori.local.managed_ssh_workspace.request.v1',
                    'attempt_ref': ref,
                    'sequence': seq,
                    'operation': 'current',
                },
            )
            mark_stage('workspace-frame')
            reply = frame(wreader)
            reject_failure_frame(reply, expected_job='workspace')
            return reply == {
                'schema': 'kaori.local.managed_ssh_workspace.response.v1',
                'attempt_ref': ref,
                'sequence': seq,
                'status': 'qualified',
            }

        def role(purpose, operation, token=None):
            mark_stage(purpose + '-' + operation)
            message = {'schema': 'kaori.local.managed_ssh_role.request.v1', 'packet': encoded}
            if token is not None:
                message['parent'] = token
            result = pool[purpose + '-' + operation].execute(
                message, deadline=deadline if operation == 'login' else time.monotonic() + 30
            )
            if operation == 'login':
                if (
                    set(result) != {'schema', 'attempt_ref', 'purpose', 'parent'}
                    or result['schema'] != 'kaori.local.managed_ssh_role.parent.v1'
                    or result['attempt_ref'] != ref
                    or result['purpose'] != purpose
                ):
                    raise _deny()
                return result['parent']
            if result != {'schema': 'kaori.local.managed_ssh_role.retired.v1', 'attempt_ref': ref, 'purpose': purpose}:
                raise _deny()

        def observed(payload):
            nonlocal observed_at
            observed_at = datetime.now(UTC)
            lease.observe_proof(sha256(payload).hexdigest(), now=observed_at)

        result = drive_exchange(
            preader,
            pwriter,
            expected_ref=ref,
            packet=packet,
            read_current=current,
            acquire=lambda role_name: role(role_name, 'login'),
            retire=lambda role_name, token: role(role_name, 'retire', token),
            on_public_result=observed,
        )
        if observed_at is None:
            raise _deny()
        mark_stage('producer-exit')
        pool['producer'].finish(deadline=time.monotonic() + 5)
        seq += 1
        close_deadline = time.monotonic() + 10
        worker = pool['workspace'].child
        mark_stage('workspace-close')
        write(
            _DeadlineWriter(worker.stdin.fileno(), close_deadline),
            {
                'schema': 'kaori.local.managed_ssh_workspace.request.v1',
                'attempt_ref': ref,
                'sequence': seq,
                'operation': 'close',
            },
        )
        reply = frame(_DeadlineReader(worker.stdout.fileno(), close_deadline))
        reject_failure_frame(reply, expected_job='workspace')
        if reply != {
            'schema': 'kaori.local.managed_ssh_workspace.response.v1',
            'attempt_ref': ref,
            'sequence': seq,
            'status': 'closed',
        }:
            raise _deny()
        mark_stage('workspace-exit')
        pool['workspace'].finish(deadline=close_deadline)
        return result, observed_at

    def publish(self, message, ref, public_request, prepared_job):
        self.runtime()
        public_request.prewarm()
        deadline = public_deadline(datetime.fromisoformat(message['proof_observed_at']))
        reader, writer = prepared_job.streams(deadline=deadline)
        write(writer, message)

        def finalize():
            response = public_request(
                dict(
                    schema='kaori.local.managed_ssh_workspace.public_finish.v1',
                    operation='finalize',
                    packet=message['packet'],
                    attempt_ref=ref,
                    proof_observed_at=message['proof_observed_at'],
                    payload=message['payload'],
                    signature=message['signature'],
                ),
            )
            if (
                set(response) != {'schema', 'attempt_ref', 'name', 'artifact'}
                or response['schema'] != 'kaori.local.managed_ssh_workspace.public_finished.v1'
                or response['attempt_ref'] != ref
            ):
                raise _deny()
            return {k: response[k] for k in ('name', 'artifact')}

        result = drive_installer(reader, writer, expected_ref=ref, finalize=finalize)
        prepared_job.finish(deadline=deadline)
        return result

    def cycle(self):
        self.runtime()
        observation = self.observe()
        if observation['request'] is None or observation['publication_ready'] is not True:
            self.status(observation, 'idle')
            return 'idle'
        self.attempts.mkdir(mode=0o700, exist_ok=True)
        request = observation['request']
        if scope_claimed(
            self.attempts, plan=observation['plan_ref'], cohort=request['cohort_ref'], issuer=request['issuer_ref']
        ):
            self.status(observation, 'attention')
            return 'attention'
        self.status(observation, 'preparing')
        lease = None
        stage = 'reserve-preparation'
        started = time.monotonic()

        def report_warm(value):
            nonlocal stage
            # Only fixed role/stage names may enter the operational journal.
            if re.fullmatch(
                r'warm-(?:start|ready)-(?:workspace|sign-login|sign-retire|inspect-login|inspect-retire|producer|public-observe|public-workspace|public-qualify|public-install)',
                value,
            ):
                stage = value

        try:
            reservation = reserve_preparation(
                self.attempts,
                plan=observation['plan_ref'],
                cohort=request['cohort_ref'],
                issuer=request['issuer_ref'],
                nonce=request['nonce'],
            )
            stage = 'warm-public-pool'
            with warm_jobs(self.warm_public_specs(), timeout=90, report=report_warm) as public_pool:
                stage = 'warm-specifications'
                specs = self.warm_specs()
                stage = 'warm-pool'
                with warm_jobs(specs, timeout=90, report=report_warm) as pool:
                    stage = 'cohort-reobserve'
                    with FailureStage('host') as diagnostic:
                        try:
                            mark_stage('reobserve-transport')
                            refreshed = self.observe(prepared_job=public_pool['public-observe'])
                        except Exception:
                            stage = diagnostic.label
                            raise
                    stage = 'cohort-publication-closed'
                    if refreshed['publication_ready'] is not True:
                        raise _deny()
                    stage = 'cohort-request-unavailable'
                    if refreshed['request'] is None:
                        raise _deny()
                    stage = 'cohort-request-changed'
                    if refreshed['request'] != observation['request']:
                        raise _deny()
                    observation = refreshed
                    stage = 'preparing-status'
                    self.status(observation, 'preparing')
                    stage = 'attempt-construction'
                    packet, ticket = prepare_attempt(
                        observation=observation,
                        raw_install=self.installation.raw,
                        project=self.issuer.project,
                        connection_id=self.issuer.connection_id,
                        source=self.issuer.source_sha,
                        image=self.issuer.job_image,
                        identity_pins=self.installation.identity_pins,
                        receipt_name=self.receipt.name,
                        cluster=self.issuer.cluster_id,
                        now=datetime.now(UTC),
                        sign=self.sign,
                    )
                    stage = 'attempt-claim'
                    lease = claim(self.attempts, ticket, now=datetime.now(UTC), preparation=reservation)
                    stage = 'produce-warm'
                    with FailureStage('host') as diagnostic:
                        try:
                            payload, observed = self.produce_warm(pool, packet, ticket, lease)
                        except Exception:
                            stage = diagnostic.label
                            raise
                    stage = 'warm-cleanup'
                stage = 'runtime-recheck'
                self.runtime()
                stage = 'public-session'
                with public_workspace_session(
                    None,
                    packet=packet,
                    prepared_job=public_pool['public-workspace'],
                    attempt_ref=ticket.evidence_ref,
                    proof_observed_at=observed,
                ) as public_request:
                    stage = 'public-qualification-publication'
                    digest = finish_publication(
                        packet=packet,
                        payload=payload,
                        attempt_ref=ticket.evidence_ref,
                        pin=self.host.pin,
                        proof_observed_at=observed,
                        qualify=lambda msg: public_pool['public-qualify'].execute(
                            msg, deadline=public_deadline(observed)
                        ),
                        independent_sign=self.sign,
                        install=lambda msg: self.publish(
                            msg, ticket.evidence_ref, public_request, public_pool['public-install']
                        ),
                        readback=public_request,
                        current=lambda: (
                            self.current_installation()
                            and lease.public_current(
                                sha256(payload).hexdigest(), observed_at=observed, now=datetime.now(UTC)
                            )
                        ),
                        record_proof=lambda digest: lease.qualify_observed(digest, now=datetime.now(UTC)),
                    )
            stage = 'attempt-completion'
            lease.complete(digest, readback=6)
            try:
                self.status(self.observe(), 'ready')
            except Exception:
                pass  # committed evidence remains exact; stale heartbeat cannot authorize
            return 'ready'
        except Exception:
            # Keep failure details private; these are fixed stage names and a
            # bounded elapsed duration, never exceptions or protocol packets.
            try:
                print(
                    f'MANAGED_SSH_STAGE_REFUSED={stage}; elapsed_ms={int((time.monotonic() - started) * 1000)}',
                    flush=True,
                )
            except Exception:
                pass  # diagnostic sink must never interrupt fail-closed cleanup
            if lease is not None:
                try:
                    lease.failed()
                except Exception:
                    pass
            self.status(self.observe(), 'attention')
            return 'attention'


def installed_cycle(host):
    """Separate optional controller lane; absent activation is a safe no-op."""
    installation = read_installation(host.directory, host.pin, host.permit, now=datetime.now(UTC))
    if installation is None:
        return 'not-installed'
    from scripts.devcontainer.managed_ssh_evidence_deployment import InstallerHost
    from scripts.devcontainer.managed_ssh_metadata_host import MetadataHost, PreparedMetadata
    from scripts.devcontainer.managed_ssh_metadata_readback import read_bound

    installer = InstallerHost(host)
    metadata = MetadataHost(installer)
    permit = read_bound(host.directory, host.pin, host.permit, installer.receipt, installation, now=datetime.now(UTC))
    if permit is None:
        return 'attention'
    metadata.maybe_refresh(PreparedMetadata(metadata.packet(), {}, permit))
    return ManagedSSHHostService(
        host, installation, _receipt(host.permit, installation, host.pin, host.directory)
    ).cycle()


def service_unit(root, python):
    """Render an independent installer-owned service; no HTTP listener."""
    for path in (root, python):
        if type(path) is not str or re.fullmatch(r'/[A-Za-z0-9_./-]+', path) is None or '..' in path.split('/'):
            raise _deny()
    return f"""[Unit]
Description=KAORI managed SSH evidence controller

[Service]
Type=simple
WorkingDirectory={root}
ExecStart={python} -I -B {root}/scripts/devcontainer/managed_ssh_evidence_host_service.py --loop
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""


def main():
    if sys.argv[1:] not in (['--once'], ['--loop'], ['--qualify']):
        return 2
    from scripts.devcontainer.managed_issuer_host_service import HostService

    if sys.argv[1:] == ['--qualify']:
        try:
            host = HostService()
            installation = read_installation(host.directory, host.pin, host.permit, now=datetime.now(UTC))
            if installation is None:
                raise _deny()
            service = ManagedSSHHostService(
                host, installation, _receipt(host.permit, installation, host.pin, host.directory)
            )
            service.runtime()
            service.observe()
            print('MANAGED_SSH_CONTROLLER=QUALIFIED', flush=True)
            return 0
        except Exception:
            print('MANAGED_SSH_CONTROLLER=NOT_QUALIFIED', flush=True)
            return 1
    previous = None
    while True:
        try:
            status = installed_cycle(HostService())
        except Exception:
            status = 'attention'
        if status != previous:
            print('MANAGED_SSH_CONTROLLER=' + status.upper().replace('-', '_'), flush=True)
            previous = status
        if sys.argv[1:] == ['--once']:
            return int(status == 'attention')
        time.sleep(10)


if __name__ == '__main__':
    raise SystemExit(main())
