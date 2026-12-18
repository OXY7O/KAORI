"""Shared Development worker admission check before Celery Beat starts."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable


def automation_worker_ready(node: str, replies: object, queues: object) -> bool:
    if replies != {node: {'ok': 'pong'}} or not isinstance(queues, dict) or set(queues) != {node}:
        return False
    active = queues[node]
    return (
        isinstance(active, list)
        and len(active) == 1
        and isinstance(active[0], dict)
        and active[0].get('name') == 'automation'
    )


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

    automation_node = sys.argv[1] if len(sys.argv) == 2 else None

    def ping() -> object:
        replies = celery_app.control.ping(timeout=5)
        if automation_node is None:
            return replies
        if not isinstance(replies, list):
            return None
        automation_replies = [r for r in replies if isinstance(r, dict) and automation_node in r]
        if len(automation_replies) != 1:
            return None
        inspector = celery_app.control.inspect(destination=[automation_node], timeout=5)
        if not automation_worker_ready(automation_node, automation_replies[0], inspector.active_queues()):
            return None
        return [reply for reply in replies if reply is not automation_replies[0]]

    if not wait_for_workers(ping):
        print('WORKER_ADMISSION=FAIL; Beat remains stopped; inspect worker health')
        return 1
    print('WORKER_ADMISSION=PASS 11/11' if automation_node else 'WORKER_ADMISSION=PASS 10/10')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
