"""Single-use exact two-task technical observation stream candidate (#4800).

No Runner launch, source pin, job commit, credential use or execution permit.
Like facts v1, callback False requests suppression of raw event artifacts;
authenticated native custody and cancellation require later qualification.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_technical_observations import (
    normalize_technical_observations,
    normalize_technical_prerequisites,
)
from app.infrastructure_automation.source import AutomationPilotDenied

_FIRST = 'kaori_technical_observations'
_SECOND = 'kaori_technical_prerequisites'


def _freeze(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Technical observation stream is incomplete or unqualified')


@dataclass(frozen=True, slots=True, repr=False)
class RemoteTechnicalHost:
    asset_id: str
    role: str
    _network_json: bytes
    _clock_json: bytes
    effective_uid: int
    _prerequisites_json: bytes

    @property
    def network(self) -> dict[str, Any]:
        return json.loads(self._network_json)

    @property
    def clock(self) -> dict[str, Any]:
        return json.loads(self._clock_json)

    @property
    def prerequisites(self) -> dict[str, Any]:
        return json.loads(self._prerequisites_json)


@dataclass(frozen=True, slots=True, repr=False)
class RemoteTechnicalReview:
    hosts: tuple[RemoteTechnicalHost, ...]
    full_preflight_verified: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


class RemoteTechnicalStream:
    def __init__(self, targets: tuple[RemoteFactsTarget, ...]) -> None:
        self._expected = _qualified_targets(targets)
        self._observed: dict[str, RemoteTechnicalHost] = {}
        self._pending: tuple[str, dict[str, Any]] | None = None
        self._count = 0
        self._recap = False
        self._denied = False
        self._finished = False

    def _reject(self) -> None:
        self._denied = True
        self._pending = None
        self._observed.clear()

    def request_cancel(self) -> None:
        self._reject()

    def cancel_callback(self) -> bool:
        return self._denied

    def _alias(self, data: object) -> str:
        if (
            self._recap
            or not isinstance(data, dict)
            or not isinstance(data.get('host'), str)
            or data['host'] not in self._expected
        ):
            raise _deny()
        return data['host']

    def _success(self, data: object) -> None:
        alias = self._alias(data)
        if alias in self._observed:
            raise _deny()
        action = data.get('task_action')
        if self._pending is None:
            if action != _FIRST:
                raise _deny()
            self._pending = (alias, normalize_technical_observations(data.get('res')))
            return
        if alias != self._pending[0] or action != _SECOND:
            raise _deny()
        first = self._pending[1]
        target = self._expected[alias]
        self._observed[alias] = RemoteTechnicalHost(
            target.asset_id,
            target.role,
            _freeze({'asset_id': target.asset_id, 'interfaces': first['interfaces'], 'routes': first['routes']}),
            _freeze(first['clock']),
            first['effective_uid'],
            _freeze(normalize_technical_prerequisites(data.get('res'))),
        )
        self._pending = None

    def _stats(self, data: object) -> None:
        if self._recap or self._pending is not None or set(self._observed) != set(self._expected):
            raise _deny()
        if not isinstance(data, dict) or not isinstance(data.get('ok'), dict):
            raise _deny()
        ok = data['ok']
        if set(ok) != set(self._expected) or any(type(value) is not int or value != 2 for value in ok.values()):
            raise _deny()
        for name in ('changed', 'failures', 'dark', 'unreachable', 'skipped', 'rescued', 'ignored'):
            counts = data.get(name, {})
            if (
                not isinstance(counts, dict)
                or set(counts) - set(self._expected)
                or any(type(count) is not int or count != 0 for count in counts.values())
            ):
                raise _deny()
        self._recap = True

    def event_handler(self, event: object) -> bool:
        if self._denied or self._finished:
            self._reject()
            return False
        self._count += 1
        try:
            if self._count > 256 or not isinstance(event, dict):
                raise _deny()
            kind = event.get('event')
            if not isinstance(kind, str) or not 1 <= len(kind) <= 128:
                raise _deny()
            if kind == 'runner_on_ok':
                self._success(event.get('event_data'))
            elif kind == 'runner_on_start':
                alias = self._alias(event.get('event_data'))
                if alias in self._observed or (self._pending is not None and self._pending[0] != alias):
                    raise _deny()
            elif kind == 'playbook_on_stats':
                self._stats(event.get('event_data'))
            elif kind.startswith(('runner_', 'playbook_on_no_hosts')) or kind in (
                'error',
                'playbook_on_include',
                'playbook_on_handler_task_start',
            ):
                raise _deny()
        except (AutomationPilotDenied, TypeError, ValueError, KeyError, AttributeError):
            self._reject()
        return False

    def finish(self, *, status: object, rc: object) -> RemoteTechnicalReview:
        if (
            self._finished
            or self._denied
            or not self._recap
            or self._pending is not None
            or status != 'successful'
            or type(rc) is not int
            or rc != 0
            or set(self._observed) != set(self._expected)
        ):
            self._reject()
            raise _deny()
        self._finished = True
        result = RemoteTechnicalReview(tuple(self._observed[alias] for alias in sorted(self._observed)))
        self._observed.clear()
        return result
