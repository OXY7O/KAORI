"""Bounded protected host prewarm pool; readiness is not authority.

Start imports and isolated processes before a signed native attempt exists.
No input packet, parent handle or private material is sent by the pool until
the protected controller explicitly opens one qualified job. Jobs are once-use,
no restart; all unused or failed jobs are retired by exact owned cleanup.
"""

from __future__ import annotations

import subprocess
import time
from contextlib import contextmanager

from scripts.devcontainer.managed_issuer_protocol import _DeadlineReader, _DeadlineWriter
from scripts.devcontainer.managed_ssh_evidence_failure_context import reject_failure_frame
from scripts.devcontainer.managed_ssh_evidence_protocol import frame, write

READY = 'kaori.local.managed_ssh_job.ready.v1'


def _deny():
    return ValueError('Managed SSH process prewarm refused; preserve target.')


class WarmJob:
    def __init__(self, command, expected, stop_owned):
        if not command or type(expected) is not dict or expected.get('schema') != READY:
            raise _deny()
        self.expected = expected
        self.stop_owned = stop_owned
        self.qualified = False
        self.used = False
        self.complete = False
        self.child = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
        )

    def ready(self, deadline):
        if (
            self.qualified
            or frame(_DeadlineReader(self.child.stdout.fileno(), deadline)) != self.expected
            or self.child.poll() is not None
        ):
            raise _deny()
        self.qualified = True

    def streams(self, *, deadline):
        if not self.qualified or self.used or self.child.poll() is not None or time.monotonic() >= deadline:
            raise _deny()
        self.used = True
        return _DeadlineReader(self.child.stdout.fileno(), deadline), _DeadlineWriter(
            self.child.stdin.fileno(), deadline
        )

    def finish(self, *, deadline):
        if not self.used or self.complete:
            raise _deny()
        try:
            if self.child.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
                raise _deny()
        except Exception:
            raise _deny() from None
        self.complete = True

    def execute(self, message, *, deadline):
        try:
            reader, writer = self.streams(deadline=deadline)
            write(writer, message)
            result = frame(reader)
            reject_failure_frame(result, expected_job=self.expected.get('job'))
            trailing = frame(reader) if result is not None else None
            reject_failure_frame(trailing, expected_job=self.expected.get('job'))
            if result is None or trailing is not None:
                raise _deny()
            self.finish(deadline=deadline)
            return result
        except Exception:
            raise _deny() from None

    def cleanup(self):
        if self.complete:
            return
        try:
            if self.child.poll() is None:
                self.child.kill()
                self.child.wait(timeout=5)
        finally:
            self.stop_owned()


@contextmanager
def warm_jobs(specs, *, timeout=60, report=None):
    """All children must report exact readiness before the caller may start an attempt."""
    if type(specs) is not dict or not 1 <= len(specs) <= 6 or type(timeout) is not int or not 1 <= timeout <= 90:
        raise _deny()
    jobs = {}
    deadline = time.monotonic() + timeout
    try:
        for name, (command, expected, stop_owned) in specs.items():
            if report is not None:
                report('warm-start-' + name)
            jobs[name] = WarmJob(command, expected, stop_owned)
        for name, job in jobs.items():
            if report is not None:
                report('warm-ready-' + name)
            job.ready(deadline)
        yield jobs
    except Exception:
        raise _deny() from None
    finally:
        cleanup_ok = True
        for job in jobs.values():
            try:
                job.cleanup()
            except Exception:
                cleanup_ok = False
        if not cleanup_ok:
            raise _deny()
