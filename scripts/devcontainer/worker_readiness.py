"""Shared Development worker admission check before Celery Beat starts."""

from __future__ import annotations

import time
from collections.abc import Callable


def all_workers_ready(replies: object) -> bool:
    if not isinstance(replies, list) or len(replies) != 10:
        return False
    names: set[str] = set()
    for reply in replies:
        if not isinstance(reply, dict) or len(reply) != 1:
            return False
        name, status = next(iter(reply.items()))
        if not isinstance(name, str) or not name or not isinstance(status, dict) or status.get('ok') != 'pong':
            return False
        names.add(name)
    return len(names) == 10


def wait_for_workers(ping: Callable[[], object], pause: Callable[[float], None] = time.sleep) -> bool:
    for attempt in range(12):
        if all_workers_ready(ping()):
            return True
        if attempt < 11:
            pause(3)
    return False


def main() -> int:
    from celery_worker import celery_app

    if not wait_for_workers(lambda: celery_app.control.ping(timeout=5)):
        print('WORKER_ADMISSION=FAIL; Beat remains stopped; inspect worker health')
        return 1
    print('WORKER_ADMISSION=PASS 10/10')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
