"""One-request disposable native authority roles for persisted preflight QA.

Only ephemeral fixture metadata and public canonical packets are relayed.
The caller must provide a new current reviewer proof on each actual native
custody / root writer checkpoint. Never expose identity/token/key material.
This is test harness, not a service or production authority endpoint.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _time
from scripts.devcontainer.worker_authority_principals import authority_policy, parse_appointment, verify_role_proof


def require(value):
    if not value:
        raise ValueError('Disposable persisted native authority refused')


def read_packet():
    raw = sys.stdin.buffer.readline(262145)
    require(0 < len(raw) <= 262144 and raw.endswith(b'\n'))
    value = json.loads(raw)
    require(type(value) is dict)
    return value


def send(value):
    sys.stdout.buffer.write(canonical_statement(value) + b'\n')
    sys.stdout.buffer.flush()


def now():
    return datetime.now(UTC)


def run(role):
    # This module can run only with the dedicated disposable provider metadata
    # and exact purpose-scoped identity/volume supplied by the native fixture.
    metadata = json.loads(Path('/fixture/metadata.json').read_text())
    require(metadata['project'].startswith('kaori-dev-fresh-vscode-'))
    require(len(metadata['pins']) == 4 and len(set(metadata['pins'].values())) == 4)
    send({'kind': 'ready', 'role': role})
    request = read_packet()
    p = parse_appointment(bytes.fromhex(request['appointment']))
    require(p.project == metadata['project'] and p.cluster == metadata['cluster'])
    require(
        p.review_root.hex() == metadata['pins']['review'] and p.runtime_root.hex() == metadata['pins']['measurement']
    )
    require(
        p.review_identity_ref == metadata['workload_pins']['review']
        and p.measurement_identity_ref == metadata['workload_pins']['measurement']
    )
    deadline = _time(request['deadline'])
    require(deadline is not None and now() < deadline)

    def pins_current():
        root = Path('/run/kaori/automation-worker-authority')
        names = {
            'root.pub': p.review_root,
            'runtime-root.pub': p.runtime_root,
            'runtime-admission-root.pub': bytes.fromhex(metadata['pins']['admission']),
            'transition-root.pub': bytes.fromhex(metadata['pins']['transition']),
        }
        return (
            all((root / name).read_bytes().strip() == key.hex().encode('ascii') for name, key in names.items())
            and now() < deadline
        )

    def checked(ref):
        require(now() < deadline)
        nonce = secrets.token_hex(32)
        send({'kind': 'verify-current', 'nonce': nonce, 'content_ref': ref})
        proof = read_packet()
        require(set(proof) == {'nonce', 'statement', 'signature'} and proof['nonce'] == nonce)
        require(
            verify_role_proof(
                p,
                bytes.fromhex(proof['statement']),
                bytes.fromhex(proof['signature']),
                role='reviewer',
                operation='authorize-delivery',
                content_ref=ref,
                nonce=nonce,
                now=now(),
            )
        )
        require(now() < deadline)
        return now()

    if role in ('measurement-sign', 'measurement-write'):
        from scripts.devcontainer.worker_measurement_delivery import decode_authorization, verify_authorization

        statement = bytes.fromhex(request['statement'])
        payload = json.loads(statement)
        require(canonical_statement(payload) == statement and _time(payload['expires_at']) == deadline)
        authorization = decode_authorization(request['authorization'])

        if role == 'measurement-sign':
            checked(sha256(statement).hexdigest())

        def current():
            if role == 'measurement-write':
                checked(sha256(statement).hexdigest())
            return pins_current() and verify_authorization(
                p,
                authorization,
                statement=statement,
                statement_nonce=authorization.statement.nonce,
                delivery_nonce=authorization.delivery.nonce,
                now=now(),
            )

        if role == 'measurement-sign':
            from scripts.devcontainer.worker_authority_custody import OpenBaoWorkerCustody

            require(os.geteuid() == 1000)
            policy = authority_policy(p)
            custody = OpenBaoWorkerCustody(
                policy=policy,
                cluster_id=p.cluster,
                purpose='measurement',
                key_version=1,
                workload_public_sha256=p.measurement_identity_ref,
                authorize_statement=lambda candidate, purpose, raw: (
                    candidate == policy and purpose == 'measurement' and raw == statement and current()
                ),
                clock=now,
            )
            signed = custody.sign(statement)
            require(signed.custodian_id == policy.custodian_id and current())
            send({'kind': 'signed', 'signature': signed.signature.hex()})
        else:
            from scripts.devcontainer.worker_authority_delivery import install_worker_authority_candidate

            require(os.geteuid() == 0 and not Path('/run/kaori/worker-authority-custody').exists())
            content = canonical_statement({'payload': payload, 'signature': request['signature']})

            def verify():
                require(current())
                return now()

            require(
                install_worker_authority_candidate(
                    project=p.project,
                    purpose='measurement',
                    name=request['name'],
                    content=content,
                    review_root=p.review_root,
                    runtime_root=p.runtime_root,
                    verify_current=verify,
                )
            )
            send({'kind': 'written'})
        return

    if role in ('admission-sign', 'transition-sign', 'decision-write'):
        from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins
        from scripts.devcontainer.runtime_decision_delivery import (
            DecisionCandidate,
            install_decision_pair,
            sign_decision,
            verify_decision_authorization,
        )

        pins = RuntimeAuthorityPins(
            p.project,
            p.cluster,
            p.source_revision,
            'sha256:' + 'e' * 64,
            '1' * 64,
            '2' * 64,
            bytes.fromhex(metadata['pins']['admission']),
            bytes.fromhex(metadata['pins']['transition']),
            metadata['workload_pins']['admission'],
            metadata['workload_pins']['transition'],
        )
        material = request['candidates']
        candidates = tuple(
            DecisionCandidate(item['purpose'], item['name'], bytes.fromhex(item['statement']), deadline)
            for item in material
        )
        require(all(_time(json.loads(c.statement)['expires_at']) == deadline for c in candidates))

        import re

        from app.infrastructure_automation.remote_runtime_measurement import _read_measurement_file

        require(re.fullmatch(r'measurement-[0-9a-f]{64}\.json', request['measurement_name']) is not None)
        measurement_hash = request['measurement_ref']
        require(
            all(
                json.loads(c.statement)['attempt_intent']['measurement_fingerprint'] == measurement_hash
                for c in candidates
            )
        )

        def measurement_current():
            if role == 'decision-write':
                from scripts.devcontainer.worker_authority_delivery import _open_writer, _read_public_install_file

                fd = _open_writer(p.project)
                try:
                    raw = _read_public_install_file(fd, request['measurement_name'], 16384)
                finally:
                    os.close(fd)
            else:
                raw = _read_measurement_file(request['measurement_name'])
            return raw is not None and sha256(raw.strip()).hexdigest() == measurement_hash

        ref = (
            sha256(canonical_statement([sha256(c.statement).hexdigest() for c in candidates])).hexdigest()
            if role == 'decision-write'
            else sha256(candidates[0].statement).hexdigest()
        )
        typed_signer = role in ('admission-sign', 'transition-sign') and 'projection' in request

        def current_projection():
            from app.bootstrap.runtime_decision_operator import decode_projection
            from app.infrastructure_automation.remote_preflight_source import review_remote_source_candidate
            from scripts.devcontainer.runtime_decision_delivery import decision_candidates

            require(typed_signer and os.statvfs('/fixture-source').f_flag & os.ST_RDONLY)
            raw = bytes.fromhex(request['projection'])
            value = json.loads(raw)
            fresh = decode_projection(raw, p, value['scope'], nonce=value['nonce'], now=now())
            require(fresh is not None and fresh.expires_at == deadline)
            require(fresh.scope['measurement_fingerprint'] == measurement_hash)
            source = review_remote_source_candidate('/fixture-source')
            issued = _time(json.loads(candidates[0].statement)['issued_at'])
            require(issued is not None)
            derived = decision_candidates(p, pins, fresh, source, issued=issued, now=now())
            require(
                derived is not None and tuple(c for c in derived if c.purpose == candidates[0].purpose) == candidates
            )
            return True

        if role != 'decision-write' and not typed_signer:
            checked(ref)

        def current():
            if role == 'decision-write':
                checked(ref)
            if typed_signer:
                require(current_projection())
            require(pins_current() and measurement_current())
            for item, candidate in zip(material, candidates, strict=True):
                proof = item['authorization']
                require(
                    verify_decision_authorization(
                        p,
                        candidate,
                        proof,
                        statement_nonce=proof['authorize-statement']['nonce'],
                        delivery_nonce=proof['authorize-delivery']['nonce'],
                        now=now(),
                    )
                )
            return True

        if role == 'decision-write':
            require(
                os.geteuid() == 0
                and not Path('/run/kaori/worker-authority-custody').exists()
                and tuple(c.purpose for c in candidates) == ('admission', 'transition')
            )
            signatures = tuple(bytes.fromhex(item['signature']) for item in material)

            def verify():
                require(current())
                return now()

            require(install_decision_pair(p, pins, candidates, signatures, verify_current=verify))
            send({'kind': 'written'})
        else:
            require(
                os.geteuid() == 1000 and len(candidates) == 1 and candidates[0].purpose == role.removesuffix('-sign')
            )
            signature = sign_decision(p, pins, candidates[0], current=current, clock=now)
            send({'kind': 'signed', 'signature': signature.hex()})
        return

    if role in ('result-sign', 'result-write'):
        from scripts.devcontainer.worker_result_key_delivery import install_result_key, sign_result_key
        from scripts.devcontainer.worker_result_key_transport import decode_authorized_delivery, verify_current_response

        approval = decode_authorized_delivery(bytes.fromhex(request['approval']), p, now=now())
        require(approval is not None and approval.request.context.expires_at == deadline)
        req = approval.request

        def current_context():
            nonce = secrets.token_hex(32)
            send({'kind': 'verify-result-current', 'nonce': nonce})
            fresh = read_packet()
            require(set(fresh) == {'wire'})
            return verify_current_response(bytes.fromhex(fresh['wire']), p, req.context, nonce=nonce, now=now())

        args = dict(
            signing_nonce=req.signing_nonce, delivery_nonce=req.delivery_nonce, current=current_context, clock=now
        )
        if role == 'result-sign':
            require(os.geteuid() == 1000)
            signature = sign_result_key(p, req.context, req.offer, approval.candidate, approval.authorization, **args)
            send({'kind': 'signed', 'signature': signature.hex()})
        else:
            require(os.geteuid() == 0 and not Path('/run/kaori/worker-authority-custody').exists())
            require(
                install_result_key(
                    p,
                    req.context,
                    req.offer,
                    approval.candidate,
                    approval.authorization,
                    bytes.fromhex(request['signature']),
                    **args,
                )
            )
            send({'kind': 'written'})
        return
    raise ValueError('Disposable role refused')


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 2)
        run(sys.argv[1])
    except Exception:
        raise SystemExit('DISPOSABLE_NATIVE_PERSISTED_ROLE_REFUSED') from None
