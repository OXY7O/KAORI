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


def test_editor_accepts_ten_regular_workers_with_optional_verified_bundle():
    from scripts.devcontainer.worker_readiness import development_worker_replies

    node = 'automation@bundle'
    addon = {node: {'ok': 'pong'}}
    expected = {node: [{'name': 'automation'}]}

    def inspect(candidate):
        assert candidate == node
        return expected

    assert development_worker_replies(replies(), inspect) == replies()
    assert development_worker_replies(replies() + [addon], inspect) == replies()
    assert development_worker_replies(replies(9) + [addon], inspect) is None
    assert development_worker_replies(replies(11), inspect) is None
    assert development_worker_replies(replies() + [addon, addon], inspect) is None
    assert development_worker_replies(replies() + [addon], lambda _: {node: [{'name': 'other'}]}) is None
    assert development_worker_replies(replies(), inspect, node) is None
    assert development_worker_replies(replies() + [addon], inspect, node) == replies()


def test_editor_rejects_unqualified_responses_even_when_count_looks_right():
    from scripts.devcontainer.worker_readiness import development_worker_replies

    node = 'automation@bundle'

    def queue_inspector(_):
        return {node: [{'name': 'automation'}]}

    assert development_worker_replies(replies() + [{node: {'ok': 'wrong'}}], queue_inspector) is None
    assert (
        development_worker_replies(replies(9) + [{node: {'ok': 'pong'}, 'other': {'ok': 'pong'}}], queue_inspector)
        is None
    )
