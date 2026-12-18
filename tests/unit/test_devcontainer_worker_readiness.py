from scripts.devcontainer.worker_readiness import all_workers_ready, automation_worker_ready, wait_for_workers


def replies(count=10):
    return [{f'worker-{i}': {'ok': 'pong'}} for i in range(count)]


def test_exact_distinct_worker_replies():
    assert all_workers_ready(replies())
    assert not all_workers_ready(replies(9))
    assert not all_workers_ready(replies(11))
    assert not all_workers_ready(replies(9) + replies(1))
    assert not all_workers_ready(replies(9) + [{'worker-9': {'error': 'unavailable'}}])
    assert not all_workers_ready(None)


def test_delayed_worker_readiness():
    responses = iter((replies(9), replies()))
    delays = []
    assert wait_for_workers(lambda: next(responses), delays.append)
    assert delays == [3]


def test_missing_worker_blocks_beat():
    calls = []
    delays = []

    def ping():
        calls.append(True)
        return replies(9)

    assert not wait_for_workers(ping, delays.append)
    assert len(calls) == 12
    assert delays == [3] * 11


def test_bundle_worker_must_answer_for_its_own_queue():
    node = 'automation@bundle-worker'
    ping = {node: {'ok': 'pong'}}
    queues = {node: [{'name': 'automation'}]}
    assert automation_worker_ready(node, ping, queues)
    assert not automation_worker_ready(node, ping, {node: [{'name': 'inventory'}]})
    assert not automation_worker_ready(node, ping, {node: queues[node] + [{'name': 'inventory'}]})
    assert not automation_worker_ready(node, ping, {'automation@wrong': queues[node]})
    assert not automation_worker_ready(node, None, queues)
