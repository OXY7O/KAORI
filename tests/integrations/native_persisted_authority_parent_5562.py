"""Persisted database reviewer bridge for disposable native authority roles."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.bootstrap import runtime_decision_operator as decisions
from app.bootstrap import worker_authority_ledger_operator as ledger_operator
from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.runtime_decision_delivery import authorize_decision
from scripts.devcontainer.worker_authority_controller import _Prepared
from scripts.devcontainer.worker_authority_principals import _encode, role_statement
from scripts.devcontainer.worker_measurement_delivery import authorize_prepared, encode_authorization


def now():
    return datetime.now(UTC)


def nonce():
    return uuid4().hex * 2


class NativeParentBridge:
    def __init__(self, p, keys, metadata, monkeypatch):
        self.p = p
        self.role_launch = None
        self.fixture_owner_public = None
        self.keys = keys
        self.metadata = metadata
        self.native = (p.review_identity_ref, p.measurement_identity_ref, p.review_root, p.runtime_root)
        monkeypatch.setattr(ledger_operator, 'read_protected_appointment', lambda **_: p)
        self.ledger = self.read_ledger()
        assert self.ledger is not None

    def proof(self, operation, ref, challenge, deadline):
        at = now()
        expires = min(deadline, at + timedelta(seconds=60))
        assert at < expires
        statement = role_statement(
            self.p,
            role='reviewer',
            operation=operation,
            content_ref=ref,
            nonce=challenge,
            issued_at=at,
            expires_at=expires,
        )
        return statement, self.keys['reviewer'].sign(statement)

    def _ledger_wire(self):
        challenge = nonce()
        statement, signature = self.proof(
            'read-ledger', ledger_operator.ledger_read_ref(self.p), challenge, now() + timedelta(seconds=30)
        )
        raw = ledger_operator.read_bound_ledger(
            project=self.p.project,
            cluster=self.p.cluster,
            connection_id=self.p.connection_id,
            verified_native=self.native,
            nonce=challenge,
            statement=statement,
            signature=signature,
        )
        return raw, challenge

    def read_ledger(self):
        raw, challenge = self._ledger_wire()
        return ledger_operator.decode_bound_ledger(raw, appointment=self.p, nonce=challenge, now=now()) if raw else None

    def current_ledger(self):
        return self.read_ledger() == self.ledger

    def current_projection(self, projection):
        challenge = nonce()
        statement, signature = self.proof(
            'read-decisions', decisions.decision_read_ref(self.p, projection.scope), challenge, projection.expires_at
        )
        raw = decisions.read_bound_decisions(
            p=self.p,
            verified_native=self.native,
            scope=projection.scope,
            nonce=challenge,
            statement=statement,
            signature=signature,
            expected_predecessor=self.ledger,
        )
        current = (
            decisions.decode_projection(raw, self.p, projection.scope, nonce=challenge, now=now()) if raw else None
        )
        return current is not None and replace(current, nonce=projection.nonce) == projection

    def call(self, role, request, *, deadline, refs=(), verify=None, result_current=None):
        request = {**request, 'appointment': _encode(self.p).hex(), 'deadline': deadline.isoformat()}
        print(
            'FIXTURE_AUTHORITY_REQUEST='
            + json.dumps({'role': role, 'request': request}, sort_keys=True, separators=(',', ':')),
            flush=True,
        )
        seen = set()
        while True:
            raw = sys.stdin.buffer.readline(262145)
            assert 0 < len(raw) <= 262144 and raw.endswith(b'\n') and now() < deadline
            packet = json.loads(raw)
            kind = packet['kind']
            if kind == 'verify-current':
                challenge = packet['nonce']
                ref = packet['content_ref']
                assert ref in refs and challenge not in seen and verify is not None and verify()
                seen.add(challenge)
                statement, signature = self.proof('authorize-delivery', ref, challenge, deadline)
                response = {'nonce': challenge, 'statement': statement.hex(), 'signature': signature.hex()}
            elif kind == 'verify-result-current':
                challenge = packet['nonce']
                assert challenge not in seen and result_current is not None
                seen.add(challenge)
                response = {'wire': result_current(challenge).hex()}
            else:
                typed_signer = role in ('admission-sign', 'transition-sign') and 'projection' in request
                assert kind in ('signed', 'written') and (seen or typed_signer)
                if typed_signer:
                    assert kind == 'signed' and set(packet) == {'kind', 'signature'}
                    purpose = role.removesuffix('-sign')
                    assert len(request['candidates']) == 1
                    Ed25519PublicKey.from_public_bytes(bytes.fromhex(self.metadata['pins'][purpose])).verify(
                        bytes.fromhex(packet['signature']), bytes.fromhex(request['candidates'][0]['statement'])
                    )
                return packet
            print('FIXTURE_AUTHORITY_PROOF=' + json.dumps(response, sort_keys=True, separators=(',', ':')), flush=True)

    def prepare_supervisor(self, owner_public=None):
        if owner_public is not None:
            self.fixture_owner_public = owner_public
            print(
                'FIXTURE_SUPERVISOR_PREPARE='
                + json.dumps(
                    {'appointment': _encode(self.p).hex(), 'owner_public': owner_public},
                    sort_keys=True,
                    separators=(',', ':'),
                ),
                flush=True,
            )
            ready = json.loads(sys.stdin.readline())
            assert set(ready) == {'observed', 'launch'}
            self.observed = ready['observed']
            from app.bootstrap.result_transaction_operator import LaunchIdentity, _valid_launch

            self.role_launch = LaunchIdentity(**ready['launch'])
            assert _valid_launch(self.role_launch)
        else:
            print('FIXTURE_SUPERVISOR_PREPARE=' + _encode(self.p).hex(), flush=True)
            self.observed = json.loads(sys.stdin.readline())
        assert set(self.observed) == {'worker_identity', 'runtime_identity'}
        assert self.observed['worker_identity'].startswith('automation@fixture-observer-')
        assert len(self.observed['runtime_identity']) == 64

    def role_request(self, kind, **kw):
        assert self.role_launch is not None
        print(
            'FIXTURE_SUPERVISOR_ROLE_CALL=' + json.dumps({'kind': kind, **kw}, sort_keys=True, separators=(',', ':')),
            flush=True,
        )
        raw = sys.stdin.buffer.readline(400129)
        assert 0 < len(raw) <= 400128
        return json.loads(raw)

    def bind_role_activation(self, request, deadline):
        from app.bootstrap.result_transaction_operator import request_wire

        assert self.role_request('role-bind', wire=request_wire(request).hex(), deadline=deadline.isoformat()) == {
            'bound': True
        }

    def role_owner(self, request, observer, deadline):
        from app.bootstrap.result_transaction_operator import request_wire
        from scripts.devcontainer.worker_result_transaction_transport import decode_owner_outcome

        challenge = nonce()
        witness = (
            None
            if observer is None
            else {'statement': observer.statement.hex(), 'signature': observer.signature.hex(), 'nonce': observer.nonce}
        )
        data = self.role_request(
            'owner-call',
            wire=request_wire(request).hex(),
            observer=witness,
            nonce=challenge,
            deadline=deadline.isoformat(),
        )
        out = decode_owner_outcome(bytes.fromhex(data['wire']), expected_nonce=challenge)
        assert out is not None
        return out

    def role_current(self, context):
        from app.bootstrap.result_key_operator import context_wire

        assert self.role_request(
            'fresh-context',
            wire=context_wire(context).hex(),
            scope=context.scope,
            deadline=context.expires_at.isoformat(),
        ) == {'current': True}

    def role_reviewer(self, operation, challenge, raw, deadline):
        result = self.role_request(
            'reviewer-call', operation=operation, nonce=challenge, wire=raw.hex(), deadline=deadline.isoformat()
        )
        return bytes.fromhex(result['wire'])

    def role_result_key(self, context, offer):
        from app.bootstrap.result_key_operator import context_wire

        assert self.role_request(
            'deliver-key',
            wire=context_wire(context).hex(),
            scope=context.scope,
            public_key=offer.public_key.hex(),
            proof=offer.proof.hex(),
            deadline=context.expires_at.isoformat(),
        ) == {'delivered': True}
        return True

    def close_role_transport(self):
        assert self.role_request('role-close') == {'closed': True}

    def guard_supervisor(self):
        if os.environ.get('KAORI_QA_NATIVE_SUPERVISOR') == '1':
            print('FIXTURE_SUPERVISOR_GUARD', flush=True)
            assert sys.stdin.readline().strip() == 'FIXTURE_SUPERVISOR_CURRENT'

    def measure_supervisor(self):
        raw, challenge = self._ledger_wire()
        assert (
            raw
            and ledger_operator.decode_bound_ledger(raw, appointment=self.p, nonce=challenge, now=now()) == self.ledger
        )
        request = {'kind': 'measure', 'wire': raw.hex(), 'nonce': challenge}
        print('FIXTURE_SUPERVISOR_MEASURE=' + json.dumps(request, sort_keys=True, separators=(',', ':')), flush=True)
        while True:
            raw = sys.stdin.buffer.readline(262145)
            assert 0 < len(raw) <= 262144
            data = json.loads(raw)
            if data == {'kind': 'read-ledger'}:
                fresh, challenge = self._ledger_wire()
                assert (
                    fresh
                    and ledger_operator.decode_bound_ledger(fresh, appointment=self.p, nonce=challenge, now=now())
                    == self.ledger
                )
                print(
                    'FIXTURE_SUPERVISOR_LEDGER='
                    + json.dumps(
                        {'wire': fresh.hex(), 'nonce': challenge, 'state': 'current'},
                        sort_keys=True,
                        separators=(',', ':'),
                    ),
                    flush=True,
                )
                continue
            assert set(data) == {'statement', 'signature', 'deadline'}
            statement = bytes.fromhex(data['statement'])
            payload = json.loads(statement)
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(self.metadata['pins']['measurement'])).verify(
                bytes.fromhex(data['signature']), statement
            )
            assert payload['expires_at'] == data['deadline'] and now() < datetime.fromisoformat(payload['expires_at'])
            wire = canonical_statement({'payload': payload, 'signature': data['signature']})
            name = 'measurement-' + sha256(canonical_statement(payload['selector'])).hexdigest() + '.json'
            self.measurement_ref = {'measurement_name': name, 'measurement_ref': sha256(wire).hexdigest()}
            return name, wire, payload

    def supervise_decisions(self, payload, measurement_wire):
        import time

        deadline = datetime.fromisoformat(payload['expires_at'])
        request = {
            'measurement': {
                'statement': canonical_statement(payload).hex(),
                'signature': json.loads(measurement_wire)['signature'],
            },
            'deadline': deadline.isoformat(),
        }
        print('FIXTURE_SUPERVISOR_PROFILE=parent-deliver-enter', flush=True)
        print('FIXTURE_SUPERVISOR_DELIVER=' + json.dumps(request, sort_keys=True, separators=(',', ':')), flush=True)
        expected = {k: payload['selector'][k] for k in ('worker_identity', 'runtime_identity', 'request_fingerprint')}
        expected['measurement_fingerprint'] = sha256(measurement_wire).hexdigest()
        reads = 0
        while True:
            raw = sys.stdin.buffer.readline(262145)
            assert 0 < len(raw) <= 262144 and now() < deadline
            data = json.loads(raw)
            if data.get('kind') == 'read-projection':
                assert set(data) == {'kind', 'scope'} and data['scope'] == expected
                challenge = nonce()
                proof, signature = self.proof(
                    'read-decisions', decisions.decision_read_ref(self.p, expected), challenge, deadline
                )
                started = time.monotonic()
                fresh = decisions.read_bound_decisions(
                    p=self.p,
                    verified_native=self.native,
                    scope=expected,
                    nonce=challenge,
                    statement=proof,
                    signature=signature,
                    expected_predecessor=self.ledger,
                )
                assert (
                    fresh is not None
                    and decisions.decode_projection(fresh, self.p, expected, nonce=challenge, now=now()) is not None
                )
                reads += 1
                print(
                    f'FIXTURE_SUPERVISOR_PROFILE=projection-{reads}; ms={int((time.monotonic() - started) * 1000)}; remaining={(deadline - now()).total_seconds():.3f}',
                    flush=True,
                )
                result = {'state': 'current', 'wire': fresh.hex(), 'nonce': challenge}
                print(
                    'FIXTURE_SUPERVISOR_PROJECTION=' + json.dumps(result, sort_keys=True, separators=(',', ':')),
                    flush=True,
                )
                continue
            if self.role_launch is not None:
                assert (
                    set(data) == {'wire', 'nonce', 'teardown_ms', 'role_reads'}
                    and reads == 0
                    and data['role_reads'] >= 4
                )
                return bytes.fromhex(data['wire']), data['nonce'], data['role_reads']
            assert set(data) == {'wire', 'nonce', 'teardown_ms'} and reads >= 4
            return bytes.fromhex(data['wire']), data['nonce'], reads

    def measurement(self, payload):
        deadline = datetime.fromisoformat(payload['expires_at'])
        # Original payload is scoped to the actual persisted ledger. Observer
        # and registry proof references are fixture inputs, not live witnesses.
        name = 'measurement-' + sha256(canonical_statement(payload['selector'])).hexdigest() + '.json'
        prepared = _Prepared(name, payload, deadline)
        statement = canonical_statement(payload)
        ref = sha256(statement).hexdigest()
        auth = encode_authorization(
            authorize_prepared(
                self.p, self.keys['reviewer'], prepared, statement_nonce=nonce(), delivery_nonce=nonce(), now=now()
            )
        )
        base = {'statement': statement.hex(), 'name': name, 'authorization': auth}
        signed = self.call('measurement-sign', base, deadline=deadline, refs=(ref,), verify=self.current_ledger)
        assert self.call(
            'measurement-write',
            {**base, 'signature': signed['signature']},
            deadline=deadline,
            refs=(ref,),
            verify=self.current_ledger,
        ) == {'kind': 'written'}
        print('PERSISTED_NATIVE_MEASUREMENT_WRITER=PASS', flush=True)
        wire = canonical_statement({'payload': payload, 'signature': signed['signature']})
        self.measurement_ref = {'measurement_name': name, 'measurement_ref': sha256(wire).hexdigest()}
        return name, wire

    def decisions(self, projection, candidates):
        material = []
        for candidate in candidates:
            material.append(
                {
                    'purpose': candidate.purpose,
                    'name': candidate.name,
                    'statement': candidate.statement.hex(),
                    'authorization': authorize_decision(
                        self.p,
                        self.keys['reviewer'],
                        candidate,
                        statement_nonce=nonce(),
                        delivery_nonce=nonce(),
                        now=now(),
                    ),
                }
            )
        if os.environ.get('KAORI_QA_RENEWAL_STRESS') == '1':
            # Match actual independent native signer concurrency. Both verify
            # the same real persisted projection and immutable source in their
            # separate purpose-specific custody processes, no DB/custody sharing.
            requests = {
                candidate.purpose + '-sign': {
                    'candidates': [item],
                    **self.measurement_ref,
                    'projection': decisions.encode_projection(projection).hex(),
                    'appointment': _encode(self.p).hex(),
                    'deadline': projection.expires_at.isoformat(),
                }
                for candidate, item in zip(candidates, material, strict=True)
            }
            print('FIXTURE_AUTHORITY_PAIR=' + json.dumps(requests, sort_keys=True, separators=(',', ':')), flush=True)
            result = json.loads(sys.stdin.buffer.readline(262145))
            assert now() < projection.expires_at and set(result) == set(requests)
            for candidate, item in zip(candidates, material, strict=True):
                packet = result[candidate.purpose + '-sign']
                assert packet.get('kind') == 'signed' and set(packet) == {'kind', 'signature'}
                Ed25519PublicKey.from_public_bytes(bytes.fromhex(self.metadata['pins'][candidate.purpose])).verify(
                    bytes.fromhex(packet['signature']), candidate.statement
                )
                item['signature'] = packet['signature']
        else:
            for candidate, item in zip(candidates, material, strict=True):
                signed = self.call(
                    candidate.purpose + '-sign',
                    {'candidates': [item], **self.measurement_ref},
                    deadline=projection.expires_at,
                    refs=(sha256(candidate.statement).hexdigest(),),
                    verify=lambda: self.current_projection(projection),
                )
                item['signature'] = signed['signature']
        refs = (sha256(canonical_statement([sha256(c.statement).hexdigest() for c in candidates])).hexdigest(),)
        assert self.call(
            'decision-write',
            {'candidates': material, **self.measurement_ref},
            deadline=projection.expires_at,
            refs=refs,
            verify=lambda: self.current_projection(projection),
        ) == {'kind': 'written'}
        print('PERSISTED_NATIVE_DECISION_WRITER=PASS', flush=True)
        return tuple(bytes.fromhex(item['signature']) for item in material)

    def result_key(self, approval, context, verify_context):
        base = {'approval': approval.hex()}
        signed = self.call('result-sign', base, deadline=context.expires_at, result_current=verify_context)
        assert self.call(
            'result-write',
            {**base, 'signature': signed['signature']},
            deadline=context.expires_at,
            result_current=verify_context,
        ) == {'kind': 'written'}
        print('PERSISTED_NATIVE_RESULT_KEY_WRITER=PASS', flush=True)
        return bytes.fromhex(signed['signature'])
