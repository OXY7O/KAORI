"""Exact v4 native paired metadata capture replay and authenticated registry proofs.

Host collects only ordered projected metadata. The appointed isolated observer
independently replays it against the current protected owner projection and
fixed accepted release pair, never signs a caller-supplied digest.
"""

from __future__ import annotations

import json
from datetime import timedelta

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_transport import _bytes, _data, _obj
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer import worker_authority_observation as obs
from scripts.devcontainer import worker_combined_technical_decisions as decisions
from scripts.devcontainer.worker_authority_principals import (
    RoleProof,
    observer_content_ref,
    registry_content_ref,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_combined_technical_authority import qualify_combined_native_pins
from scripts.devcontainer.worker_combined_technical_decision_transport import _observation, _projection
from scripts.devcontainer.worker_evidence_producer import _decode, encode_result, prove_qualification

MAX_PAIR = 350000


def _deny():
    return ValueError('Protected combined paired observation refused')


def registry_pair(raw, p, release, selected, *, worker_nonce, ee_nonce, now):
    try:
        row = json.loads(raw)
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= 65536
            or type(row) is not dict
            or set(row) != {'worker', 'ee'}
            or canonical_statement(row) != raw
            or worker_nonce == ee_nonce
            or not all(_digest(n) for n in (worker_nonce, ee_nonce))
        ):
            return None
        wp, worker = _decode(_bytes(row['worker'], maximum=32768), 'provenance')
        ep, ee = _decode(_bytes(row['ee'], maximum=32768), 'provenance')
        if worker.release != release or ee.release != selected or release == selected:
            return None
        for proof, value, nonce in ((wp, worker, worker_nonce), (ep, ee, ee_nonce)):
            if not value.verified_at <= now < value.expires_at or not verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='provenance',
                operation='verify-registry',
                content_ref=registry_content_ref(value),
                nonce=nonce,
                now=now,
            ):
                return None
        return wp, worker, ep, ee
    except Exception:
        return None


def pair_scope(req):
    return {
        'selected_digest': req.target.execution_environment_digest,
        'request_fingerprint': req.decision.request.request_fingerprint,
        'acknowledgement_fingerprint': req.decision.acknowledgement_fingerprint,
        'acknowledged_at': req.decision.acknowledged_at,
        'expires_at': min(req.decision.expires_at, req.target.expires_at),
    }


def paired_request(owner_nonce, owner_reply, registry, worker_nonce, ee_nonce, observer_nonce, capture):
    if (
        not all(_digest(n) for n in (owner_nonce, worker_nonce, ee_nonce, observer_nonce))
        or len({owner_nonce, worker_nonce, ee_nonce, observer_nonce}) != 4
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_paired_observation_request.v1',
            'owner_nonce': owner_nonce,
            'owner_reply': owner_reply.hex(),
            'registry': registry.hex(),
            'worker_nonce': worker_nonce,
            'ee_nonce': ee_nonce,
            'observer_nonce': observer_nonce,
            'capture': capture,
        }
    )


def observation_wire(observation):
    return canonical_statement(
        {'schema': 'kaori.automation.combined_paired_observation.v1', 'observation': _data(observation)}
    )


def decode_observation(raw):
    try:
        value = _observation(
            _obj(raw, {'observation'}, limit=180000, schema='kaori.automation.combined_paired_observation.v1')[
                'observation'
            ]
        )
        return value if observation_wire(value) == raw else None
    except Exception:
        return None


def approve_pair(raw, p, pins, roots, scope, observer, *, release, selected, now):
    try:
        row = _obj(
            raw,
            {'owner_nonce', 'owner_reply', 'registry', 'worker_nonce', 'ee_nonce', 'observer_nonce', 'capture'},
            limit=MAX_PAIR,
            schema='kaori.automation.combined_paired_observation_request.v1',
        )
        if observer.public_key().public_bytes_raw() != p.observer_key:
            return None
        owner_reply = _bytes(row['owner_reply'], maximum=65536)
        registry = _bytes(row['registry'], maximum=65536)
        req = _projection(p, scope, row['owner_nonce'], owner_reply, now)
        if (
            req is None
            or req.target.execution_environment_digest != selected.manifest_digest
            or paired_request(
                row['owner_nonce'],
                owner_reply,
                registry,
                row['worker_nonce'],
                row['ee_nonce'],
                row['observer_nonce'],
                row['capture'],
            )
            != raw
        ):
            return None
        values = registry_pair(
            registry, p, release, selected, worker_nonce=row['worker_nonce'], ee_nonce=row['ee_nonce'], now=now
        )
        if values is None:
            return None
        wp, worker, ep, ee = values
        pair = obs.replay_paired_observer(p.project, release, ee, row['capture'], scope=pair_scope(req), now=now)
        if pair is None:
            return None
        selector = decisions.combined_observation_selector(req)
        nonce = row['observer_nonce']
        expiry = min(
            pair.measured_at + timedelta(seconds=60),
            req.decision.expires_at,
            req.target.expires_at,
            worker.expires_at,
            ee.expires_at,
            *(_timestamp(json.loads(proof.statement)['expires_at']) for proof in (wp, ep)),
        )
        statement = role_statement(
            p,
            role='observer',
            operation='observe-worker-ee',
            content_ref=observer_content_ref(selector, pair),
            nonce=nonce,
            issued_at=now,
            expires_at=expiry,
        )
        result = decisions.NativeCombinedObservation(
            pair,
            worker,
            ee,
            RoleProof(statement, observer.sign(statement), nonce),
            nonce,
            (wp, ep),
            (row['worker_nonce'], row['ee_nonce']),
        )
        native = qualify_combined_native_pins(p, pins, roots)
        decisions._measurement_inputs(p, native, req, result, now=now, read_current=lambda: (req.decision, req.target))
        return req, result
    except Exception:
        return None


def issue_registry_pair(p, key, worker, ee, *, release, selected, worker_nonce, ee_nonce, now):
    if worker.release != release or ee.release != selected or release == selected or worker_nonce == ee_nonce:
        raise _deny()
    wp = prove_qualification(p, key, role='provenance', value=worker, nonce=worker_nonce, now=now)
    ep = prove_qualification(p, key, role='provenance', value=ee, nonce=ee_nonce, now=now)
    raw = canonical_statement({'worker': encode_result(wp, worker).hex(), 'ee': encode_result(ep, ee).hex()})
    if registry_pair(raw, p, release, selected, worker_nonce=worker_nonce, ee_nonce=ee_nonce, now=now) is None:
        raise _deny()
    return raw
