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

    def read_ledger(self):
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
            base = {
                'purpose': candidate.purpose,
                'name': candidate.name,
                'statement': candidate.statement.hex(),
                'authorization': authorize_decision(
                    self.p, self.keys['reviewer'], candidate, statement_nonce=nonce(), delivery_nonce=nonce(), now=now()
                ),
            }
            request = {'candidates': [base], **self.measurement_ref}
            if os.environ.get('KAORI_QA_RENEWAL_STRESS') == '1':
                # The live native signers independently rederive their exact
                # candidate from the same fresh reviewer projection and source.
                # They do not cold-read the DB again per signer. Test this live
                # contract, while retaining the extra guarded DB read for the
                # ordinary (stronger-than-live) disposable fixture.
                request['projection'] = decisions.encode_projection(projection).hex()
            signed = self.call(
                candidate.purpose + '-sign',
                request,
                deadline=projection.expires_at,
                refs=(sha256(candidate.statement).hexdigest(),),
                verify=lambda: self.current_projection(projection),
            )
            material.append({**base, 'signature': signed['signature']})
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
