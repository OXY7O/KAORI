"""Protected managed-owner package review and installation operation.

The existing host service must provide an independently selected signed
catalog and native pin read ports. Review preparation is read-only. Only the
separately recorded exact owner approval signs and dispatches a public
package. The browser never supplies keys, endpoints or a generic command.
This source defines the operation, not a live service or an App route.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from hashlib import sha256

from scripts.devcontainer import combined_native_review_offer as offer
from scripts.devcontainer import combined_native_setup_owner_transport as transport
from scripts.devcontainer.combined_native_host_package_signer import (
    bind_verified_native_package_fingerprint,
    sign_approved_native_installation_package,
)
from scripts.devcontainer.combined_native_setup_launch import canonical


def _deny():
    return ValueError('Managed native setup owner approval or installation incomplete')


@dataclass(frozen=True, slots=True, repr=False)
class NativeSetupOwnerPackageReview:
    prepared_request: bytes
    intent_wire: bytes
    intent_fingerprint: str
    registered_count: int
    unavailable_count: int
    offer_wire: bytes | None = None

    def presentation(self):
        return {
            'state': 'approval_required',
            'registered_count': self.registered_count,
            'unavailable_count': self.unavailable_count,
            'execution_authorized': False,
            'mutation_authorized': False,
            'full_preflight_verified': False,
        }


def _current_catalog(request, ports, read_catalog, clock):
    transport._qualify_request(request)
    transport._current(request, ports, clock)
    raw = read_catalog()
    if (
        type(raw) is not bytes
        or raw.hex() != request['catalog_wire']
        or sha256(raw).hexdigest() != request['catalog_fingerprint']
    ):
        raise _deny()
    transport._current(request, ports, clock)
    return raw


def prepare_owner_package_review(request, *, ports, read_catalog, clock, read_deployment=None):
    """One read-only reviewed public intent; no signature or role installation."""
    try:
        if request.get('phase') != 'prepare-package':
            raise _deny()
        exact = json.loads(canonical(request))
        catalog = _current_catalog(exact, ports, read_catalog, clock)
        wire = None
        if read_deployment is None:
            raw = transport.invoke_native_setup_operator(exact, ports=ports, clock=clock)
        else:
            raw = transport.invoke_native_setup_operator(
                exact, ports=ports, clock=clock, read_deployment=read_deployment
            )
            fingerprint = raw.get('offer_fingerprint')
            raw = {k: v for k, v in raw.items() if k != 'offer_fingerprint'}
            wire = offer.build_review_offer(exact, raw, read_deployment(), now=clock())
            if sha256(wire).hexdigest() != fingerprint:
                raise _deny()
        result = transport.qualify_owner_operation_result(exact, raw)
        if canonical(request) != canonical(exact) or _current_catalog(exact, ports, read_catalog, clock) != catalog:
            raise _deny()
        return NativeSetupOwnerPackageReview(
            canonical(exact),
            bytes.fromhex(result['intent_wire']),
            result['intent_fingerprint'],
            result['registered_count'],
            result['unavailable_count'],
            wire,
        )
    except Exception:
        raise _deny() from None


def install_owner_approved_package(review, *, ports, read_catalog, clock, read_owner_approval=None):
    """Sign exactly the current independently approved review and install once.

    No approval callback is fabricated from a fingerprint returned by the
    operator. The host owner service must already have recorded its decision.
    Any ambiguous signature/phase is preserved, never silently retried.
    """
    try:
        if type(review) is not NativeSetupOwnerPackageReview or type(review.prepared_request) is not bytes:
            raise _deny()
        prepared = json.loads(review.prepared_request)
        if prepared['phase'] != 'prepare-package' or canonical(prepared) != review.prepared_request:
            raise _deny()
        transport.qualify_owner_operation_result(
            prepared,
            dict(
                review.presentation(),
                intent_wire=review.intent_wire.hex(),
                intent_fingerprint=review.intent_fingerprint,
            ),
        )
        catalog = _current_catalog(prepared, ports, read_catalog, clock)

        def approved_intent():
            if review.offer_wire is None and ports.read_intent_approval() != review.intent_fingerprint:
                raise _deny()
            if review.offer_wire is not None:
                if not callable(read_owner_approval):
                    raise _deny()
                data = offer.parse_review_offer(review.offer_wire, now=clock())
                fingerprint = sha256(review.offer_wire).hexdigest()
                record = read_owner_approval(fingerprint)
                if (
                    type(record) is not dict
                    or record.get('schema') != 'kaori.automation.native_source_owner_approval.v1'
                    or record.get('purpose') != offer.PURPOSE
                    or record.get('state') != 'approved'
                    or record.get('actor_id') != data['source_owner_id']
                    or record.get('offer_fingerprint') != fingerprint
                    or record.get('intent_fingerprint') != review.intent_fingerprint
                    or record.get('catalog_fingerprint') != prepared['catalog_fingerprint']
                    or record.get('scope') != prepared['scope']
                    or data['scope'] != prepared['scope']
                    or record.get('deployment_ref') != data['deployment_ref']
                    or record.get('deployment_evidence_ref') != data['deployment_evidence_ref']
                    or record.get('expires_at') != data['expires_at']
                    or any(record.get(k) is not False for k in offer.FLAGS)
                ):
                    raise _deny()
            return review.intent_fingerprint

        def current():
            if _current_catalog(prepared, ports, read_catalog, clock) != catalog:
                raise _deny()
            approved_intent()

        current()
        signer_ports = dict(
            read_scope=ports.read_scope,
            read_owner_key=lambda: ports.read_owner_authorities()[0],
            read_intent=lambda: review.intent_wire,
            read_approval=approved_intent,
            read_catalog=read_catalog,
            read_catalog_fingerprint=ports.read_catalog_fingerprint,
            clock=clock,
        )
        package = sign_approved_native_installation_package(**signer_ports)
        read_fingerprint = bind_verified_native_package_fingerprint(package, **signer_ports)
        digest = sha256(package).hexdigest()
        if read_fingerprint() != digest:
            raise _deny()
        current()
        request = dict(
            prepared,
            phase='publish-package',
            intent_fingerprint=review.intent_fingerprint,
            package_wire=package.hex(),
            package_fingerprint=digest,
        )
        # The expected package fingerprint is independently read from the
        # existing durable signed host journal, not inferred from App state.
        active_ports = replace(ports, read_package_fingerprint=read_fingerprint, read_intent_approval=approved_intent)
        outcome = transport.qualify_owner_operation_result(
            request, transport.invoke_native_setup_operator(request, ports=active_ports, clock=clock)
        )
        if (outcome['registered_count'], outcome['unavailable_count']) != (
            review.registered_count,
            review.unavailable_count,
        ) or read_fingerprint() != digest:
            raise _deny()
        current()
        return outcome
    except Exception:
        raise _deny() from None
