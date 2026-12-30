"""Failure-only private pipe diagnostics; never an input to authorization.

Values are source-owned constants, not exception strings, response bodies,
identifiers, paths or credentials. A valid diagnostic ALWAYS refuses the
current operation, just as an invalid or absent diagnostic would.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

SCHEMA = 'kaori.local.managed_ssh_job.refused.v1'
_PRODUCER = frozenset(
    (
        'entry',
        'packet-frame',
        'packet-receipt',
        'packet-intake',
        'packet-pin',
        'packet-permit',
        'packet-binding',
        'transport',
        'attempt',
        'plan',
        'attempt-current',
        'workspace-current',
        'role-parent',
        'native-cluster',
        'parent-policy',
        'child-ttl',
        'child-issue',
        'child-readback',
        'transit-prepare',
        'transit-current',
        'transit-cluster',
        'transit-sign-identity',
        'transit-sign-capabilities',
        'transit-key',
        'transit-inspect-identity',
        'transit-metadata',
        'transit-data',
        'transit-sign',
        'transit-readback',
        'transit-payload',
        'parent-retirement',
        'result-frame',
    )
)
_WORKSPACE = frozenset(
    (
        'entry',
        'packet-frame',
        'selection',
        'packet-receipt',
        'packet-intake',
        'packet-pin',
        'packet-permit',
        'packet-binding',
        'selection-match',
        'request-current',
        'request-read',
        'request-frame',
        'current-match',
    )
)
_ROLE = frozenset(
    (
        'entry',
        'packet-frame',
        'packet-receipt',
        'packet-intake',
        'packet-pin',
        'packet-permit',
        'packet-binding',
        'transport',
        'identity-key',
        'identity-bind',
        'identity-current',
        'native-cluster',
        'identity-login',
        'identity-policy',
        'identity-role',
        'parent-frame',
        'parent-retirement',
    )
)
_CHILD_STAGES = {'producer': _PRODUCER, 'workspace': _WORKSPACE}
_CHILD_STAGES.update({f'{role}-{op}': _ROLE for role in ('sign', 'inspect') for op in ('login', 'retire')})
_HOST = frozenset(
    (
        'entry',
        'reobserve-transport',
        'reobserve-response',
        'workspace-stream',
        'producer-stream',
        'workspace-start',
        'producer-start',
        'lease-current',
        'install-source',
        'install-activation',
        'install-pin',
        'install-permit',
        'install-receipt',
        'workspace-current',
        'workspace-frame',
        'producer-frame',
        'sign-login',
        'inspect-login',
        'sign-retire',
        'inspect-retire',
        'parent-current',
        'parent-retirement',
        'proof-observe',
        'producer-exit',
        'workspace-close',
        'workspace-exit',
    )
)
_ACTIVE = ContextVar('managed_ssh_failure_context', default=None)


class FailureStage:
    def __init__(self, job: str):
        if job not in _CHILD_STAGES and job != 'host':
            raise ValueError('Managed SSH diagnostic role refused.')
        self.job = job
        self.stage = 'entry'
        self.label = job + '-entry'

    def __enter__(self):
        self._token = _ACTIVE.set(self)
        return self

    def __exit__(self, *_):
        _ACTIVE.reset(self._token)

    def mark(self, stage):
        allowed = _HOST if self.job == 'host' else _CHILD_STAGES[self.job]
        if type(stage) is str and stage in allowed:
            self.stage = stage
            self.label = self.job + '-' + stage

    def emit(self, writer):
        # Only a warmed child uses this after its successful READY. Any error
        # in the optional diagnostic channel leaves its original refusal intact.
        if self.job != 'host':
            try:
                from scripts.devcontainer.managed_ssh_evidence_protocol import write

                write(writer, {'schema': SCHEMA, 'job': self.job, 'stage': self.stage})
            except Exception:
                pass

    @contextmanager
    def cleanup(self, *, preserve=True):
        saved = self.stage, self.label
        try:
            yield
        finally:
            if preserve:
                self.stage, self.label = saved


def mark_stage(stage):
    context = _ACTIVE.get()
    if context is not None:
        context.mark(stage)


@contextmanager
def cleanup_stage(*, preserve):
    context = _ACTIVE.get()
    if context is None:
        yield
    else:
        with context.cleanup(preserve=preserve):
            yield


def reject_failure_frame(value, *, expected_job):
    if type(value) is not dict or value.get('schema') != SCHEMA:
        return
    context = _ACTIVE.get()
    if (
        context is not None
        and context.job == 'host'
        and set(value) == {'schema', 'job', 'stage'}
        and type(expected_job) is str
        and expected_job in _CHILD_STAGES
        and type(value['job']) is str
        and value['job'] == expected_job
        and type(value['stage']) is str
        and value['stage'] in _CHILD_STAGES[expected_job]
    ):
        context.label = expected_job + '-' + value['stage']
    raise ValueError('Managed SSH isolated job refused; preserve target.')


def preserve_success_stage(function):
    """Nested successful currentness checks do not hide the caller's phase."""

    @wraps(function)
    def checked(*args, **kwargs):
        context = _ACTIVE.get()
        saved = (context.stage, context.label) if context is not None else None
        result = function(*args, **kwargs)
        if saved is not None:
            context.stage, context.label = saved
        return result

    return checked
