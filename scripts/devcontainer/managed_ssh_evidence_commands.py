"""Standard-library exact isolated job command rendering only.

The protected host service must independently verify Docker project/network,
image source label, volumes, current permit and receipt before invoking.
No command is executed here or installed in active X300.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path


def _deny():
    return ValueError('Managed SSH evidence job command is unqualified.')


@dataclass(frozen=True, slots=True)
class ManagedSSHCommands:
    project: str
    image: str
    fingerprint: str
    receipt: Path

    def _qualify(self):
        if (
            re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', self.project) is None
            or re.fullmatch(r'sha256:[a-f0-9]{64}', self.image) is None
            or re.fullmatch(r'[a-f0-9]{64}', self.fingerprint) is None
            or not self.receipt.is_absolute()
            or re.fullmatch(r'local-ssh-enrollment-[a-f0-9-]{36}-[a-f0-9]{64}\.verified', self.receipt.name) is None
            or any(c in str(self.receipt) for c in (',', '\n', '\r', '"'))
            or self.receipt.resolve(strict=True) != self.receipt
        ):
            raise _deny()
        fd = os.open(self.receipt, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or not 0 < info.st_size <= 512
            ):
                raise _deny()
        finally:
            os.close(fd)

    def _state(self, item: str, target: str) -> str:
        return f'type=volume,source=kaori-dev-native-portable-state-v1,volume-nocopy,volume-subpath={self.project}/{item},target={target},readonly'

    def _base(self) -> list[str]:
        try:
            self._qualify()
        except Exception:
            raise _deny() from None
        return [
            'run',
            '--rm',
            '-i',
            '--pull',
            'never',
            '--user',
            '1000:1000',
            '--network',
            self.project + '_default',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--log-driver',
            'none',
            '--label',
            'com.docker.compose.service=managed-ssh-native-isolated',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
            '--mount',
            f'type=volume,source={self.project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
            '--mount',
            self._state('public-ca.crt', '/run/kaori/operator-ca.crt'),
            '--mount',
            f'type=bind,source={self.receipt},target=/run/kaori/ssh-evidence/{self.receipt.name},readonly',
            '--workdir',
            '/workspace/kaori',
            '--env',
            'APP_ENV=development',
            '--env',
            'PYTHONDONTWRITEBYTECODE=1',
            '--env',
            'FLASK_SKIP_DOTENV=1',
            '--env',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '--env',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
            '--entrypoint',
            'python',
        ]

    def role(self, purpose: str, *, operation: str = 'login', warm: bool = False) -> list[str]:
        if purpose not in ('sign', 'inspect') or operation not in ('login', 'retire'):
            raise _deny()
        args = self._base()
        if warm is True:
            args += ['--env', 'KAORI_MANAGED_SSH_PREWARM=1']
        if operation == 'login':
            args += [
                '--mount',
                self._state(
                    f'managed-ssh-roles/{self.fingerprint}/{purpose}/identity.pem',
                    '/run/kaori/managed-ssh-role/identity.pem',
                ),
            ]
        return args + [
            '--env',
            'KAORI_MANAGED_SSH_ROLE_JOB=1',
            self.image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_evidence_identity_job',
            operation,
            purpose,
        ]

    def producer(self, *, warm: bool = False) -> list[str]:
        """Only public receipt/pin/CA; both key identities stay in separate jobs."""
        args = self._base()
        if warm is True:
            args += ['--env', 'KAORI_MANAGED_SSH_PREWARM=1']
        return args + [
            '--env',
            'KAORI_MANAGED_SSH_PRODUCER_JOB=1',
            self.image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_evidence_producer_job',
        ]

    def public(self, operation: str, *, warm: bool = False) -> list[str]:
        """Networkless public-only qualifier or root append-only installer."""
        if operation not in ('qualify', 'install', 'status') or (warm is True and operation == 'status'):
            raise _deny()
        try:
            self._qualify()
        except Exception:
            raise _deny() from None
        volume = self.project + '-issuer-authority'
        args = [
            'run',
            '--rm',
            '-i',
            '--pull',
            'never',
            '--user',
            '1000:1000' if operation == 'qualify' else '0:0',
            '--network',
            'none',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--log-driver',
            'none',
            '--label',
            'com.docker.compose.service=managed-ssh-public-isolated',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
            '--mount',
            f'type=volume,source={volume},target=/run/kaori/issuer-authority,volume-nocopy,readonly',
        ]
        if operation == 'qualify':
            args += [
                '--mount',
                f'type=bind,source={self.receipt},target=/run/kaori/ssh-evidence/{self.receipt.name},readonly',
            ]
        else:
            args += ['--mount', f'type=volume,source={volume},target=/issuer-install,volume-nocopy']
        if warm is True:
            args += ['--env', 'KAORI_MANAGED_SSH_PREWARM=1']
        return args + [
            '--workdir',
            '/workspace/kaori',
            '--env',
            'APP_ENV=development',
            '--env',
            'PYTHONDONTWRITEBYTECODE=1',
            '--env',
            'FLASK_SKIP_DOTENV=1',
            '--env',
            'KAORI_MANAGED_SSH_PUBLIC_JOB=1',
            '--entrypoint',
            'python',
            self.image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_evidence_public_job',
            operation,
        ]

    def installer(self, operation: str, purpose: str | None = None) -> list[str]:
        """Exact networkless installer jobs: root subtree, scoped custody, or one-key health."""
        if operation not in ('root', 'prepare', 'prepare-reuse', 'health') or (
            purpose not in ('sign', 'inspect') if operation == 'health' else purpose is not None
        ):
            raise _deny()
        try:
            self._qualify()
        except Exception:
            raise _deny() from None
        volume = 'kaori-dev-native-portable-state-v1'
        target = '/run/kaori/managed-ssh-install'
        args = [
            'run',
            '--rm',
            '-i',
            '--pull',
            'never',
            '--user',
            '1000:1000',
            '--network',
            'none',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--log-driver',
            'none',
            '--label',
            'com.docker.compose.service=managed-ssh-installer-isolated',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
        ]
        if operation == 'root':
            args += [
                '--mount',
                f'type=volume,source={volume},volume-nocopy,volume-subpath={self.project},target={target}',
            ]
        elif operation in ('prepare', 'prepare-reuse'):
            args += [
                '--tmpfs',
                f'{target}:rw,noexec,nosuid,nodev,mode=0700,uid=1000,gid=1000',
                '--mount',
                f'type=volume,source={volume},volume-nocopy,volume-subpath={self.project}/managed-ssh-roles,target={target}/managed-ssh-roles'
                + (',readonly' if operation == 'prepare-reuse' else ''),
                '--mount',
                f'type=volume,source={self.project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
                '--mount',
                f'type=bind,source={self.receipt},target=/run/kaori/ssh-evidence/{self.receipt.name},readonly',
            ]
        else:
            args += [
                '--mount',
                self._state(
                    f'managed-ssh-roles/{self.fingerprint}/{purpose}/identity.pem',
                    '/run/kaori/managed-ssh-role/identity.pem',
                ),
            ]
        return (
            args
            + [
                '--workdir',
                '/workspace/kaori',
                '--env',
                'APP_ENV=development',
                '--env',
                'PYTHONDONTWRITEBYTECODE=1',
                '--env',
                'FLASK_SKIP_DOTENV=1',
                '--env',
                'KAORI_MANAGED_SSH_INSTALLER_JOB=1',
                '--entrypoint',
                'python',
                self.image,
                '-B',
                '-m',
                'scripts.devcontainer.managed_ssh_evidence_installer_job',
                operation,
            ]
            + ([purpose] if purpose else [])
        )
