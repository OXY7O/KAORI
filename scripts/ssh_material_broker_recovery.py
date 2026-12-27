"""Private, provider-only broker deployment ceremony; DB plan remains isolated."""

from __future__ import annotations

import os
import secrets
import socket
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic

from cryptography.hazmat.primitives.asymmetric import rsa

from app.bootstrap.ssh_material_broker import install_material_broker, reconcile_material_broker_install
from app.bootstrap.ssh_material_broker_preparation import MaterialBrokerInstallIntent
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.secrets_pki.native_credential_reader import NativeCredentialSelection
from scripts import openbao_native_recovery as recovery
from scripts.devcontainer.broker_plan_limits import PLAN_SOCKET_TIMEOUT, has_broker_budget
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment
from scripts.devcontainer.worker_broker_plan_transport import MAX, decode_plan, public_key
from scripts.devcontainer.worker_ledger_transport import _DB, _KEY, _context

SOCKET = '/run/kaori/broker-exchange/plan.sock'


def request_current(p: PrincipalAppointment, key: rsa.RSAPublicKey):
    nonce = secrets.token_hex(32)
    deadline = monotonic() + PLAN_SOCKET_TIMEOUT
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(PLAN_SOCKET_TIMEOUT)
        client.connect(SOCKET)
        client.sendall(nonce.encode('ascii'))
        client.shutdown(socket.SHUT_WR)
        out = bytearray()
        while len(out) <= MAX:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError('Protected broker plan read timed out')
            client.settimeout(remaining)
            block = client.recv(min(4096, MAX + 1 - len(out)))
            if not block:
                break
            out.extend(block)
    return decode_plan(bytes(out), p, nonce, key, now=datetime.now(UTC))


@dataclass(slots=True, repr=False)
class BrokerRecovery:
    appointment: PrincipalAppointment
    key: rsa.RSAPublicKey
    prepared: tuple[NativeCredentialSelection, MaterialBrokerInstallIntent]
    confirmed: bool = False
    reconcile: bool = False
    installed: bool = field(default=False, init=False)

    @property
    def cluster(self) -> str:
        return self.appointment.cluster

    def validate(self):
        if (
            not self.confirmed
            or datetime.now(UTC) >= self.prepared[1].expires_at
            or request_current(self.appointment, self.key) != self.prepared
        ):
            raise ValueError('Current exact broker decision refused.')
        return self.prepared

    def enroll(self, transport: KV2HTTPTransport, temporary_root: str) -> None:
        print('BROKER_NATIVE_STAGE=exact-install-readback', flush=True)
        self.validate()
        if self.installed:
            raise ValueError
        selected, intent = self.prepared

        def current(fingerprint: str) -> bool:
            return fingerprint == intent.install_fingerprint and self.validate() == self.prepared

        if self.reconcile:
            state = reconcile_material_broker_install(
                selected,
                project=self.appointment.project,
                public_key=self.key,
                transport=transport,
                bootstrap_root=temporary_root,
                authority_current=current,
            )
            print(f'BROKER_NATIVE_RECONCILIATION={state.upper()}', flush=True)
            if state == 'complete':
                self.installed = True
                return
            if state != 'absent':
                raise ValueError
        install_material_broker(
            selected,
            project=self.appointment.project,
            public_key=self.key,
            transport=transport,
            bootstrap_root=temporary_root,
            authority_current=current,
        )
        self.installed = True


def main():
    reconcile = len(sys.argv) == 7 and sys.argv[-1] == '--reconcile'
    if (
        len(sys.argv) != (7 if reconcile else 6)
        or os.geteuid() != 1000
        or not all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr))
    ):
        raise ValueError
    project, cluster, source, image, connection = sys.argv[1:6]
    if (
        os.getenv('APP_ENV') != 'development'
        or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != project
        or os.getenv('KAORI_LOCAL_BROKER_RECOVERY') != '1'
        or os.getenv('KAORI_SERVER_NATIVE_TARGET')
        or os.getenv(OpenBaoClient.allowed_origins_env) != 'https://secret-store:8200'
        or os.getenv(OpenBaoClient.ca_bundle_env) != '/run/kaori/operator-ca.crt'
        or _DB.exists()
        or _KEY.exists()
        or os.path.exists('/var/run/docker.sock')
        or os.path.exists('/run/kaori/ssh-material-broker/identity.pem')
        or any(
            os.getenv(k)
            for k in (
                'BAO_TOKEN',
                'VAULT_TOKEN',
                'DATABASE_URL',
                'KAORI_DB_MIGRATION_URL',
                'BAO_PG_CONNECTION_URL',
                'ADMIN_PASSWORD',
                'REDIS_PASSWORD',
            )
        )
    ):
        raise ValueError
    print('BROKER_NATIVE_STAGE=public-context', flush=True)
    p, _ = _context(project, cluster, source, image, int(connection))
    key = public_key()
    print('BROKER_NATIVE_STAGE=initial-plan-read', flush=True)
    prepared = request_current(p, key)
    if prepared is None:
        raise ValueError
    intent = prepared[1]
    recovery.confirm_recovery_input(project, 'Confirm the exact Development instance for broker deployment.')
    recovery.confirm_recovery_input(
        'RECONCILE-SSH-MATERIAL-BROKER' if reconcile else 'PROVISION-SSH-MATERIAL-BROKER',
        (
            f'Classify exact broker metadata; continue initial installation only if entirely absent. '
            f'Complete may finalize the existing public pin; partial is refused. Plan {intent.install_fingerprint}. '
            'No signing, material read, grant, host access or execution.'
        )
        if reconcile
        else f'Install one initial exact version broker policy and public workload identity. Plan {intent.install_fingerprint}. No signing, material read, grant, host access or execution.',
    )
    broker = BrokerRecovery(p, key, prepared, confirmed=True, reconcile=reconcile)
    print('BROKER_NATIVE_STAGE=confirmed-plan-read', flush=True)
    broker.validate()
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
        print('BROKER_NATIVE_STAGE=operator-boundary', flush=True)
        recovery.verify_operator_boundary(transport, token)
        print('BROKER_NATIVE_STAGE=pre-quorum-plan-and-recovery', flush=True)
        if not has_broker_budget(intent.expires_at, now=datetime.now(UTC), stage='pre-quorum'):
            print('BROKER_NATIVE_STAGE=insufficient-review-window; no root generation', flush=True)
            raise ValueError('Current review window too short for native installation.')
        recovery.prove_quorum(
            transport,
            cluster,
            token,
            recovery.hidden,
            verify_identity=True,
            prepared_shares=shares,
            worker_custody=broker,
        )
    finally:
        recovery.revoke(transport, token)
        del token, shares
    if not broker.installed:
        raise ValueError
    print(
        'NATIVE_SSH_MATERIAL_BROKER_INSTALL=PASS; temporary recovery authority retired; no material access.', flush=True
    )


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt):
        raise SystemExit(
            'ABORT: broker installation incomplete; preserve target and custody. No automatic retry.'
        ) from None
