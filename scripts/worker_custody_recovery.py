"""One-time local worker custody provisioning through existing native recovery.

Only public plan material and public root pins cross the recovery boundary.
The independently authenticated operator confirms the exact plan and uses
the existing quorum. Actual deployment roles and attachment remain separate.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    TECHNICAL_WITNESS_CUSTODY_PURPOSES,
)
from scripts import openbao_native_recovery as recovery
from scripts.devcontainer.provision_native_startup import (
    WorkerCustodyEnrollmentPlan,
    plan_runtime_authority_enrollment,
    plan_technical_witness_enrollment,
    plan_worker_custody_enrollment,
    provision_worker_custody,
)

BASE = Path('/run/kaori/worker-custody-provision')
INTAKE = BASE / 'intake.json'
OUTPUT = BASE / 'output'
SCHEMA = 'kaori.worker_custody.local_provision.v1'
RUNTIME_SCHEMA = 'kaori.runtime_authority.local_provision.v1'
TECHNICAL_SCHEMA = 'kaori.technical_witness.local_provision.v1'


def purposes(runtime: bool = False, technical: bool = False) -> tuple[str, ...]:
    require(type(runtime) is bool and type(technical) is bool and not (runtime and technical))
    return (
        TECHNICAL_WITNESS_CUSTODY_PURPOSES
        if technical
        else ('admission', 'transition')
        if runtime
        else ('review', 'measurement')
    )


def schema(runtime: bool = False, technical: bool = False) -> str:
    purposes(runtime, technical)
    return TECHNICAL_SCHEMA if technical else RUNTIME_SCHEMA if runtime else SCHEMA


def readback_schema(runtime: bool = False, technical: bool = False) -> str:
    return schema(runtime, technical).removesuffix('.v1') + '.readback.v1'


def exact_plan(project, cluster, keys, *, runtime=False, technical=False):
    required = purposes(runtime, technical)
    require(len(keys) == len(required) and all(isinstance(key, rsa.RSAPublicKey) for key in keys))
    if technical:
        return plan_technical_witness_enrollment(
            project=project, cluster_id=cluster, keys=dict(zip(required, keys, strict=True))
        )
    if runtime:
        return plan_runtime_authority_enrollment(
            project=project, cluster_id=cluster, admission_key=keys[0], transition_key=keys[1]
        )
    return plan_worker_custody_enrollment(
        project=project, cluster_id=cluster, review_key=keys[0], measurement_key=keys[1]
    )


MAX = 16384


def require(condition: bool) -> None:
    if not condition:
        raise ValueError('Exact worker custody deployment plan refused; preserve target.')


def canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


@dataclass(frozen=True, slots=True)
class RecoveryIntake:
    plan: WorkerCustodyEnrollmentPlan
    source: str
    image: str
    intake_sha256: str
    expires_at: datetime


def parse_intake(
    raw: bytes,
    *,
    project: str,
    cluster: str,
    source: str,
    image: str,
    now: datetime,
    runtime: bool = False,
    technical: bool = False,
) -> RecoveryIntake:
    try:
        require(type(raw) is bytes and 0 < len(raw) <= MAX and raw.isascii())
        packet = json.loads(raw)
        require(
            type(packet) is dict
            and canonical(packet) == raw
            and set(packet)
            == {
                'schema',
                'project',
                'cluster',
                'source',
                'image',
                'issued_at',
                'expires_at',
                'plan_fingerprint',
            }
            | {purpose + '_public_key' for purpose in purposes(runtime, technical)}
            and packet['schema'] == schema(runtime, technical)
            and (packet['project'], packet['cluster'], packet['source'], packet['image'])
            == (project, cluster, source, image)
            and re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is not None
            and re.fullmatch(r'[a-f0-9]{40}', source) is not None
            and re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None
        )
        require(all(type(value) is str for value in packet.values()))
        packet = cast(dict[str, str], packet)
        issued, expires = (datetime.fromisoformat(packet[name]) for name in ('issued_at', 'expires_at'))
        require(
            all(t.utcoffset() == timedelta(0) for t in (issued, expires, now))
            and issued <= now < expires <= issued + timedelta(minutes=15)
        )
        keys = [
            serialization.load_pem_public_key(packet[name].encode('ascii'))
            for name in (purpose + '_public_key' for purpose in purposes(runtime, technical))
        ]
        plan = exact_plan(project, cluster, keys, runtime=runtime, technical=technical)
        require(packet['plan_fingerprint'] == plan.fingerprint)
        return RecoveryIntake(plan, source, image, hashlib.sha256(raw).hexdigest(), expires)
    except (KeyError, TypeError, AttributeError, ValueError, RuntimeError):
        raise ValueError('Exact worker custody deployment plan refused; preserve target.') from None


def _read_intake() -> bytes:
    fd = os.open(INTAKE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1
            and 0 < info.st_size <= MAX
            and bool(os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY)
        )
        raw = stream.read(MAX + 1)
        require(len(raw) == info.st_size)
        return raw


@dataclass(slots=True)
class WorkerCustodyRecovery:
    intake: RecoveryIntake
    confirmed: bool = False
    pins: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    @property
    def cluster(self) -> str:
        return self.intake.plan.cluster_id

    def validate(self) -> RecoveryIntake:
        i = self.intake
        current = parse_intake(
            _read_intake(),
            project=i.plan.project,
            cluster=i.plan.cluster_id,
            source=i.source,
            image=i.image,
            now=datetime.now(UTC),
            runtime=i.plan.purposes[0].purpose == 'admission',
            technical=tuple(p.purpose for p in i.plan.purposes) == TECHNICAL_WITNESS_CUSTODY_PURPOSES,
        )
        require(self.confirmed is True and current == i)
        return current

    def enroll(self, transport: KV2HTTPTransport, temporary_root: str) -> None:
        self.validate()
        require(not self.pins)

        def authority_current(fingerprint: str) -> bool:
            return self.validate().plan.fingerprint == fingerprint

        self.pins = provision_worker_custody(
            transport=transport, root=temporary_root, plan=self.intake.plan, authority_current=authority_current
        )

    def write_handoff(self) -> None:
        # Caller invokes this only after scoped token and temporary root retirement.
        self.validate()
        require(
            set(self.pins) == {item.purpose for item in self.intake.plan.purposes}
            and len(set(self.pins.values())) == len(self.intake.plan.purposes)
            and all(re.fullmatch(r'[a-f0-9]{64}', value) for value in self.pins.values())
        )
        directory = os.open(OUTPUT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(directory)
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
            require(not os.listdir(directory))
            raw = canonical(
                {
                    'schema': readback_schema(
                        self.intake.plan.purposes[0].purpose == 'admission',
                        tuple(p.purpose for p in self.intake.plan.purposes) == TECHNICAL_WITNESS_CUSTODY_PURPOSES,
                    ),
                    'project': self.intake.plan.project,
                    'cluster': self.cluster,
                    'source': self.intake.source,
                    'image': self.intake.image,
                    'plan_fingerprint': self.intake.plan.fingerprint,
                    'intake_sha256': self.intake.intake_sha256,
                    'pins': self.pins,
                }
            )
            fd = os.open(
                'public-pins.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
            )
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(directory)
        finally:
            os.close(directory)


def render_intake(
    project: str, cluster: str, source: str, image: str, *, runtime: bool = False, technical: bool = False
) -> bytes:
    pems = []
    for purpose in purposes(runtime, technical):
        fd = os.open(BASE / (purpose + '.pub'), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_nlink == 1
                and 0 < info.st_size <= 4096
                and bool(os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY)
            )
            pems.append(stream.read(4097).decode('ascii'))
    keys = [serialization.load_pem_public_key(pem.encode('ascii')) for pem in pems]
    plan = exact_plan(project, cluster, keys, runtime=runtime, technical=technical)
    now = datetime.now(UTC)
    raw = canonical(
        {
            'schema': schema(runtime, technical),
            'project': project,
            'cluster': cluster,
            'source': source,
            'image': image,
            'issued_at': now.isoformat(),
            'expires_at': (now + timedelta(minutes=15)).isoformat(),
            **{purpose + '_public_key': pem for purpose, pem in zip(purposes(runtime, technical), pems, strict=True)},
            'plan_fingerprint': plan.fingerprint,
        }
    )
    parse_intake(
        raw, project=project, cluster=cluster, source=source, image=image, now=now, runtime=runtime, technical=technical
    )
    return raw


def main() -> None:
    try:
        if len(sys.argv) == 6 and sys.argv[1] in ('--plan', '--runtime-plan', '--technical-plan'):
            sys.stdout.buffer.write(
                render_intake(
                    *sys.argv[2:], runtime=sys.argv[1] == '--runtime-plan', technical=sys.argv[1] == '--technical-plan'
                )
            )
            return
        runtime = len(sys.argv) == 6 and sys.argv[1] == '--runtime-provision'
        technical = len(sys.argv) == 6 and sys.argv[1] == '--technical-provision'
        if runtime or technical:
            del sys.argv[1]
        require(len(sys.argv) == 5 and sys.stdin.isatty() and sys.stdout.isatty() and os.geteuid() == 1000)
        project, cluster, source, image = sys.argv[1:]
        require(
            os.getenv('APP_ENV') == 'development'
            and os.getenv('KAORI_LOCAL_RECOVERY_TARGET') == project
            and os.getenv('KAORI_LOCAL_WORKER_CUSTODY_RECOVERY') == '1'
            and not os.getenv('KAORI_SERVER_NATIVE_TARGET')
            and os.getenv(OpenBaoClient.allowed_origins_env) == 'https://secret-store:8200'
            and os.getenv(OpenBaoClient.ca_bundle_env) == '/run/kaori/operator-ca.crt'
            and not any(
                os.getenv(key)
                for key in (
                    'BAO_TOKEN',
                    'VAULT_TOKEN',
                    'DATABASE_URL',
                    'KAORI_DB_MIGRATION_URL',
                    'BAO_PG_CONNECTION_URL',
                    'ADMIN_PASSWORD',
                    'REDIS_PASSWORD',
                )
            )
        )
        intake = parse_intake(
            _read_intake(),
            project=project,
            cluster=cluster,
            source=source,
            image=image,
            now=datetime.now(UTC),
            runtime=runtime,
            technical=technical,
        )
        recovery.confirm_recovery_input(
            project, 'Confirm the exact Development instance for worker custody deployment.'
        )
        recovery.confirm_recovery_input(
            'PROVISION-TECHNICAL-WITNESS'
            if technical
            else 'PROVISION-RUNTIME-AUTHORITY'
            if runtime
            else 'PROVISION-WORKER-CUSTODY',
            f'Provision {len(intake.plan.purposes)} exact nonexportable purpose keys and workload policies only. Plan {intake.plan.fingerprint}. No signing, grant, host access or execution.',
        )
        worker = WorkerCustodyRecovery(intake, confirmed=True)
        worker.validate()
        shares = recovery.collect_recovery_shares(recovery.hidden)
        transport = KV2HTTPTransport(
            endpoint='https://secret-store:8200',
            policy=KV2TransportPolicy(
                provider_label=OpenBaoClient.provider_label,
                allowed_origins_env=OpenBaoClient.allowed_origins_env,
                ca_bundle_env=OpenBaoClient.ca_bundle_env,
            ),
        )
        password = recovery.hidden('OpenBao recovery operator password (not KAORI login or signer passphrase): ')
        token = recovery.operator_login(transport, password)
        del password
        try:
            recovery.verify_operator_boundary(transport, token)
            recovery.prove_quorum(
                transport,
                cluster,
                token,
                recovery.hidden,
                verify_identity=True,
                prepared_shares=shares,
                worker_custody=worker,
            )
        finally:
            recovery.revoke(transport, token)
            del shares, token
        worker.write_handoff()
        print(
            (
                'NATIVE_TECHNICAL_WITNESS_PROVISION'
                if technical
                else 'NATIVE_RUNTIME_AUTHORITY_PROVISION'
                if runtime
                else 'NATIVE_WORKER_CUSTODY_PROVISION'
            )
            + '=PASS; temporary recovery authority retired; public pins only.'
        )
    except (Exception, KeyboardInterrupt):
        raise SystemExit(
            'ABORT: worker custody provisioning incomplete. Preserve target and independent custody. No automatic retry.'
        ) from None


if __name__ == '__main__':
    main()
