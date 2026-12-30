"""Protected installer orchestration for the managed SSH evidence service.

Fresh enrollment calls this adapter from an already-authorized native
installer lifecycle; the runtime never retains root or a generic policy
writer. For an existing Development deployment, a separately authorized
one-time transition uses the existing private recovery ceremony.
"""

from __future__ import annotations

import base64
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.devcontainer.managed_issuer_host_controller import (  # noqa: E402
    _directory_fd,
    _read,
    controller_activation_ready,
    read_existing_host_pin,
    sign_with_existing_host_key,
    verify_install_permit,
)
from scripts.devcontainer.managed_issuer_installer import (  # noqa: E402
    _owned_directory,
    install_unit_definition,
    install_wsl_identity,
)  # noqa: E402
from scripts.devcontainer.managed_issuer_protocol import canonical_statement  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_commands import ManagedSSHCommands  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_host_installation import (  # noqa: E402
    activate_bound_installation,
    existing_native_role_origin,
    find_native_origin,
    historical_plan_exists,
    prepare_bound_installation,
    prepared_exists,
    read_prepared_installation,
    verify_installation,
)
from scripts.devcontainer.managed_ssh_evidence_host_service import _receipt_path, service_unit  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_install_readback import native_payload, rebound_payload, verify_record  # noqa: E402
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import binding_payload, read_receipt, verify_binding  # noqa: E402


def _deny():
    return ValueError('Managed SSH deployment installer refused; preserve target. No automatic retry.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def _encode(raw):
    return base64.b64encode(raw).decode('ascii')


def _decode(value, limit=16384):
    raw = base64.b64decode(value, validate=True)
    if not 0 < len(raw) <= limit or _encode(raw) != value:
        raise _deny()
    return raw


def _time(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise _deny()
    return parsed


def _stable_bundle(raw):
    result = json.loads(raw)
    if canonical_statement(result) != raw or result.get('schema') != 'kaori.local.ssh_evidence_intake.v1':
        raise _deny()
    return {k: v for k, v in result.items() if k not in ('issued_at', 'expires_at')}


def validate_prepared(result, issuer, observation, now, *, role_origin=None):
    """Host checks exact public role pins and unsigned statement, before signing."""
    if (
        type(result) is not dict
        or set(result) != {'schema', 'plan_ref', 'issuer_install_ref', 'public', 'payload'}
        or result['schema'] != 'kaori.local.managed_ssh_installer_prepared.v1'
        or result['plan_ref'] != observation['plan_ref']
        or result['issuer_install_ref'] != observation['issuer_install_ref']
        or type(result['public']) is not dict
        or set(result['public']) != {'plan_ref', 'identities'}
        or result['public']['plan_ref'] != result['plan_ref']
    ):
        raise _deny()
    identities = result['public']['identities']
    if type(identities) is not dict or set(identities) != {'sign', 'inspect'}:
        raise _deny()
    pins = []
    for purpose in ('sign', 'inspect'):
        entry = identities[purpose]
        if type(entry) is not dict or set(entry) != {'public_der', 'public_sha256'}:
            raise _deny()
        pin = sha256(_decode(entry['public_der'], 4096)).hexdigest()
        if pin != entry['public_sha256']:
            raise _deny()
        pins.append(pin)
    if pins[0] == pins[1]:
        raise _deny()
    if role_origin is not None:
        # Host already qualified the old activation, exact native readback
        # and enrolled receipt. A different returned identity must refuse
        # before emitting even an in-memory independent signature.
        original = json.loads(role_origin)['payload']
        if original['plan_fingerprint'] != observation['plan_ref'] or tuple(pins) != (
            original['sign_identity_sha256'],
            original['inspect_identity_sha256'],
        ):
            raise _deny()
    expected = dict(
        schema='kaori.local.managed_ssh_evidence_install.v1',
        state='active',
        purpose='publish-typed-public-ssh-evidence',
        project=issuer.project,
        connection_id=issuer.connection_id,
        plan_fingerprint=observation['plan_ref'],
        source_sha=issuer.source_sha,
        job_image=issuer.job_image,
        sign_identity_sha256=pins[0],
        inspect_identity_sha256=pins[1],
        key_sha256=issuer.key_sha256,
    )
    payload = result['payload']
    if (
        type(payload) is not dict
        or set(payload) != set(expected) | {'issued_at', 'expires_at'}
        or any(payload.get(k) != v for k, v in expected.items())
    ):
        raise _deny()
    issued, expires = _time(payload['issued_at']), _time(payload['expires_at'])
    if (
        type(payload['connection_id']) is not int
        or not now - timedelta(minutes=2) <= issued <= now < expires <= issuer.expires_at
        or expires - issued > timedelta(days=30)
    ):
        raise _deny()
    return payload, tuple(pins)


class InstallerHost:
    def __init__(self, host):
        stage = 'runtime-qualification'
        try:
            self.host = host
            self.issuer = host.permit
            self.pin = host.pin
            self.receipt_path = _receipt_path(self.issuer)
            stage = 'receipt-read'
            self.receipt = read_receipt(self.receipt_path)
            stage = 'issuer-permit-read'
            fd = _directory_fd(host.directory)
            try:
                self.issuer_raw = _read(fd, f'managed-issuer-{self.issuer.source_sha}.json', 16384)
            finally:
                os.close(fd)
            self.binding = None
            stage = 'runtime-binding'
            self.runtime()
            stage = 'native-role-origin'
            self.role_origin = existing_native_role_origin(
                host.directory, self.pin, self.issuer, self.receipt, now=datetime.now(UTC)
            )
        except Exception as exc:
            raise ValueError('Managed SSH deployment refused at ' + _installer_refusal_stage(exc, stage)) from None

    def runtime(self):
        if (
            not controller_activation_ready(self.host.directory, self.issuer)
            or read_existing_host_pin(self.host.directory) != self.pin
            or verify_install_permit(
                self.issuer_raw,
                self.pin,
                project=self.issuer.project,
                source=self.issuer.source_sha,
                now=datetime.now(UTC),
            )
            != self.issuer
            or read_receipt(self.receipt_path) != self.receipt
        ):
            raise _deny()
        binding = self.host.runtime()
        if self.binding is not None and binding != self.binding:
            raise _deny()
        self.binding = binding
        return binding

    def invoke_json(self, args, message, timeout=30):
        raw = self.host.invoke(args, canonical_statement(message) + b'\n', timeout)
        result = json.loads(raw)
        if type(result) is not dict or canonical_statement(result) + b'\n' != raw:
            raise _deny()
        return result

    def observe(self):
        binding = self.runtime()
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
            '-e',
            'KAORI_MANAGED_SSH_INSTALLER_JOB=1',
            binding.workspace,
            'python',
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_evidence_workspace_job',
        ]
        message = dict(
            schema='kaori.local.managed_ssh_workspace.installer_observe.v1',
            project=self.issuer.project,
            source=self.issuer.source_sha,
            issuer_install=_encode(self.issuer_raw),
            cluster=self.receipt.cluster,
            record=self.receipt.record,
            created_at=datetime.fromisoformat(self.receipt.created_at).isoformat(),
        )
        if self.role_origin is not None:
            message['role_origin'] = _encode(self.role_origin)
        observation = self.invoke_json(args, message)
        if (
            set(observation) != {'schema', 'issuer_install_ref', 'plan_ref', 'bundle'}
            or observation['schema'] != 'kaori.local.managed_ssh_workspace.installer_observed.v1'
            or observation['issuer_install_ref'] != self.issuer.evidence_ref
            or not _hex(observation['plan_ref'])
        ):
            raise _deny()
        _stable_bundle(_decode(observation['bundle']))
        return observation

    def same(self, observation):
        fresh = self.observe()
        return (
            fresh['plan_ref'] == observation['plan_ref']
            and fresh['issuer_install_ref'] == observation['issuer_install_ref']
            and _stable_bundle(_decode(fresh['bundle'])) == _stable_bundle(_decode(observation['bundle']))
        )

    def commands(self, plan_ref):
        return ManagedSSHCommands(self.issuer.project, self.issuer.job_image, plan_ref, self.receipt_path)

    def role_health(self, plan, pins):
        self.runtime()
        commands = self.commands(plan)
        for purpose, pin in zip(('sign', 'inspect'), pins, strict=True):
            result = self.invoke_json(
                commands.installer('health', purpose),
                dict(schema='kaori.local.managed_ssh_role.health.v1', purpose=purpose, public_sha256=pin),
            )
            if result != {
                'schema': 'kaori.local.managed_ssh_role.healthy.v1',
                'purpose': purpose,
                'public_sha256': pin,
            }:
                raise _deny()
        return True

    def prepare(self, *, allow_create=True):
        stage = 'metadata'
        try:
            stage = 'metadata'
            observation = self.observe()
            commands = self.commands(observation['plan_ref'])
            packet = dict(
                schema='kaori.local.managed_ssh_installer_packet.v1',
                project=self.issuer.project,
                source=self.issuer.source_sha,
                image=self.issuer.job_image,
                cluster=self.issuer.cluster_id,
                receipt_name=self.receipt.name,
                issuer_install=_encode(self.issuer_raw),
                bundle=observation['bundle'],
                plan_ref=observation['plan_ref'],
            )
            if self.role_origin is not None:
                packet['role_origin'] = _encode(self.role_origin)
            allow_create = (
                allow_create
                and self.role_origin is None
                and not historical_plan_exists(self.host.directory, observation['plan_ref'])
            )
            stage = 'role-root'
            if allow_create and self.invoke_json(
                commands.installer('root'), {'schema': 'kaori.local.managed_ssh_role_root.prepare.v1'}
            ) != {'schema': 'kaori.local.managed_ssh_role_root.prepared.v1'}:
                raise _deny()
            stage = 'role-custody'
            result = self.invoke_json(
                commands.installer('prepare' if allow_create else 'prepare-reuse'), packet, timeout=60
            )
            payload, pins = validate_prepared(
                result, self.issuer, observation, datetime.now(UTC), role_origin=self.role_origin
            )
            stage = 'role-health'
            if self.role_health(observation['plan_ref'], pins) is not True or not self.same(observation):
                raise _deny()
            self.runtime()
            stage = 'independent-permit'
            envelope = canonical_statement(
                {
                    'payload': payload,
                    'signature': sign_with_existing_host_key(
                        self.host.directory, canonical_statement(payload), self.pin
                    ).hex(),
                }
            )
            installation = verify_installation(envelope, self.pin, self.issuer, now=datetime.now(UTC))
            stage = 'receipt-binding'
            receipt_payload = binding_payload(
                self.issuer, installation, self.receipt, _decode(observation['bundle']), now=datetime.now(UTC)
            )
            bound = canonical_statement(
                {
                    'payload': receipt_payload,
                    'signature': sign_with_existing_host_key(
                        self.host.directory, canonical_statement(receipt_payload), self.pin
                    ).hex(),
                }
            )
            verify_binding(bound, self.pin, self.issuer, installation, self.receipt, now=datetime.now(UTC))
            native = dict(
                schema='kaori.local.managed_ssh_native_install.v1',
                packet=packet,
                public=result['public'],
                install=_encode(envelope),
            )
            return observation, installation, bound, native
        except Exception:
            raise ValueError('Managed SSH deployment refused at ' + stage) from None

    def prepare_combined_proof(self):
        # Any historical proof custody makes this a reuse-only migration, even
        # if the current observation produces a different plan. A different
        # plan or missing/invalid historical origin must never create keys.
        fd = _directory_fd(self.host.directory)
        try:
            names = os.listdir(fd)
            if len(names) > 4096:
                raise _deny()
            historical = any(
                re.fullmatch(r'managed-ssh-evidence-(?:(?:readback|receipt|active)-)?[a-f0-9]{40}\.json', n)
                for n in names
            )
        finally:
            os.close(fd)
        if prepared_exists(self.host.directory, self.issuer):
            raise _deny()
        observation, installation, bound, native = self.prepare(allow_create=not historical)
        if (
            historical
            and find_native_origin(
                self.host.directory, self.pin, self.issuer, installation, self.receipt, now=datetime.now(UTC)
            )
            is None
        ):
            raise _deny()
        return observation, installation, bound, native, historical

    def install(self, *, native_installer=None, units, before_activate=None):
        """Single approved installer transaction; no generic root credential."""
        stage = 'prepare'
        try:
            if prepared_exists(self.host.directory, self.issuer):
                observation = self.observe()
                previous = read_prepared_installation(
                    self.host.directory, self.pin, self.issuer, self.receipt, now=datetime.now(UTC)
                )
                if (
                    previous.plan_ref != observation['plan_ref']
                    or self.role_health(previous.plan_ref, previous.identity_pins) is not True
                ):
                    raise _deny()

                def existing_health(candidate):
                    return (
                        candidate == previous
                        and self.same(observation)
                        and self.role_health(candidate.plan_ref, candidate.identity_pins)
                    )

                stage = 'existing-unit'
                if before_activate is not None:
                    before_activate(previous)
                unit = units.prepare()
                if not units.active(unit):
                    units.start(unit)
                return activate_bound_installation(
                    self.host.directory,
                    self.pin,
                    self.issuer,
                    self.receipt,
                    health=existing_health,
                    service_active=lambda: units.active(unit),
                    now=datetime.now(UTC),
                )
            observation, installation, bound, native = self.prepare(allow_create=native_installer is not None)
            stage = 'native-role-reuse'
            origin = find_native_origin(
                self.host.directory, self.pin, self.issuer, installation, self.receipt, now=datetime.now(UTC)
            )
            if origin is not None:
                original, record = origin
                record_payload = rebound_payload(self.issuer, installation, original, record, now=datetime.now(UTC))
            else:
                stage = 'native-role-enrollment'
                if native_installer is None:
                    raise _deny()
                result = native_installer(native, installation)
                record_payload = native_payload(self.issuer, installation, result, now=datetime.now(UTC))
            stage = 'finish-prepared'
            return self.finish_prepared(
                observation, installation, bound, record_payload, units, before_activate=before_activate
            )
        except Exception as exc:
            if stage in ('prepare', 'finish-prepared') and re.fullmatch(
                r'Managed SSH deployment refused at (metadata|role-root|role-custody|role-health|independent-permit|receipt-binding|retirement-readback|bound-preparation|unit-definition|metadata-retirement|unit-start|activation)',
                str(exc),
            ):
                raise ValueError(str(exc)) from None
            raise ValueError('Managed SSH deployment refused at ' + stage) from None

    def finish_prepared(self, observation, installation, bound, record_payload, units, *, before_activate=None):
        """Activate only the independently retired exact prepared installation."""
        stage = 'retirement-readback'
        try:
            if (
                not self.same(observation)
                or self.role_health(installation.plan_ref, installation.identity_pins) is not True
            ):
                raise _deny()
            stage = 'retirement-readback'
            native_raw = canonical_statement(
                {
                    'payload': record_payload,
                    'signature': sign_with_existing_host_key(
                        self.host.directory, canonical_statement(record_payload), self.pin
                    ).hex(),
                }
            )
            verify_record(native_raw, self.pin, self.issuer, installation, now=datetime.now(UTC))

            def health(candidate):
                return (
                    candidate.install_ref == installation.install_ref
                    and self.same(observation)
                    and self.role_health(candidate.plan_ref, candidate.identity_pins)
                )

            stage = 'bound-preparation'
            prepared = prepare_bound_installation(
                self.host.directory,
                self.pin,
                self.issuer,
                installation.raw,
                bound,
                native_raw,
                self.receipt,
                readback=health,
                now=datetime.now(UTC),
            )
            stage = 'unit-definition'
            unit = units.prepare()
            if (
                not health(prepared)
                or read_prepared_installation(
                    self.host.directory, self.pin, self.issuer, self.receipt, now=datetime.now(UTC)
                )
                != prepared
            ):
                raise _deny()
            stage = 'metadata-retirement'
            if before_activate is not None:
                before_activate(prepared)
            # With no activation marker a started service cannot perform native proof.
            stage = 'unit-start'
            units.start(unit)
            stage = 'activation'
            return activate_bound_installation(
                self.host.directory,
                self.pin,
                self.issuer,
                self.receipt,
                health=health,
                service_active=lambda: units.active(unit),
                now=datetime.now(UTC),
            )
        except Exception:
            raise ValueError('Managed SSH deployment refused at ' + stage) from None


class UserUnits:
    def __init__(self, project):
        self.project = project
        self.directory = Path.home() / '.config' / 'systemd' / 'user'

    def _systemctl(self, args, timeout):
        result = subprocess.run(
            ['systemctl', '--user', *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=timeout,
        )
        return result.returncode == 0

    def prepare(self):
        for path in (Path.home() / '.config', Path.home() / '.config' / 'systemd', self.directory):
            path.mkdir(mode=0o700, exist_ok=True)
            _owned_directory(path)
        unit = install_unit_definition(
            self.directory, self.project, service_unit(str(ROOT), sys.executable), kind='ssh-evidence'
        )
        install_wsl_identity(self.directory, unit, os.getenv('WSL_DISTRO_NAME', ''))
        if not self._systemctl(['daemon-reload'], 20):
            raise _deny()
        return unit

    def start(self, unit):
        if not self._systemctl(['enable', '--now', unit], 30):
            raise _deny()

    def active(self, unit):
        return self._systemctl(['is-active', '--quiet', unit], 10)


def native_transition(installer, message, installation):
    """Separately authorized existing Development migration; private terminal only.

    Use the existing independent recovery ceremony once. No root token passed
    from the host, no logs of private terminal input. Actual protected receipt
    is read only after a successful exit and provider root/operator retirement.
    """
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise _deny()
    installer.runtime()
    runtime = Path('/run/user/1000')
    if (
        os.geteuid() != 1000
        or runtime.resolve(strict=True) != runtime
        or subprocess.check_output(['stat', '-f', '-c', '%T', str(runtime)], text=True).strip() != 'tmpfs'
    ):
        raise _deny()
    issuer = installer.issuer
    with tempfile.TemporaryDirectory(prefix='kaori-managed-ssh-install-', dir=runtime) as folder:
        directory = Path(folder)
        intake = directory / 'intake.json'
        with intake.open('xb') as stream:
            stream.write(canonical_statement(message))
            stream.flush()
            os.fsync(stream.fileno())
        intake.chmod(0o400)
        result = directory / 'result'
        result.mkdir(mode=0o700)
        args = [
            'docker',
            '--context',
            installer.host.context,
            'run',
            '--rm',
            '-i',
            '-t',
            '--pull',
            'never',
            '--user',
            '1000:1000',
            '--network',
            issuer.project + '_default',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--log-driver',
            'none',
            '--label',
            'com.docker.compose.service=managed-ssh-recovery-isolated',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
            '--mount',
            f'type=volume,source={issuer.authority_volume},target=/run/kaori/issuer-authority,volume-nocopy,readonly',
            '--mount',
            f'type=volume,source=kaori-dev-native-portable-state-v1,volume-nocopy,volume-subpath={issuer.project}/public-ca.crt,target=/run/kaori/operator-ca.crt,readonly',
            '--mount',
            f'type=bind,source={installer.receipt_path},target=/run/kaori/ssh-evidence/{installer.receipt.name},readonly',
            '--mount',
            f'type=bind,source={intake},target=/run/kaori/managed-ssh-installer/intake.json,readonly',
            '--mount',
            f'type=bind,source={result},target=/run/kaori/managed-ssh-installer-result',
            '--workdir',
            '/workspace/kaori',
        ]
        environment = dict(
            APP_ENV='production',
            KAORI_LOCAL_RECOVERY_TARGET=issuer.project,
            KAORI_NATIVE_SSH_RECOVERY='1',
            KAORI_LOCAL_SSH_RECOVERY='1',
            KAORI_LOCAL_ISSUER_RECOVERY='1',
            KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY='1',
            KAORI_MANAGED_ISSUER_SOURCE_SHA=issuer.source_sha,
            KAORI_NATIVE_RECOVERY_IMAGE=issuer.job_image,
            KAORI_MANAGED_SSH_INSTALL_READBACK='1',
            INTEGRATION_OPENBAO_ALLOWED_ORIGINS='https://secret-store:8200',
            INTEGRATION_OPENBAO_CA_BUNDLE='/run/kaori/operator-ca.crt',
            PYTHONDONTWRITEBYTECODE='1',
            FLASK_SKIP_DOTENV='1',
        )
        for key, value in environment.items():
            args += ['--env', key + '=' + value]
        args += [
            '--entrypoint',
            'python',
            issuer.job_image,
            '-B',
            '-m',
            'scripts.openbao_native_recovery',
            'install-managed-ssh-evidence-identities',
            issuer.cluster_id,
        ]
        subprocess.run(args, cwd=ROOT, check=True, timeout=900)
        fd = os.open(result / 'readback.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 1000
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
                or not 0 < info.st_size <= 4096
            ):
                raise _deny()
            raw = stream.read(4097)
        parsed = json.loads(raw)
        if canonical_statement(parsed) != raw:
            raise _deny()
        expected = {
            'schema': 'kaori.local.managed_ssh_native_installed.v1',
            'install_ref': installation.install_ref,
            'plan_ref': installation.plan_ref,
            'temporary_authority': 'retired',
        }
        if parsed != expected:
            raise _deny()
        return parsed


def install_after_enrollment(host, *, authorized_native_installer, units=None):
    """Single metadata-first protected installer ceremony after enrollment.

    The supplied already-authorized native installer receives only the
    separately signed metadata packet, then obtains the fresh proof packet
    through the fixed continuation. Never use a generic or runtime root.
    """
    from scripts.devcontainer import managed_ssh_metadata_readback as metadata_record
    from scripts.devcontainer.managed_ssh_combined_transition import CombinedOutcome
    from scripts.devcontainer.managed_ssh_metadata_host import MetadataHost

    try:
        installer = InstallerHost(host)
        if prepared_exists(host.directory, installer.issuer):
            # An interrupted activation needs a separately qualified reconcile;
            # no automatic enrollment or retry.
            raise _deny()
        metadata = MetadataHost(installer)
        prepared = metadata.prepare(allow_create=True)
        outcome = authorized_native_installer(installer, metadata, prepared)
        if (
            type(outcome) is not CombinedOutcome
            or not metadata.current(prepared)
            or not installer.same(outcome.observation)
            or not installer.role_health(outcome.installation.plan_ref, outcome.installation.identity_pins)
        ):
            raise _deny()
        proof_record = native_payload(
            installer.issuer, outcome.installation, outcome.native_result, now=datetime.now(UTC)
        )
        payload = metadata_record.native_payload(
            installer.issuer,
            installer.receipt,
            prepared.permit,
            outcome.installation,
            outcome.combined_result,
            now=datetime.now(UTC),
        )

        def before_activate(candidate):
            if candidate.install_ref != outcome.installation.install_ref or not metadata.current(prepared):
                raise _deny()
            metadata_record.persist(
                host.directory,
                installer.pin,
                installer.issuer,
                installer.receipt,
                prepared.permit,
                candidate,
                payload,
                now=datetime.now(UTC),
            )

        return installer.finish_prepared(
            outcome.observation,
            outcome.installation,
            outcome.bound,
            proof_record,
            units or UserUnits(host.permit.project),
            before_activate=before_activate,
        )
    except Exception:
        raise _deny() from None


def rebind_existing_after_issuer_upgrade(host, *, units=None):
    """Existing authorized installer upgrade hook, never a native root fallback."""
    stage = 'history-read'
    try:
        fd = _directory_fd(host.directory)
        try:
            names = os.listdir(fd)
            if len(names) > 4096:
                raise _deny()
            records = [
                name for name in names if re.fullmatch(r'managed-ssh-evidence-readback-[a-f0-9]{40}\.json', name)
            ]
            if not records:
                if any(
                    re.fullmatch(r'managed-ssh-evidence-(?:(?:readback|receipt|active)-)?[a-f0-9]{40}\.json', name)
                    for name in names
                ):
                    raise _deny()
                return None
            metadata_records = [
                name for name in names if re.fullmatch(r'managed-ssh-metadata-readback-[a-f0-9]{40}\.json', name)
            ]
        finally:
            os.close(fd)
        if not metadata_records:
            # The old proof-only service cannot meet the current runtime's
            # metadata prerequisite. Leave its custody intact; the separately
            # authorized combined transition will migrate it to a new source.
            raise _deny()
        stage = 'runtime-qualification'
        installer = InstallerHost(host)

        from scripts.devcontainer import managed_ssh_metadata_readback as metadata_record
        from scripts.devcontainer.managed_ssh_metadata_host import MetadataHost, PreparedMetadata

        stage = 'metadata-host'
        metadata = MetadataHost(installer)
        # Exact same-source recovery must reuse its immutable signed metadata
        # permit, not sign a replacement or require another past native source.
        if prepared_exists(host.directory, installer.issuer):
            stage = 'existing-preparation-readback'
            previous = read_prepared_installation(
                host.directory, installer.pin, installer.issuer, installer.receipt, now=datetime.now(UTC)
            )
            stage = 'metadata-bound-readback'
            current_permit = metadata_record.read_bound(
                host.directory, installer.pin, installer.issuer, installer.receipt, previous, now=datetime.now(UTC)
            )
            if current_permit is not None:
                stage = 'metadata-health'
                existing = PreparedMetadata(metadata.packet(), {}, current_permit)
                if not metadata.current(existing) or not metadata.health(current_permit.identity_pin):
                    raise _deny()
                stage = 'metadata-refresh'
                metadata.maybe_refresh(existing)

                def verify_existing(candidate):
                    if (
                        candidate != previous
                        or not metadata.current(existing)
                        or not metadata.health(current_permit.identity_pin)
                        or metadata_record.read_bound(
                            host.directory,
                            installer.pin,
                            installer.issuer,
                            installer.receipt,
                            candidate,
                            now=datetime.now(UTC),
                        )
                        != current_permit
                    ):
                        raise _deny()

                stage = 'proof-install'
                return installer.install(units=units or UserUnits(host.permit.project), before_activate=verify_existing)
            # A current-source proof preparation without its exact metadata
            # retirement cannot be silently reconciled from historical records.
            raise _deny()
        stage = 'metadata-prepare'
        prepared = metadata.prepare(allow_create=False)
        stage = 'metadata-native-origin'
        historical = metadata_record.find_native_origin(
            host.directory, installer.pin, installer.issuer, installer.receipt, prepared.permit, now=datetime.now(UTC)
        )
        if historical is None:
            raise _deny()
        stage = 'metadata-refresh'
        metadata.maybe_refresh(prepared)
        origin_raw, origin = historical

        def before_activate(candidate):
            if not metadata.current(prepared) or not metadata.health(prepared.permit.identity_pin):
                raise _deny()
            payload = metadata_record.rebound_payload(
                installer.issuer,
                installer.receipt,
                prepared.permit,
                candidate,
                origin_raw,
                origin,
                now=datetime.now(UTC),
            )
            metadata_record.persist(
                host.directory,
                installer.pin,
                installer.issuer,
                installer.receipt,
                prepared.permit,
                candidate,
                payload,
                now=datetime.now(UTC),
            )

        stage = 'proof-install'
        return installer.install(units=units or UserUnits(host.permit.project), before_activate=before_activate)

    except Exception as exc:
        raise ValueError('Managed SSH deployment refused at ' + _installer_refusal_stage(exc, stage)) from None


_INSTALLER_STAGES = frozenset(
    {
        'arguments',
        'host-qualification',
        'rebind',
        'native-transition',
        'history-read',
        'runtime-qualification',
        'receipt-read',
        'issuer-permit-read',
        'runtime-binding',
        'native-role-origin',
        'metadata-host',
        'existing-preparation-readback',
        'metadata-bound-readback',
        'metadata-health',
        'metadata-refresh',
        'metadata-prepare',
        'metadata-native-origin',
        'proof-install',
        'prepare',
        'metadata',
        'role-root',
        'role-custody',
        'role-health',
        'independent-permit',
        'receipt-binding',
        'native-role-reuse',
        'native-role-enrollment',
        'existing-unit',
        'finish-prepared',
        'retirement-readback',
        'bound-preparation',
        'unit-definition',
        'metadata-retirement',
        'unit-start',
        'activation',
    }
)


def _installer_refusal_stage(exc, default):
    # Never emit arbitrary exception text. Preserve only exact known stage labels.
    match = (
        re.fullmatch(r'Managed SSH deployment refused at ([a-z-]+)', str(exc)) if isinstance(exc, ValueError) else None
    )
    return match.group(1) if match and match.group(1) in _INSTALLER_STAGES else default


def main():
    stage = 'arguments'
    try:
        if sys.argv[1:] not in (['--transition'], ['--rebind'], ['--rebind-if-present']):
            raise _deny()
        if sys.argv[1:] == ['--transition'] and not all(
            stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)
        ):
            raise _deny()
        from scripts.devcontainer.managed_issuer_host_service import HostService

        stage = 'host-qualification'
        host = HostService()
        if sys.argv[1:] in (['--rebind'], ['--rebind-if-present']):
            # Fresh issuer-only installs may have no enrollment receipt yet.
            # The rebind helper checks for installed history before opening custody.
            stage = 'rebind'
            result = rebind_existing_after_issuer_upgrade(host, units=UserUnits(host.permit.project))
            if result is None:
                if sys.argv[1:] == ['--rebind']:
                    raise _deny()
                print('MANAGED_SSH_SOURCE_REBIND=NOT_INSTALLED; no native recovery or request.', flush=True)
                return 0
            print(
                'MANAGED_SSH_SOURCE_REBIND=PASS; existing role custody; no native recovery or execution.',
                flush=True,
            )
            return 0
        stage = 'native-transition'
        installer = InstallerHost(host)
        from scripts.devcontainer.managed_ssh_combined_transition import combined_native_transition
        from scripts.devcontainer.managed_ssh_metadata_plan import metadata_plan

        plan = metadata_plan(installer.issuer, installer.receipt, now=datetime.now(UTC))
        confirmation = 'INSTALL MANAGED SSH ' + plan.fingerprint
        print(
            'One-time Development installer transition; automatic metadata refresh, no host access or execution.',
            flush=True,
        )
        if input('Type ' + confirmation + ' to continue: ') != confirmation:
            raise _deny()

        def approved_combined(current, metadata, prepared):
            if metadata.plan != plan:
                raise _deny()
            return combined_native_transition(current, metadata, prepared)

        install_after_enrollment(
            installer.host, authorized_native_installer=approved_combined, units=UserUnits(installer.issuer.project)
        )
        print('MANAGED_SSH_INSTALLER_SERVICE=ACTIVE; no proof request, host access, grant or execution.', flush=True)
        return 0
    except Exception as exc:
        print(
            'MANAGED_SSH_INSTALLER_STAGE_REFUSED=' + _installer_refusal_stage(exc, stage), file=sys.stderr, flush=True
        )
        print(
            'MANAGED_SSH_INSTALLER_SERVICE=REFUSED; preserve target; no automatic retry.', file=sys.stderr, flush=True
        )
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
