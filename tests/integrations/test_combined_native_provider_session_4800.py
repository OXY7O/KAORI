"""Protected provider lifecycle: independent synthetic ports, never live sources."""

import json
from datetime import timedelta
from hashlib import sha256

import pytest
from test_combined_native_witness_producer_4800 import appointment, provider_wires
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS, _envelope

from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_provider_session as session

P = 'dns_resolution'
Q = 'network_path_policy'


@pytest.fixture
def lifecycle(prepared, monkeypatch):
    f = prepared
    ap = appointment(f)
    state = {'now': _NOW + timedelta(seconds=1), 'fault': None, 'mounted': {}, 'starts': {}, 'closed': {}, 'final': {}}
    calls = []
    wires = provider_wires(f)
    request = session.NativeProviderRequest(
        f['installation'],
        ap,
        f['binding'],
        f['context'],
        _TARGETS,
        f['root'].public_key(),
        f['receipt'],
        _NOW,
        _END,
        f['excluded'],
    )
    registrations = tuple(
        session.NativeProviderRegistration(
            f['installation'].fingerprint, p, f['pins']['provider:' + p], sha256(('source:' + p).encode()).hexdigest()
        )
        for p in (P, Q)
    )

    def create(p):
        def start(req):
            calls.append((p, 'start'))
            raw = bytes.fromhex(json.loads(wires[p])['payload']['start_receipt'])
            if state['fault'] == 'wrong-source' and p == P:
                payload = json.loads(raw)['payload']
                payload['source_fingerprint'] = 'a' * 64
                raw = _envelope(payload, f['keys']['provider:' + p])
            state['starts'][p] = raw
            if state['fault'] == 'lost-start' and p == Q:
                raise RuntimeError('lost response')
            return raw

        def finish(req, start_wire, result_wire):
            calls.append((p, 'finish'))
            assert start_wire == state['starts'][p] and result_wire == f['result']
            out = wires[p]
            if state['fault'] == 'wrong-start' and p == P:
                body = json.loads(out)['payload']
                body['start_receipt'] = json.loads(wires[Q])['payload']['start_receipt']
                out = _envelope(body, f['keys']['provider:' + p])
            state['final'][p] = out
            return out

        def publish(project, purpose, pub, *, read_current):
            calls.append((p, 'publish'))
            assert purpose == p and read_current() == pub
            state['mounted'][p] = b''.join(raw for name, raw in pub.files if name.endswith('.bin'))
            if state['fault'] == 'lost-publish' and p == P:
                raise RuntimeError('lost publication')
            return 'published'

        def close(req, start_wire):
            calls.append((p, 'close'))
            started = state['starts'].get(p)
            payload = {
                'schema': session.CLOSE_SCHEMA,
                'purpose': p,
                'binding': req.binding.statement(),
                'appointment_fingerprint': req.appointment.expected_fingerprint,
                'provider_authority_ref': f['refs']['provider:' + p],
                'start_fingerprint': sha256(started).hexdigest() if started else None,
                'state': 'closed',
                'issued_at': state['now'].isoformat(),
                'expires_at': (state['now'] + timedelta(seconds=15)).isoformat(),
                'execution_authorized': False,
                'mutation_authorized': False,
            }
            wire = _envelope(payload, f['keys']['provider:' + p])
            state['closed'][p] = wire
            return wire

        return session.NativeProviderPorts(
            start,
            lambda req: state['starts'].get(p),
            finish,
            lambda req: state['final'].get(p),
            publish,
            close,
            lambda req: None if state['fault'] == 'lost-close' and p == P else state['closed'].get(p),
        )

    group = session.NativeProviderObservationGroup(
        ports={p: create(p) for p in (P, Q)},
        read_registrations=lambda: registrations,
        read_installation=lambda: f['installation'],
        clock=lambda: state['now'],
    )
    monkeypatch.setattr(session, 'read_native_provider_receipt', lambda **kw: state['mounted'].get(kw['purpose']))
    return f, request, group, state, calls


def test_registered_sources_start_before_collection_finalize_close_and_publish_once(lifecycle):
    f, req, group, state, calls = lifecycle
    group.begin(req)
    assert calls == [(P, 'start'), (Q, 'start')]
    state['now'] = _NOW + timedelta(seconds=3)
    group.finalize(req, f['result'])
    assert state['mounted'].keys() == {P, Q}
    assert all(calls.count((p, stage)) == 1 for p in (P, Q) for stage in ('start', 'finish', 'publish', 'close'))
    assert group.abort() is True
    with pytest.raises(AutomationPilotDenied):
        group.finalize(req, f['result'])


@pytest.mark.parametrize('fault', ['lost-start', 'wrong-start', 'lost-publish'])
def test_refusal_closes_every_attempted_source_no_retry(lifecycle, fault):
    f, req, group, state, calls = lifecycle
    state['fault'] = fault
    with pytest.raises(AutomationPilotDenied):
        group.begin(req)
        state['now'] = _NOW + timedelta(seconds=3)
        group.finalize(req, f['result'])
    assert calls.count((P, 'close')) == calls.count((Q, 'close')) == 1
    assert group.abort() is True
    assert calls.count((P, 'close')) == calls.count((Q, 'close')) == 1
    if fault == 'wrong-start':
        assert (P, 'publish') not in calls
    if fault == 'lost-start':
        assert not any(stage == 'finish' for _, stage in calls)


def test_foreign_native_implementation_refused_and_closed(lifecycle):
    f, req, group, state, calls = lifecycle
    state['fault'] = 'wrong-source'
    with pytest.raises(AutomationPilotDenied):
        group.begin(req)
    assert calls == [(P, 'start'), (P, 'close')]
    assert group.abort()


def test_unverified_close_prevents_all_publication_and_is_not_retried(lifecycle):
    f, req, group, state, calls = lifecycle
    group.begin(req)
    state['now'] = _NOW + timedelta(seconds=3)
    state['fault'] = 'lost-close'
    with pytest.raises(AutomationPilotDenied):
        group.finalize(req, f['result'])
    assert not any(stage == 'publish' for _, stage in calls)
    assert not group.abort()
    assert calls.count((P, 'close')) == calls.count((Q, 'close')) == 1
