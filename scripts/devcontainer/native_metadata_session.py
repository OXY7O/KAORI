"""Bounded role-specific metadata session; no role, token or transport authority of its own."""

import time


class NativeMetadataSession:
    """One bounded role credential, refreshed only through the same protected workload."""

    def __init__(self, *, acquire, monotonic=time.monotonic):
        self._acquire, self._clock = acquire, monotonic
        self.scope = self.value = self.started = None

    def acquire(self, **scope):
        if self.scope is not None and self.scope != scope:
            raise ValueError('Exact technical metadata workload required')
        now = self._clock()
        if self.value is None or now - self.started >= 180:
            self.value = self._acquire(**scope)
            self.scope, self.started = dict(scope), now
        return self.value
