"""Purpose-separated independent technical witness verification candidate.

No DNS query, policy/privilege reader, key selection, credential use, or
authorization. A future admitted producer must independently establish native
evidence, exact scope and purpose-specific current signing authority.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from ipaddress import IPv4Address

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_context import TechnicalReviewContext
from app.infrastructure_automation.remote_technical_result_binding import TechnicalResultBinding
from app.infrastructure_automation.remote_technical_result_key import qualify_attempt_window
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalReview
from app.infrastructure_automation.source import AutomationPilotDenied

WITNESS_PURPOSES = frozenset({'dns_resolution', 'network_path_policy', 'privileged_identity'})
_HEX = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalWitnessInput:
    wire: bytes
    observer_key: Ed25519PublicKey
    authority_ref: str


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalWitnessAssessment:
    fingerprint: str
    status: str
    execution_authorized: bool = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Independent technical witness is unavailable or unqualified')


def _native_ref(value: object) -> None:
    if type(value) is not str or _HEX.fullmatch(value) is None:
        raise _deny()


def _status(states: list[str], *, observed: str) -> str:
    if 'blocked' in states:
        return 'blocked'
    if 'unknown' in states:
        return 'unknown'
    return observed


def _dns(rows: list, context: TechnicalReviewContext) -> str:
    expected = {(item.asset_id, item.name): item.expected_ipv4 for item in context.dns_requirements}
    if not expected or len(rows) != len(expected):
        raise _deny()
    seen = set()
    states = []
    for row in rows:
        if (
            type(row) is not dict
            or set(row) != {'asset_id', 'name', 'state', 'answers', 'native_evidence_ref'}
            or type(row['asset_id']) is not str
            or type(row['name']) is not str
        ):
            raise _deny()
        identity = (row['asset_id'], row['name'])
        if identity not in expected or identity in seen:
            raise _deny()
        _native_ref(row['native_evidence_ref'])
        addresses = row['answers']
        if (
            type(addresses) is not list
            or len(addresses) > 16
            or any(type(value) is not str for value in addresses)
            or len(set(addresses)) != len(addresses)
        ):
            raise _deny()
        if row['state'] == 'resolved':
            if not addresses:
                raise _deny()
            for value in addresses:
                address = IPv4Address(value)
                if str(address) != value or address.is_unspecified or address.is_multicast or address.is_loopback:
                    raise _deny()
            states.append('observed' if expected[identity] is None or expected[identity] in addresses else 'blocked')
        elif row['state'] in ('failed', 'unknown') and not addresses:
            states.append('blocked' if row['state'] == 'failed' else 'unknown')
        else:
            raise _deny()
        seen.add(identity)
    if seen != set(expected):
        raise _deny()
    return _status(states, observed='observed_resolution')


def _network(rows: list, context: TechnicalReviewContext) -> str:
    topology = assess_technical_topology(context.inventory(), context.topology())
    expected = {
        (item.kind, item.source_asset, item.destination_asset, item.protocol, item.port) for item in topology.peer_paths
    }
    if not expected or len(rows) != len(expected):
        raise _deny()
    seen = set()
    states = []
    fields = ('kind', 'source_asset', 'destination_asset', 'protocol', 'port')
    for row in rows:
        if (
            type(row) is not dict
            or set(row) != set(fields) | {'state', 'native_evidence_ref'}
            or any(type(row[key]) is not str for key in fields[:-1])
            or type(row['port']) is not int
        ):
            raise _deny()
        identity = tuple(row[key] for key in fields)
        if identity not in expected or identity in seen or row['state'] not in ('allowed', 'denied', 'unknown'):
            raise _deny()
        _native_ref(row['native_evidence_ref'])
        states.append({'allowed': 'observed', 'denied': 'blocked', 'unknown': 'unknown'}[row['state']])
        seen.add(identity)
    if seen != expected:
        raise _deny()
    # This is independently observed prospective policy, not live service
    # reachability or remote mutation permission.
    return _status(states, observed='observed_policy')


def _privilege(rows: list, review: RemoteTechnicalReview) -> str:
    expected = {host.asset_id: host.effective_uid for host in review.hosts}
    if len(expected) != 3 or len(rows) != 3:
        raise _deny()
    seen = set()
    states = []
    for row in rows:
        if (
            type(row) is not dict
            or set(row) != {'asset_id', 'effective_uid', 'state', 'privilege_scope', 'native_evidence_ref'}
            or type(row['asset_id']) is not str
            or row['asset_id'] not in expected
            or row['asset_id'] in seen
            or type(row['effective_uid']) is not int
            or row['effective_uid'] != expected[row['asset_id']]
            or row['privilege_scope'] != 'prospective_kubespray_privilege_policy'
            or row['state'] not in ('eligible', 'denied', 'unknown')
        ):
            raise _deny()
        _native_ref(row['native_evidence_ref'])
        states.append({'eligible': 'observed', 'denied': 'blocked', 'unknown': 'unknown'}[row['state']])
        seen.add(row['asset_id'])
    if seen != set(expected):
        raise _deny()
    return _status(states, observed='observed_policy')


def verify_technical_independent_witness(
    witness: TechnicalWitnessInput,
    *,
    purpose: str,
    context: TechnicalReviewContext,
    binding: TechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    review: RemoteTechnicalReview,
    result_fingerprint: str,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> TechnicalWitnessAssessment:
    try:
        qualify_attempt_window(not_before, not_after, now)
        if (
            type(witness) is not TechnicalWitnessInput
            or purpose not in WITNESS_PURPOSES
            or not isinstance(witness.observer_key, Ed25519PublicKey)
            or type(witness.wire) is not bytes
            or not 0 < len(witness.wire) <= 32768
            or type(context) is not TechnicalReviewContext
            or type(binding) is not TechnicalResultBinding
            or type(review) is not RemoteTechnicalReview
        ):
            raise _deny()
        _native_ref(witness.authority_ref)
        _native_ref(result_fingerprint)
        context_ref = context.fingerprint(targets)
        if binding.target_review_fingerprint != context_ref:
            raise _deny()
        envelope = json.loads(witness.wire)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != witness.wire
        ):
            raise _deny()
        payload, signature = envelope['payload'], envelope['signature']
        if (
            type(payload) is not dict
            or set(payload)
            != {
                'schema',
                'purpose',
                'binding',
                'result_fingerprint',
                'context_fingerprint',
                'authority_ref',
                'issued_at',
                'expires_at',
                'observations',
            }
            or payload['schema'] != 'kaori.automation.technical_independent_witness.v1'
            or payload['purpose'] != purpose
            or canonical_statement({'binding': payload['binding']})
            != canonical_statement({'binding': binding.statement()})
            or payload['result_fingerprint'] != result_fingerprint
            or payload['context_fingerprint'] != context_ref
            or payload['authority_ref'] != witness.authority_ref
            or type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
            or type(payload['observations']) is not list
            or not 1 <= len(payload['observations']) <= 24
        ):
            raise _deny()
        issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
        if not not_before <= issued <= now < expires <= not_after or not verify_statement(
            canonical_statement(payload),
            issued_at=issued,
            expires_at=expires,
            signature=bytes.fromhex(signature),
            verification_key=witness.observer_key,
            now=now,
        ):
            raise _deny()
        rows = payload['observations']
        if purpose == 'dns_resolution':
            status = _dns(rows, context)
        elif purpose == 'network_path_policy':
            status = _network(rows, context)
        else:
            status = _privilege(rows, review)
        return TechnicalWitnessAssessment(sha256(witness.wire).hexdigest(), status)
    except Exception:
        raise _deny() from None
