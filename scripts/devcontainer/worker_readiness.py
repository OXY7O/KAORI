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


def development_worker_replies(
    replies: object, get_queues: Callable[[str], object], expected_automation_node: str | None = None
) -> list[dict] | None:
    """Keep the ordinary ten-worker gate; admit only one verified optional automation worker."""
    if not isinstance(replies, list) or len(replies) not in (10, 11):
        return None
    automation = [
        (name, reply)
        for reply in replies
        if isinstance(reply, dict)
        for name in reply
        if isinstance(name, str) and name.startswith('automation@')
    ]
    if not automation:
        return replies if expected_automation_node is None and all_workers_ready(replies) else None
    if len(automation) != 1:
        return None

    node, reply = automation[0]
    if not node.removeprefix('automation@') or expected_automation_node not in (None, node):
        return None
    ordinary = [item for item in replies if item is not reply]
    if not all_workers_ready(ordinary) or reply != {node: {'ok': 'pong'}}:
        return None
    return ordinary if automation_worker_ready(node, reply, get_queues(node)) else None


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

    admitted_count = 0

    def get_queues(node: str) -> object:
        return celery_app.control.inspect(destination=[node], timeout=5).active_queues()

    def ping() -> object:
        nonlocal admitted_count
        replies = celery_app.control.ping(timeout=5)
        ordinary = development_worker_replies(replies, get_queues, automation_node)
        admitted_count = len(replies) if ordinary is not None else 0
        return ordinary

    if not wait_for_workers(ping):
        print('WORKER_ADMISSION=FAIL; Beat remains stopped; inspect worker health')
        return 1
    print(f'WORKER_ADMISSION=PASS {admitted_count}/{admitted_count}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
