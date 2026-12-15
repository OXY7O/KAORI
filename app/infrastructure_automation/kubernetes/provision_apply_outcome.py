"""Qualify a pinned Runner's terminal recap without preserving raw playbook output.

This is an internal, process-local boundary, not launch admission, remote
cessation, Kubernetes API evidence, or cluster registration.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, TypeGuard

_NAME = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')


@dataclass(frozen=True, slots=True)
class ProvisionApplyRecap:
    completed_hosts: int
    cluster_verified: Literal[False] = field(default=False, init=False)
    remote_cessation_verified: Literal[False] = field(default=False, init=False)


class ProvisionApplyOutcomeStream:
    """Reduce only the final stats event, in the dedicated Runner process."""

    __slots__ = ('_closed', '_qualified', '_seen', '_targets')

    def __init__(self, requested_hosts: tuple[str, ...]) -> None:
        if (
            type(requested_hosts) is not tuple
            or len(requested_hosts) != 3
            or any(type(name) is not str or not _NAME.fullmatch(name) for name in requested_hosts)
            or len(set(requested_hosts)) != 3
        ):
            raise ValueError('Kubespray recap target scope is unqualified')
        self._targets = frozenset(requested_hosts)
        self._seen = False
        self._qualified = False
        self._closed = False

    def _count_map(self, value: object) -> TypeGuard[dict[str, int]]:
        return (
            type(value) is dict
            and len(value) <= len(self._targets)
            and all(type(host) is str and host in self._targets for host in value)
            and all(type(count) is int and 0 <= count <= 100_000 for count in value.values())
        )

    def _qualify(self, value: object) -> bool:
        if type(value) is not dict:
            return False
        processed, ok, changed, failures, dark = (
            value.get(name) for name in ('processed', 'ok', 'changed', 'failures', 'dark')
        )
        if not (
            self._count_map(processed)
            and self._count_map(ok)
            and self._count_map(changed)
            and self._count_map(failures)
            and self._count_map(dark)
        ):
            return False
        if set(processed) != self._targets or any(count != 1 for count in processed.values()):
            return False
        if set(ok) != self._targets or not all(ok.values()):
            return False
        if any(failures.values()) or any(dark.values()):
            return False
        return all(count <= ok[host] for host, count in changed.items())

    def event_handler(self, event: object) -> bool:
        """Always return False so Runner never persists these events."""
        if self._closed or type(event) is not dict or event.get('event') != 'playbook_on_stats':
            return False
        self._qualified = not self._seen and self._qualify(event.get('event_data'))
        self._seen = True
        return False

    def finish(self, *, status: object, rc: object) -> ProvisionApplyRecap | None:
        if self._closed:
            return None
        self._closed = True
        if self._qualified and type(status) is str and status == 'successful' and type(rc) is int and rc == 0:
            return ProvisionApplyRecap(completed_hosts=len(self._targets))
        return None
