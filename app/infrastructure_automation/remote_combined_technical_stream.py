"""Single-use strict three-task stream for the disabled combined source.

All observations belong to one serial Runner recap. This parser neither
launches a worker nor grants authority, resolves independent evidence, or
writes a canonical preflight result.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.infrastructure_automation.remote_preflight_facts import (
    RemoteFactsTarget,
    RemoteLinuxFacts,
    _observe_setup,
    _qualified_targets,
)
from app.infrastructure_automation.remote_technical_observations import (
    normalize_technical_observations,
    normalize_technical_prerequisites,
)
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalHost, _freeze
from app.infrastructure_automation.source import AutomationPilotDenied


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Combined technical observation stream is incomplete or unqualified')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedTechnicalHost:
    facts: RemoteLinuxFacts
    technical: RemoteTechnicalHost


@dataclass(frozen=True, slots=True, repr=False)
class CombinedTechnicalReview:
    hosts: tuple[CombinedTechnicalHost, ...]
    full_preflight_verified: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


class RemoteCombinedTechnicalStream:
    def __init__(self, targets: tuple[RemoteFactsTarget, ...]) -> None:
        self._expected = _qualified_targets(targets)
        self._facts: dict[str, RemoteLinuxFacts] = {}
        self._observed: dict[str, CombinedTechnicalHost] = {}
        self._active: str | None = None
        self._first: dict | None = None
        self._count = 0
        self._recap = False
        self._denied = False
        self._finished = False

    def _reject(self) -> None:
        self._denied = True
        self._facts.clear()
        self._observed.clear()
        self._active = None
        self._first = None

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
            or data['host'] in self._observed
            or (self._active is not None and self._active != data['host'])
        ):
            raise _deny()
        return data['host']

    def _success(self, event: dict) -> None:
        data = event.get('event_data')
        alias = self._alias(data)
        action = data.get('task_action')
        if self._active is None:
            if action not in ('ansible.builtin.setup', 'setup'):
                raise _deny()
            _observe_setup(event, self._expected, self._facts)
            self._active = alias
            return
        if self._first is None:
            if action != 'kaori_technical_observations':
                raise _deny()
            first = normalize_technical_observations(data.get('res'))
            if first['effective_uid'] != self._facts[alias].effective_user_id:
                raise _deny()
            self._first = first
            return
        if action != 'kaori_technical_prerequisites':
            raise _deny()
        target = self._expected[alias]
        first = self._first
        technical = RemoteTechnicalHost(
            target.asset_id,
            target.role,
            _freeze({'asset_id': target.asset_id, 'interfaces': first['interfaces'], 'routes': first['routes']}),
            _freeze(first['clock']),
            first['effective_uid'],
            _freeze(normalize_technical_prerequisites(data.get('res'))),
        )
        self._observed[alias] = CombinedTechnicalHost(self._facts.pop(alias), technical)
        self._active = None
        self._first = None

    def _stats(self, data: object) -> None:
        if (
            self._recap
            or self._active is not None
            or self._first is not None
            or self._facts
            or set(self._observed) != set(self._expected)
            or not isinstance(data, dict)
            or not isinstance(data.get('changed'), dict)
            or not isinstance(data.get('ok'), dict)
        ):
            raise _deny()
        ok = data['ok']
        if set(ok) != set(self._expected) or any(type(value) is not int or value != 3 for value in ok.values()):
            raise _deny()
        for name in ('changed', 'failures', 'dark', 'unreachable', 'skipped', 'rescued', 'ignored'):
            counts = data.get(name, {})
            if (
                not isinstance(counts, dict)
                or set(counts) - set(self._expected)
                or any(type(value) is not int or value != 0 for value in counts.values())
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
                self._success(event)
            elif kind == 'runner_on_start':
                self._alias(event.get('event_data'))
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

    def finish(self, *, status: object, rc: object) -> CombinedTechnicalReview:
        if (
            self._finished
            or self._denied
            or not self._recap
            or self._active is not None
            or self._facts
            or self._first is not None
            or status != 'successful'
            or type(rc) is not int
            or rc != 0
            or set(self._observed) != set(self._expected)
        ):
            self._reject()
            raise _deny()
        self._finished = True
        result = CombinedTechnicalReview(tuple(self._observed[alias] for alias in sorted(self._observed)))
        self._observed.clear()
        return result
