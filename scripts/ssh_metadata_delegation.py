"""One-record metadata handoff for an already verified local SSH enrollment."""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app.commands.openbao import _read_local_enrollment_receipt
from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import (
    EnrolledSSHVersion,
    enrolled_metadata_policy,
    qualify_enrolled_metadata_identity,
    retire_enrolled_metadata_identity,
)

BASE = Path('/run/kaori/ssh-metadata')
TTL = '120s'


def _deny() -> SecretProviderError:
    return SecretProviderError('Exact SSH metadata delegation could not be verified.')


def _check_record(transport, token: str, expected: EnrolledSSHVersion) -> None:
    status, reply = transport._request(
        '/v1/kaori-automation/metadata/ssh-enrollment/' + expected.record_id, token=token
    )
    try:
        body = reply['data']
        version = body['versions']['1']
        if (
            status != 200 or body['current_version'] != 1 or set(body['versions']) != {'1'}
            or version['destroyed'] is not False or version['deletion_time']
            or datetime.fromisoformat(version['created_time']) != expected.created_at
        ):
            raise _deny()
    except (KeyError, TypeError, ValueError):
        raise _deny() from None


@dataclass(slots=True)
class MetadataDelegation:
    expected: EnrolledSSHVersion
    token: str | None = field(default=None, init=False, repr=False)

    def enroll(self, transport, root: str) -> None:
        if self.token is not None:
            raise _deny()
        _check_record(transport, root, self.expected)
        name, policy = enrolled_metadata_policy()
        path = '/v1/sys/policies/acl/' + name
        code, observed = transport._request(path, token=root)
        if code == 404:
            code, _ = transport._request(path, token=root, method='PUT', payload={'policy': policy})
            if code != 204:
                raise _deny()
        elif code != 200 or observed.get('data', {}).get('policy', '').strip() != policy.strip():
            raise _deny()
        code, response = transport._request(
            '/v1/auth/token/create-orphan', token=root, method='POST',
            payload={'policies': [name], 'no_default_policy': True, 'ttl': TTL,
                     'explicit_max_ttl': TTL, 'renewable': False, 'type': 'service'},
        )
        token = response.get('auth', {}).get('client_token')
        if code != 200 or not isinstance(token, str) or not re.fullmatch(r'[!-~]{1,4096}', token):
            raise _deny()
        try:
            qualify_enrolled_metadata_identity(transport, token)
            _check_record(transport, token, self.expected)
        except Exception:
            retire_enrolled_metadata_identity(transport, token)
            raise
        self.token = token

    def write_handoff(self) -> None:
        token = self.token
        if token is None:
            raise _deny()
        path = BASE / 'token'
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, 'wb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode) or info.st_uid != 1000 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != 0
            ):
                raise _deny()
            stream.write((token + '\n').encode('ascii'))
            stream.flush()
            os.fsync(fd)
        self.token = None


def from_verified_receipt(cluster: str, filename: str) -> MetadataDelegation:
    if not re.fullmatch(r'local-ssh-enrollment-[a-f0-9-]{36}-[a-f0-9]{64}\.verified', filename):
        raise _deny()
    path = BASE / filename
    if not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise _deny()
    expected = _read_local_enrollment_receipt(path)
    if expected.cluster_id != cluster:
        raise _deny()
    return MetadataDelegation(expected)
