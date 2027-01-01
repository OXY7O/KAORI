"""Pure host/operator bridge for one independently committed DNS policy.

The stock portable image uses only stdlib/OpenSSL. The exact dedicated native
role independently reconstructs the typed intent and policy before signing.
No arbitrary approval, fingerprint, policy or generic signature is accepted.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from hashlib import sha256

from scripts.devcontainer import native_dns_policy_input_offer as offer
from scripts.devcontainer import native_dns_policy_stock_review as stock
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _utc
from scripts.devcontainer.portable_technical_witness_install import CompletedTechnicalCustody, PriorCustody
from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES, qualify_public_handoff

_ROLES = {
    'technical-appointment': 'appointment',
    'technical-dns-policy': 'dns-policy',
    'technical-dns': 'witness:dns_resolution',
    'technical-network': 'witness:network_path_policy',
    'technical-privilege': 'witness:privileged_identity',
    'technical-clock': 'witness:independent_clock_reference',
}
_INTENT_SCHEMA = 'kaori.automation.native_preinstall_dns_policy_intent.v1'
_PACKET = {
    'scope',
    'statement',
    'review_fingerprint',
    'intent_fingerprint',
    'custody',
    'owner',
    'source',
    'catalog_fingerprint',
    'context',
    'targets',
    'scope_expires_at',
}


def _deny():
    return ValueError('Current protected stock DNS approval unavailable or changed')


def _record(value):
    if type(value) is not dict or set(value) != {'origin', 'intake', 'proof', 'prior', 'pins'}:
        raise _deny()
    prior = value['prior']
    if type(prior) is not dict or set(prior) != {'workloads', 'roots'}:
        raise _deny()
    return CompletedTechnicalCustody(
        value['origin'],
        bytes.fromhex(value['intake']),
        bytes.fromhex(value['proof']),
        PriorCustody(tuple(prior['workloads']), tuple(prior['roots'])),
        tuple(tuple(row) for row in value['pins']),
    )


def _record_wire(record):
    return dict(
        origin=record.origin,
        intake=record.intake.hex(),
        proof=record.proof.hex(),
        prior=asdict(record.prior),
        pins=[list(row) for row in record.pins],
    )


def qualify_approval(request, approved, *, now):
    from scripts.devcontainer.managed_native_owner_host_review import _qualify_approved_dns_context

    packet = request['base_packet']
    deployment = packet['deployment']
    raw, wire, decision = _qualify_approved_dns_context(
        approved,
        scope=request['scope'],
        fingerprint=sha256(bytes.fromhex(approved['offer_wire'])).hexdigest(),
        source_owner_id=deployment['source_owner_id'],
        checker_id=deployment['checker_id'],
        deployment_ref=deployment['deployment_ref'],
        now=now,
    )
    data = offer.parse_input_offer(raw, now=now)
    signed = stock.qualify_selection(request['selection'], scope=request['scope'], now=now)
    declaration = json.loads(wire)
    statement = bytes.fromhex(declaration['review_statement'])
    policy = json.loads(statement)
    policy_ref = sha256(
        canonical(
            dict(
                schema='kaori.automation.explicit_provider_dns_policy_declaration.v1',
                offer_fingerprint=sha256(raw).hexdigest(),
                provider_policy_reference=declaration['provider_policy_reference'],
                requirements=declaration['requirements'],
                source_owner_id=data['source_owner_id'],
            )
        )
    ).hexdigest()
    expected_policy = dict(
        schema='kaori.automation.combined_provider_dns_policy.v1',
        purpose='independently_reviewed_provider_dns_policy',
        connection_id=request['scope']['connection_id'],
        base_context_fingerprint=packet['fingerprint'],
        provider_policy_ref=policy_ref,
        requirements=declaration['requirements'],
        issued_at=request['issued_at'],
        expires_at=request['expires_at'],
        execution_authorized=False,
        mutation_authorized=False,
    )
    if (
        canonical(policy) != statement
        or policy != expected_policy
        or declaration['provider_policy_ref'] != policy_ref
        or data['base_context_fingerprint'] != packet['fingerprint']
        or data['targets'] != packet['targets']
        or data['registration_fingerprint'] != signed['registration_fingerprint']
        or data['catalog_fingerprint'] != signed['payload']['catalog_fingerprint']
        or data['owner_public_key'] != request['selection']['owner_public_key']
        or any(
            data[k] != deployment[k]
            for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
        )
        or data['issued_at'] != request['issued_at']
        or data['expires_at'] != request['expires_at']
    ):
        raise _deny()
    return raw, declaration, decision


def build_stock_role_packet(request, approved, custody, *, dns_metadata, now):
    try:
        request = stock.qualify_request(request, now=now)
        raw, declared, decision = qualify_approval(request, approved, now=now)
        signed = stock.qualify_selection(request['selection'], scope=request['scope'], now=now)
        basis = stock.derive_offer_basis(request, signed, custody, dns_metadata=dns_metadata)
        if (
            offer.build_input_offer_from_base_packet(
                basis=basis,
                packet=request['base_packet'],
                issued_at=_utc(request['issued_at']),
                expires_at=_utc(request['expires_at']),
                now=now,
            )
            != raw
        ):
            raise _deny()
        public = qualify_public_handoff(
            custody.intake,
            custody.proof,
            project=request['scope']['project'],
            cluster=request['scope']['cluster'],
            source=custody.origin,
            image=request['scope']['image'],
        )
        pins = {_ROLES[p]: dict(public_key=key, authority_ref=ref) for p, key, ref in custody.pins}
        pins['provider:dns_resolution'] = dns_metadata
        if len({v['public_key'] for v in pins.values()}) != 7 or len({v['authority_ref'] for v in pins.values()}) != 7:
            raise _deny()
        owner = basis['owner_public_key']
        excluded = sorted(custody.prior.roots)
        intent = sha256(
            canonical(
                dict(
                    schema=_INTENT_SCHEMA,
                    scope=request['scope'],
                    review_fingerprint=declared['review_fingerprint'],
                    owner_public_key=owner,
                    excluded_keys=excluded,
                    custody_origin=custody.origin,
                    custody_fingerprint=basis['custody_fingerprint'],
                    prior_custody_fingerprint=basis['prior_custody_fingerprint'],
                    native_pins=pins,
                    workload_public_sha256=public.workloads[TECHNICAL_PURPOSES.index('technical-dns-policy')],
                    source_fingerprint=basis['source_fingerprint'],
                    catalog_fingerprint=basis['catalog_fingerprint'],
                    execution_authorized=False,
                    mutation_authorized=False,
                )
            )
        ).hexdigest()
        packet = dict(
            scope=request['scope'],
            statement=declared['review_statement'],
            review_fingerprint=declared['review_fingerprint'],
            intent_fingerprint=intent,
            custody=_record_wire(custody),
            owner=dict(public_key=owner, excluded_keys=excluded),
            source=dict(purpose='dns_resolution', pin=dns_metadata, source_fingerprint=basis['source_fingerprint']),
            catalog_fingerprint=basis['catalog_fingerprint'],
            context=request['base_packet']['context'],
            targets=request['base_packet']['targets'],
            scope_expires_at=request['expires_at'],
        )
        return json.loads(canonical(packet))
    except Exception:
        raise _deny() from None


def require_stock_approval(request, approved, packet, *, now):
    """Derive, never echo, the role reply from fresh committed approval.

    The caller independently rereads actual protected native metadata,
    custody and source receipts; this check binds the same frozen packet.
    """
    try:
        if type(packet) is not dict or set(packet) != _PACKET:
            raise _deny()
        rebuilt = build_stock_role_packet(
            request, approved, _record(packet['custody']), dns_metadata=packet['source']['pin'], now=now
        )
        if rebuilt != packet:
            raise _deny()
        return dict(
            intent_fingerprint=rebuilt['intent_fingerprint'],
            policy_approval=rebuilt['review_fingerprint'],
            signing_approval=rebuilt['intent_fingerprint'],
            claim_fingerprint=rebuilt['intent_fingerprint'],
        )
    except Exception:
        raise _deny() from None


def approval_binding(request, approved, packet, *, now):
    """Public immutable decision refs for host claim and same-registration adoption."""
    require_stock_approval(request, approved, packet, now=now)
    raw, declared, decision = qualify_approval(request, approved, now=now)
    return dict(
        offer_fingerprint=sha256(raw).hexdigest(),
        declaration_fingerprint=decision['declaration_fingerprint'],
        owner_decision=decision['owner_decision'],
        checker_decision=decision['checker_decision'],
        approval_fingerprint=sha256(canonical(decision)).hexdigest(),
        packet_fingerprint=sha256(canonical(packet)).hexdigest(),
    )
