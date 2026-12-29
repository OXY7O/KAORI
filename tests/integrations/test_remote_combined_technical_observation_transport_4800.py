"""Canonical v4 observer replay and public registry proof transport.

Production replay validator is reused; test supplies synthetic paired metadata
port and real disposable current owner projection, no live registry or Docker
worker access.
"""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decision_transport_4800 import context as context
from test_remote_combined_technical_decisions_4800 import native as native

from scripts.devcontainer import worker_combined_technical_observation_transport as service
from scripts.devcontainer.worker_combined_technical_decision_transport import context_wire, decode_context


def clock():
    return datetime.now(UTC)


def test_v4_observer_requires_exact_registry_pair_and_current_projection(context, monkeypatch):
    p, pins, roots, keys, value, scope, owner = context
    obs = value.observation
    release, selected = obs.worker_registry.release, obs.ee_registry.release
    wn, en, on = (uuid4().hex * 2 for _ in range(3))
    registry = service.issue_registry_pair(
        p,
        keys['provenance'],
        obs.worker_registry,
        obs.ee_registry,
        release=release,
        selected=selected,
        worker_nonce=wn,
        ee_nonce=en,
        now=clock(),
    )
    assert service.registry_pair(registry, p, release, selected, worker_nonce=wn, ee_nonce=en, now=clock()) is not None
    assert service.registry_pair(registry, p, release, selected, worker_nonce=en, ee_nonce=wn, now=clock()) is None
    nonce, raw = owner()
    capture = {'fixture': 'exact paired Docker transcript'}

    def replay(project, worker, ee, packet, *, scope, now):
        assert (
            project == p.project
            and worker == release
            and ee == obs.ee_registry
            and scope == service.pair_scope(value.request)
        )
        return obs.paired if packet == capture else None

    monkeypatch.setattr(service.obs, 'replay_paired_observer', replay)
    packet = service.paired_request(nonce, raw, registry, wn, en, on, capture)
    result = service.approve_pair(
        packet, p, pins, roots, scope, keys['observer'], release=release, selected=selected, now=clock()
    )
    assert result is not None and result[0] == value.request
    observed = result[1]
    updated = replace(value, owner_nonce=nonce, owner_reply=raw, observation=observed)
    assert (
        decode_context(context_wire(updated), p, pins, roots, reservation=value.reservation, scope=scope, now=clock())
        == updated
    )
    assert (
        service.approve_pair(
            packet, p, pins, roots, scope, keys['reviewer'], release=release, selected=selected, now=clock()
        )
        is None
    )
    assert (
        service.approve_pair(
            service.paired_request(nonce, raw, registry, wn, en, on, {'fixture': 'different'}),
            p,
            pins,
            roots,
            scope,
            keys['observer'],
            release=release,
            selected=selected,
            now=clock(),
        )
        is None
    )
