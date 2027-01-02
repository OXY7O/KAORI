"""Fixed public native dispatch and exact phase qualification.

A typed candidate on this wire is not an observation or an approval authority.
A protected native job must independently read current committed actor decisions,
native sources and lifecycle identity. No root credential, private key, signing
callback, or general native operation is accepted here.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from hashlib import sha256

from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_five_key_review as cohort
from scripts.devcontainer import native_provider_key_plan as provider
from scripts.devcontainer import native_vmware_authority_key as authority
from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.combined_vmware_network_source import VMwareMember, VMwareSource, _members
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_public_review_primitives import _scope_valid
from scripts.devcontainer.portable_native_setup_display import _utc

SCHEMA = 'kaori.automation.native_five_key_dispatch.v1'
LIMIT = 65536


def _deny():
    return ValueError('Protected public five-key dispatch refused; preserve exact attempt')


@dataclass(frozen=True, slots=True, repr=False)
class NativeFiveKeyDispatch:
    prepared: cohort.PreparedFiveKeyOffer
    approval_wire: bytes
    lifecycle_ref: str
    packet: bytes
    fingerprint: str


def _decode_hex(value, *, limit):
    if type(value) is not str or not 0 < len(value) <= 2 * limit:
        raise _deny()
    raw = bytes.fromhex(value)
    if raw.hex() != value:
        raise _deny()
    return raw


def _approval(data, decision, *, ref, now=None):
    if (
        type(decision) is not dict
        or set(decision)
        != {
            'scope',
            'offer_fingerprint',
            'intent_fingerprint',
            'independent_owner_ref',
            'owner_decision',
            'checker_decision',
            *offer.FLAGS,
            *offer.decision_fields(data),
        }
        or decision['scope'] != data['scope']
        or decision['offer_fingerprint'] != ref
        or decision['intent_fingerprint'] != data['intent_fingerprint']
        or decision['independent_owner_ref'] != data['independent_owner_ref']
        or not all(offer._hex(decision[k]) for k in ('owner_decision', 'checker_decision'))
        or decision['owner_decision'] == decision['checker_decision']
        or any(decision[k] is not False for k in offer.FLAGS)
    ):
        raise _deny()
    if now is None and offer.decision_fields(data):
        raise _deny()
    if now is not None:
        offer.qualify_operation_window(data, decision, now=now)
    return canonical(decision)


def qualify_dispatch_packet(packet, *, scope, owner_pin, offer_fingerprint, lifecycle_ref, now):
    """Reconstruct candidate typed intent, not a substitute for native readback.

    The caller independently obtains the expected scope, installed owner,
    committed offer reference and private lifecycle identity. The packet
    cannot pick any of those authorities or extend the actual offer clock.
    """
    try:
        if (
            type(packet) is not bytes
            or not 0 < len(packet) <= LIMIT
            or not _scope_valid(scope)
            or type(owner_pin) is not bytes
            or len(owner_pin) != 32
            or not offer._hex(offer_fingerprint)
            or not offer._hex(lifecycle_ref)
        ):
            raise _deny()
        value = json.loads(packet)
        if (
            type(value) is not dict
            or canonical(value) != packet
            or set(value)
            != {
                'schema',
                'lifecycle_ref',
                'owner_pin',
                'network_source',
                'intent_wire',
                'offer_wire',
                'approval',
                *offer.FLAGS,
            }
            or value['schema'] != SCHEMA
            or value['lifecycle_ref'] != lifecycle_ref
            or value['owner_pin'] != owner_pin.hex()
            or any(value[f] is not False for f in offer.FLAGS)
        ):
            raise _deny()
        raw = _decode_hex(value['offer_wire'], limit=offer.LIMIT)
        public = offer.parse_key_offer(raw, now=now)
        if sha256(raw).hexdigest() != offer_fingerprint or public['scope'] != asdict(scope):
            raise _deny()
        approval_wire = _approval(public, value['approval'], ref=offer_fingerprint, now=now)
        typed_wire = _decode_hex(value['intent_wire'], limit=16384)
        body = json.loads(typed_wire)
        if (
            type(body) is not dict
            or canonical(body) != typed_wire
            or sha256(typed_wire).hexdigest() != public['intent_fingerprint']
            or body['scope'] != asdict(scope)
            or body['keys'] != list(offer.KEYS)
            or body['issued_at'] != public['issued_at']
            or body['expires_at'] != public['expires_at']
            or body.get('approval_expires_at') != public.get('approval_expires_at')
        ):
            raise _deny()
        candidate = value['network_source']
        if type(candidate) is not dict or type(candidate.get('members')) is not list:
            raise _deny()
        source = VMwareSource(**dict(candidate, members=tuple(VMwareMember(**m) for m in candidate['members'])))
        if (
            canonical(asdict(source)) != canonical(candidate)
            or _members(source.members) != source.members
            or source.source_fingerprint != public['network_source_fingerprint']
        ):
            raise _deny()
        plan = authority.VMwareAuthorityKeyPlan(
            scope,
            source,
            owner_pin,
            public['independent_owner_ref'],
            'kaori-native-network-owner-' + scope.project.removeprefix('kaori-dev-fresh-vscode-'),
            _utc(public['issued_at']),
            _utc(public['expires_at']),
            body['authority_plan_fingerprint'],
            _utc(public['approval_expires_at']) if 'approval_expires_at' in public else None,
        )
        authority.authority_key_approval_payload(plan)
        if type(body['assets']) is not list or type(body['bindings']) is not list or len(body['bindings']) != 10:
            raise _deny()
        assets = tuple(body['assets'])
        rows = {}
        for row in body['bindings']:
            if type(row) is not dict or set(row) != {'purpose', 'asset', 'binding'}:
                raise _deny()
            key = (row['purpose'], row['asset'])
            if key in rows or type(row['binding']) is not dict:
                raise _deny()
            rows[key] = LocalSourceBinding(**row['binding'])
        intent = cohort.prepare_five_key_review(
            read_authority_plan=lambda: plan,
            read_assets=lambda: assets,
            read_binding=lambda purpose, asset: rows[purpose, asset],
            clock=lambda: now,
        )
        # The typed wire and redacted offer must be byte-identical. This
        # synthetic deployment shape reconstructs the reviewed public bytes;
        # actual deployment/role currentness belongs to protected read ports.
        presentation = {
            k: public[k] for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
        }
        presentation.update(cluster_id=scope.cluster, expires_at=public['expires_at'])
        if (
            cohort.public_intent_wire(intent) != typed_wire
            or offer.build_key_offer(intent, presentation, now=now, legacy_binding=public.get('legacy_custody_binding'))
            != raw
        ):
            raise _deny()
        return NativeFiveKeyDispatch(
            cohort.PreparedFiveKeyOffer(intent, raw), approval_wire, lifecycle_ref, packet, sha256(packet).hexdigest()
        )
    except Exception:
        raise _deny() from None


def build_dispatch_packet(prepared, approval, *, lifecycle_ref, now):
    """Encode only redacted typed identities and independently committed decision references."""
    if type(prepared) is not cohort.PreparedFiveKeyOffer:
        raise _deny()
    plan = prepared.intent.authority_plan
    raw = canonical(
        dict(
            schema=SCHEMA,
            lifecycle_ref=lifecycle_ref,
            owner_pin=plan.deployment_owner.hex(),
            network_source=asdict(plan.source),
            intent_wire=cohort.public_intent_wire(prepared.intent).hex(),
            offer_wire=prepared.offer_wire.hex(),
            approval=approval,
            **{f: False for f in offer.FLAGS},
        )
    )
    decoded = qualify_dispatch_packet(
        raw,
        scope=plan.scope,
        owner_pin=plan.deployment_owner,
        offer_fingerprint=sha256(prepared.offer_wire).hexdigest(),
        lifecycle_ref=lifecycle_ref,
        now=now,
    )
    if decoded.prepared != prepared:
        raise _deny()
    return raw


def lifecycle_payload(decoded):
    """One immutable host attestation, never a general signing statement."""
    if type(decoded) is not NativeFiveKeyDispatch:
        raise _deny()
    p = decoded.prepared.intent.authority_plan
    return dict(
        schema='kaori.automation.native_five_key_lifecycle.v1',
        scope=asdict(p.scope),
        owner_pin=p.deployment_owner.hex(),
        packet_fingerprint=decoded.fingerprint,
        offer_fingerprint=sha256(decoded.prepared.offer_wire).hexdigest(),
        intent_fingerprint=decoded.prepared.intent.fingerprint,
        approval_fingerprint=sha256(decoded.approval_wire).hexdigest(),
        lifecycle_ref=decoded.lifecycle_ref,
        issued_at=p.issued_at.isoformat(),
        expires_at=p.expires_at.isoformat(),
        **{flag: False for flag in offer.FLAGS},
    )


def qualify_dispatch_phase(
    *,
    packet,
    phase,
    payload,
    scope,
    owner_pin,
    offer_fingerprint,
    lifecycle_ref,
    read_current_dispatch,
    read_native_authority,
    read_lifecycle_ref,
    clock,
):
    """Qualify only the exact public phase body under independent current reads.

    This creates no signature. A host signer must also hold its exact,
    write-once protected phase claim; an actual native root lifecycle must
    independently verify target absence and retirement.
    """
    try:

        def current():
            if read_lifecycle_ref() != lifecycle_ref or read_current_dispatch() != packet:
                raise _deny()
            return qualify_dispatch_packet(
                packet,
                scope=scope,
                owner_pin=owner_pin,
                offer_fingerprint=offer_fingerprint,
                lifecycle_ref=lifecycle_ref,
                now=clock(),
            )

        decoded = current()
        intent = decoded.prepared.intent
        plan = intent.authority_plan
        native = read_native_authority()
        if phase == 'authority':
            if native is not None:
                raise _deny()  # Never resume or overwrite an existing native key.
            expected = authority.authority_key_approval_payload(plan)
        elif phase == 'provider':
            native_ref = sha256(
                canonical(dict(cluster=scope.cluster, mount=plan.mount, key=authority.KEY, version=1))
            ).hexdigest()
            if (
                type(native) is not NetworkPolicyAuthority
                or native.authority_ref != native_ref
                or native.source_fingerprint != plan.source.source_fingerprint
                or native.public_key == owner_pin
            ):
                raise _deny()
            native.public_payload()
            rows = {(purpose, asset): binding for purpose, asset, binding in intent.bindings}
            provider_plan = provider.prepare_provider_key_batch(
                scope=scope,
                assets=intent.assets,
                read_scope=lambda: scope,
                read_assets=lambda: intent.assets,
                read_owner_key=lambda: owner_pin,
                read_binding=lambda purpose, asset: rows[purpose, asset],
                read_network_authority=lambda: native,
                clock=clock,
                issued_at=plan.issued_at,
                expires_at=plan.expires_at,
                approval_expires_at=plan.approval_expires_at,
            )
            expected = provider.provider_key_approval_payload(provider_plan)
        else:
            raise _deny()
        exact = canonical(expected)
        if type(payload) is not bytes or payload != exact or read_native_authority() != native or current() != decoded:
            raise _deny()
        return exact
    except Exception:
        raise _deny() from None
