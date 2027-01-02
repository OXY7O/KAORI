"""One explicit, signed existing-Development custody selection for a five-key offer.

Publication selects a previously approved local OS custodian independently of
the later running profile. The two App actors must review this exact selection;
this public signed statement alone cannot dispatch recovery or create a key.
"""

from __future__ import annotations

import json
from hashlib import sha256

from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

FILE = 'legacy-custody-selection.json'
SCHEMA = 'kaori.automation.existing_development_custody_selection.v1'
MODE = offer.LEGACY_MODE
LIMIT = 4096


def _deny():
    return ValueError('Explicit existing Development custody selection unavailable or changed')


def payload(offer_wire, *, permit_ref, owner_pin, subject_ref, now):
    data = offer.parse_key_offer(offer_wire, now=now)
    binding = data.get('legacy_custody_binding')
    if binding is None or binding['operator_subject_ref'] != subject_ref or binding['permit_ref'] != permit_ref:
        raise _deny()
    if (
        not all(offer._hex(v) for v in (permit_ref, subject_ref))
        or type(owner_pin) is not bytes
        or len(owner_pin) != 32
    ):
        raise _deny()
    return dict(
        schema=SCHEMA,
        mode=MODE,
        scope=data['scope'],
        offer_fingerprint=sha256(offer_wire).hexdigest(),
        deployment_ref=data['deployment_ref'],
        deployment_evidence_ref=data['deployment_evidence_ref'],
        owner_pin=owner_pin.hex(),
        permit_ref=permit_ref,
        operator_subject_ref=subject_ref,
        subject_approval_ref=binding['subject_approval_ref'],
        source_owner_id=data['source_owner_id'],
        checker_id=data['checker_id'],
        recovery_quorum=3,
        independent_native_roster=False,
        local_operator_may_hold_original_shares=True,
        issued_at=data['issued_at'],
        **({'approval_expires_at': data['approval_expires_at']} if 'approval_expires_at' in data else {}),
        expires_at=data['expires_at'],
        **{f: False for f in offer.FLAGS},
    )


def qualify_wire(raw, offer_wire, *, now, owner_pin=None, permit_ref=None):
    """Canonical public shape; cryptographic verification remains App and native host."""
    try:
        row = json.loads(raw)
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= LIMIT
            or canonical(row) != raw
            or set(row) != {'schema', 'payload', 'signature', *offer.FLAGS}
            or row['schema'] != SCHEMA
            or any(row[f] is not False for f in offer.FLAGS)
            or type(row['signature']) is not str
            or len(row['signature']) != 128
            or bytes.fromhex(row['signature']).hex() != row['signature']
        ):
            raise _deny()
        p = row['payload']
        pin = bytes.fromhex(p['owner_pin']) if owner_pin is None else owner_pin
        if canonical(p) != canonical(
            payload(
                offer_wire,
                permit_ref=p['permit_ref'] if permit_ref is None else permit_ref,
                owner_pin=pin,
                subject_ref=p['operator_subject_ref'],
                now=now,
            )
        ):
            raise _deny()
        return p
    except Exception:
        raise _deny() from None


def verify_selection(raw, offer_wire, *, owner_pin, now, permit_ref=None):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        qualified = qualify_wire(raw, offer_wire, now=now, owner_pin=owner_pin, permit_ref=permit_ref)
        Ed25519PublicKey.from_public_bytes(owner_pin).verify(
            bytes.fromhex(json.loads(raw)['signature']), canonical(qualified)
        )
        return qualified
    except Exception:
        raise _deny() from None


def signed_selection(offer_wire, *, permit_ref, owner_pin, subject_ref, now, sign):
    if not offer.decision_open(offer.parse_key_offer(offer_wire, now=now), now=now):
        raise _deny()
    value = payload(offer_wire, permit_ref=permit_ref, owner_pin=owner_pin, subject_ref=subject_ref, now=now)
    signature = sign(canonical(value))
    if type(signature) is not bytes or len(signature) != 64:
        raise _deny()
    raw = canonical(dict(schema=SCHEMA, payload=value, signature=signature.hex(), **{f: False for f in offer.FLAGS}))
    verify_selection(raw, offer_wire, owner_pin=owner_pin, now=now, permit_ref=permit_ref)
    return raw


def subject_approval_ref(*, scope, permit_ref, source_selection_wire, subject_ref):
    """Exact preselection decision reference, before the short review offer is minted."""
    from scripts.devcontainer.portable_native_setup_display import _scope

    _scope(scope)
    if (
        not all(offer._hex(v) for v in (permit_ref, subject_ref))
        or type(source_selection_wire) is not bytes
        or not 0 < len(source_selection_wire) <= 4096
    ):
        raise _deny()
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.existing_development_custody_subject_selection.v1',
                mode=MODE,
                scope=scope,
                permit_ref=permit_ref,
                source_selection_ref=sha256(source_selection_wire).hexdigest(),
                operator_subject_ref=subject_ref,
                **{flag: False for flag in offer.FLAGS},
            )
        )
    ).hexdigest()
