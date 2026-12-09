"""Create-only successor custody candidate (#5605), no live integration.

The independently admitted operator owns lifecycle writer exclusion, the
private root, native issuance and verification adapters and explicit approval.
No CLI, scheduler, provider credentials in ENV, cutover or retirement here.
A retained pending directory blocks a blind retry, including after a crash.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    RuntimeExpiryObservation,
    _printable,
    expiry_state,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import (
    ConsumerExpiry,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import (
    plan_development_rotation,
)


@dataclass(frozen=True, slots=True, repr=False)
class IssuedDelivery:
    secret_id: str
    accessor: str


@dataclass(frozen=True, slots=True)
class StagedGeneration:
    scope: str
    generation_ref: str
    consumers: tuple[str, ...]


def _deny() -> ValueError:
    return ValueError('Successor generation staging unqualified; preserve pending custody for operator reconciliation.')


def _private_directory(fd: int) -> None:
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.geteuid():
        raise _deny()


def _create(fd: int, name: str, data: bytes) -> None:
    """Publish complete content without replacing any existing entry."""
    temporary = '.write-' + secrets.token_hex(16)
    output = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(output, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    os.unlink(temporary, dir_fd=fd)
    os.fsync(fd)


def _json(fd: int, name: str, data: Mapping[str, object]) -> None:
    _create(fd, name, (json.dumps(data, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii'))


@dataclass(frozen=True, slots=True, repr=False)
class SuccessorStagingEvidence:
    """Exact predecessor observations and accessors, not issuance authority."""

    expected: Mapping[str, str]
    prior: tuple[ConsumerExpiry, ...]
    prior_accessors: Mapping[str, str]
    execution_budget: timedelta


def stage_file_successors(
    *,
    root: Path,
    scope: str,
    cluster_id: str,
    evidence: SuccessorStagingEvidence,
    issue: Callable[[str, str], IssuedDelivery],
    verify: Callable[[str, str, IssuedDelivery], RuntimeExpiryObservation],
) -> StagedGeneration:
    """Stage one scope of file-delivered replacements; never activate them.

    Call only within an independently approved disposable operator boundary.
    The issue adapter MUST make at most one native request and correlate its
    native audit/metadata with the supplied non-secret reference. The verify
    adapter MUST independently bind exact role, cluster, SecretID and accessor.
    Their admission is not established by calling this helper. A pending scope
    is never resumed/reissued automatically. Registration requires its own
    encrypted DB transaction and is deliberately excluded.
    """
    try:
        if scope not in ('report', 'archive', 'ldap-1') or not root.is_absolute():
            raise _deny()
        refs = dict(evidence.expected)
        accessors = dict(evidence.prior_accessors)
        plan = plan_development_rotation(
            evidence.prior,
            scope=scope,
            cluster_id=cluster_id,
            expected=refs,
            now=datetime.now(UTC),
            execution_budget=evidence.execution_budget,
        )
        if (
            plan.mode != 'overlap_candidate'
            or set(accessors) != set(plan.consumers)
            or any(not _printable(value) for value in accessors.values())
            or len(set(accessors.values())) != len(accessors)
        ):
            raise _deny()
        generation = secrets.token_hex(32)
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _private_directory(root_fd)
            # Fixed pending slot: a concurrent or interrupted attempt cannot
            # silently start another issuance batch for this scope.
            name = scope + '.pending'
            os.mkdir(name, mode=0o700, dir_fd=root_fd)
            os.fsync(root_fd)
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            try:
                _private_directory(fd)
                new_refs = {consumer: secrets.token_hex(32) for consumer in plan.consumers}
                _json(
                    fd,
                    'intent.json',
                    {
                        'scope': scope,
                        'cluster_id': cluster_id,
                        'generation_ref': generation,
                        'prior_refs': refs,
                        'successor_refs': new_refs,
                        'consumers': list(plan.consumers),
                    },
                )
                used_accessors = list(accessors.values())
                issued_values: list[str] = []
                receipts = []
                for consumer in plan.consumers:
                    ref = new_refs[consumer]
                    _json(fd, consumer + '.requested.json', {'consumer': consumer, 'delivery_ref': ref})
                    delivered = issue(consumer, ref)
                    if (
                        not _printable(delivered.secret_id)
                        or not _printable(delivered.accessor)
                        or any(hmac.compare_digest(delivered.accessor, other) for other in used_accessors)
                        or any(hmac.compare_digest(delivered.secret_id, other) for other in issued_values)
                    ):
                        raise _deny()
                    # Keep recovery custody before native verification. A crash
                    # between request and response remains ambiguous, never retry.
                    _json(
                        fd,
                        consumer + '.private.json',
                        {
                            'consumer': consumer,
                            'delivery_ref': ref,
                            'accessor': delivered.accessor,
                        },
                    )
                    _create(fd, consumer + '.secret-id', (delivered.secret_id + '\n').encode('ascii'))
                    observation = verify(consumer, ref, delivered)
                    now = datetime.now(UTC)
                    if expiry_state(
                        observation, scope=scope, cluster_id=cluster_id, delivery_ref=ref, now=now
                    ) != 'healthy' or observation.expires_at - now < timedelta(hours=23):
                        raise _deny()
                    receipt = {
                        'consumer': consumer,
                        'delivery_ref': ref,
                        'accessor': delivered.accessor,
                        'observed_at': observation.observed_at.isoformat(),
                        'expires_at': observation.expires_at.isoformat(),
                    }
                    _json(fd, consumer + '.verified.json', receipt)
                    receipts.append(receipt)
                    used_accessors.append(delivered.accessor)
                    issued_values.append(delivered.secret_id)
                # This marker denotes staged material only, not cutover/acceptance.
                _json(
                    fd,
                    'staged.json',
                    {
                        'scope': scope,
                        'cluster_id': cluster_id,
                        'generation_ref': generation,
                        'consumers': receipts,
                    },
                )
                return StagedGeneration(scope, generation, plan.consumers)
            finally:
                os.close(fd)
        finally:
            os.close(root_fd)
    except Exception:
        # No error text, native response, paths, token or accessor exported.
        raise _deny() from None


@dataclass(frozen=True, slots=True)
class CycleResult:
    scope: str
    state: str


def _exists(fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _open_root(root: Path, cluster_id: str) -> int:
    if not root.is_absolute() or root.resolve(strict=True) != root or str(UUID(cluster_id)) != cluster_id:
        raise _deny()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    validated = False
    try:
        _private_directory(fd)
        validated = True
        return fd
    finally:
        if not validated:
            os.close(fd)
