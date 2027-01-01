"""Append-only binding of verified DNS policy to the exact current registration.

This protected deployment-owner selection does not rewrite the original
source catalog, enrollment or active registration. It authorizes no host
access, runtime, new signer or execution. The caller owns the existing
protected authority lease and independently authenticated current decisions.
"""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import asdict, dataclass
from hashlib import sha256

from app.infrastructure_automation.remote_combined_dns_policy import qualify_combined_dns_policy
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer.combined_native_installation_package import _window
from scripts.devcontainer.combined_native_witness_producer import _pin_valid
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_preinstall_dns_policy_signer import (
    NativePreinstallDnsPolicyIntent,
    SignedPreinstallDnsPolicy,
)

SCHEMA = 'kaori.automation.native_dns_policy_adoption.v1'
PREFIX = 'native-dns-policy-adoption-'
FLAGS = ('execution_authorized', 'mutation_authorized', 'full_preflight_verified')
_FIELDS = {
    'schema',
    'scope',
    'catalog_fingerprint',
    'registration_fingerprint',
    'permit_evidence_ref',
    'deployment_ref',
    'source_owner_id',
    'checker_id',
    'owner_public_key',
    'provider_public_key',
    'provider_authority_ref',
    'source_fingerprint',
    'custody_fingerprint',
    'dns_policy_root',
    'policy_review_fingerprint',
    'signing_intent_fingerprint',
    'policy_generation',
    'base_context_fingerprint',
    'issued_at',
    'expires_at',
    *FLAGS,
}


def _deny():
    return AutomationPilotDenied('Protected DNS policy adoption unavailable or uncertain; preserve selection')


@dataclass(frozen=True, slots=True, repr=False)
class NativeDnsPolicyAdoptionReview:
    statement: bytes
    fingerprint: str


def _registration(host, selected, *, now):
    if (
        type(selected) is not registration.RegisteredNativeOwner
        or type(selected.wire) is not bytes
        or registration.read_registered_native_owner(host, now=now) != selected
    ):
        raise _deny()
    registration.require_registered_current(host, selected, now=now)
    if selected.payload['scope'] != selected.request['scope']:
        raise _deny()
    return sha256(selected.wire).hexdigest()


def _common(host, selected, *, now):
    reference = _registration(host, selected, now=now)
    permit = host.permit
    scope = selected.request['scope']
    row = selected.catalog['sources']['dns_resolution']
    if (
        row['state'] != 'registered'
        or type(host.pin) is not bytes
        or len(host.pin) != 32
        or permit.source_owner_id == permit.checker_id
        or type(permit.source_owner_id) is not int
        or type(permit.checker_id) is not int
        or min(permit.source_owner_id, permit.checker_id) <= 0
        or not all(_digest(row.get(k)) for k in ('public_key', 'authority_ref', 'source_fingerprint'))
        or row['authority_ref'] != registration.provider_reference(scope, 'dns_resolution')
        or selected.payload['permit_evidence_ref'] != permit.evidence_ref
        or not _digest(permit.deployment_ref)
    ):
        raise _deny()
    return dict(
        schema=SCHEMA,
        scope=scope,
        catalog_fingerprint=selected.request['catalog_fingerprint'],
        registration_fingerprint=reference,
        permit_evidence_ref=permit.evidence_ref,
        deployment_ref=permit.deployment_ref,
        source_owner_id=permit.source_owner_id,
        checker_id=permit.checker_id,
        owner_public_key=host.pin.hex(),
        provider_public_key=row['public_key'],
        provider_authority_ref=row['authority_ref'],
        source_fingerprint=row['source_fingerprint'],
        **{flag: False for flag in FLAGS},
    )


def _qualify_body(host, selected, payload, *, now):
    common = _common(host, selected, now=now)
    if (
        type(payload) is not dict
        or set(payload) != _FIELDS
        or any(payload[key] != value for key, value in common.items())
        or any(
            not _digest(payload[key])
            for key in (
                'custody_fingerprint',
                'dns_policy_root',
                'policy_review_fingerprint',
                'signing_intent_fingerprint',
                'policy_generation',
                'base_context_fingerprint',
            )
        )
        or not _window(_timestamp(payload['issued_at']), _timestamp(payload['expires_at']), now)
        or not _timestamp(selected.request['issued_at']) <= _timestamp(payload['issued_at'])
        or not _timestamp(payload['expires_at'])
        <= min(_timestamp(selected.request['expires_at']), host.permit.expires_at)
        or selected.payload['policy_generation'] is not None
    ):
        raise _deny()
    return payload['policy_generation']


def prepare_dns_policy_adoption(
    host, selected, intent, *, read_current_intent, read_signed, read_published_policy, read_context, clock
):
    """Derive an unsigned exact selection from current native completion and mounted readback.

    The protected caller independently requalifies the native intent and
    reads both verified public completion and the exact readonly policy
    generation. A supplied generation digest or publication status alone is
    never sufficient. No adoption approval is manufactured here.
    """
    try:
        started = clock()
        common = _common(host, selected, now=started)
        if (
            type(intent) is not NativePreinstallDnsPolicyIntent
            or asdict(intent.scope) != common['scope']
            or intent.catalog_fingerprint != common['catalog_fingerprint']
            or intent.owner_public_key != host.pin
            or not _pin_valid(intent.source_pin)
            or intent.source_pin.public_key.hex() != common['provider_public_key']
            or intent.source_pin.authority_ref != common['provider_authority_ref']
            or intent.source_fingerprint != common['source_fingerprint']
            or not _pin_valid(intent.pin)
            or selected.payload['policy_generation'] is not None
            or read_current_intent() != intent
        ):
            raise _deny()
        signed = read_signed()
        context = read_context()
        if (
            type(signed) is not SignedPreinstallDnsPolicy
            or signed.intent_fingerprint != intent.fingerprint
            or type(signed.wire) is not bytes
            or sha256(signed.wire).hexdigest() != signed.generation
            or canonical(json.loads(signed.wire)['payload']) != intent.review.statement
            or sha256(intent.review.statement).hexdigest() != intent.review.fingerprint
            or context[0].connection_id != selected.request['scope']['connection_id']
        ):
            raise _deny()
        qualified = qualify_combined_dns_policy(
            signed.wire,
            root_public_key=intent.pin.public_key,
            expected_fingerprint=signed.generation,
            base_context=context[0],
            targets=context[1],
            scope_expires_at=context[2],
            now=clock(),
        )
        if qualified != signed.policy or read_published_policy() != qualified:
            raise _deny()
        policy = json.loads(intent.review.statement)
        issued = max(_timestamp(policy['issued_at']), _timestamp(selected.request['issued_at']))
        expires = min(qualified.expires_at, _timestamp(selected.request['expires_at']), host.permit.expires_at)
        payload = dict(
            common,
            custody_fingerprint=intent.custody_fingerprint,
            dns_policy_root=intent.pin.public_key.hex(),
            policy_review_fingerprint=intent.review.fingerprint,
            signing_intent_fingerprint=intent.fingerprint,
            policy_generation=signed.generation,
            base_context_fingerprint=policy['base_context_fingerprint'],
            issued_at=issued.isoformat(),
            expires_at=expires.isoformat(),
        )
        if (
            read_current_intent() != intent
            or read_signed() != signed
            or read_context() != context
            or read_published_policy() != qualified
        ):
            raise _deny()
        finished = clock()
        if finished < started or _qualify_body(host, selected, payload, now=finished) != signed.generation:
            raise _deny()
        statement = canonical(payload)
        return NativeDnsPolicyAdoptionReview(statement, sha256(statement).hexdigest())
    except Exception:
        raise _deny() from None


def _names(reference):
    if not _digest(reference):
        raise _deny()
    name = PREFIX + reference
    return name + '.pending', name + '.json', name + '.verified'


def _claim(review, reference):
    return canonical(
        dict(
            schema='kaori.automation.native_dns_policy_adoption_claim.v1',
            registration_fingerprint=reference,
            review_fingerprint=review.fingerprint,
            **{flag: False for flag in FLAGS},
        )
    )


def _read_record(fd, names):
    return tuple(journal._optional(fd, name) for name in names)


def _qualify_record(host, selected, record, *, now):
    pending, raw, marker = record
    if any(value is None for value in record) or marker != sha256(raw).hexdigest().encode('ascii'):
        raise _deny()
    payload = _verify_envelope(raw, host.pin)
    generation = _qualify_body(host, selected, payload, now=now)
    statement = canonical(payload)
    review = NativeDnsPolicyAdoptionReview(statement, sha256(statement).hexdigest())
    if _claim(review, payload['registration_fingerprint']) != pending:
        raise _deny()
    return generation, review.fingerprint


def install_dns_policy_adoption(host, selected, intent, review, *, read_approval, **ports):
    """Create signed adoption once, after current independently approved intent/readback.

    Failed or partial publication is retained. Only a fully verified
    identical completion can be read back; never retry native or owner
    signature after an uncertain claim. The original registration bytes
    and ACTIVE pointer remain untouched.
    """
    fd = None
    try:
        clock = ports['clock']
        started = clock()
        reference = _registration(host, selected, now=started)
        names = _names(reference)

        def current():
            if (
                type(review) is not NativeDnsPolicyAdoptionReview
                or read_approval() != review.fingerprint
                or prepare_dns_policy_adoption(host, selected, intent, **ports) != review
                or read_approval() != review.fingerprint
                # The last deep requalification follows the committed
                # decision read in the same protected caller lease. An
                # approval callback must not invalidate mounted/native
                # evidence just before the physical owner signature.
                or prepare_dns_policy_adoption(host, selected, intent, **ports) != review
                or _registration(host, selected, now=clock()) != reference
            ):
                raise _deny()
            value = json.loads(review.statement)
            now = clock()
            if now < started or not _window(_timestamp(value['issued_at']), _timestamp(value['expires_at']), now):
                raise _deny()
            return value

        payload = current()
        claim = _claim(review, reference)
        host.runtime()
        fd = issuer._directory_fd(host.directory)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record = _read_record(fd, names)
        if any(value is not None for value in record):
            generation, fingerprint = _qualify_record(host, selected, record, now=clock())
            if fingerprint != review.fingerprint or generation != payload['policy_generation'] or current() != payload:
                raise _deny()
            if _read_record(fd, names) != record:
                raise _deny()
            return generation
        if current() != payload or issuer._pin(fd) != host.pin:
            raise _deny()
        journal._create(fd, names[0], claim)
        if current() != payload or _read_record(fd, names) != (claim, None, None) or issuer._pin(fd) != host.pin:
            raise _deny()
        signature = issuer.sign_with_existing_host_key(host.directory, review.statement, host.pin)
        raw = canonical(dict(payload=payload, signature=signature.hex()))
        if _verify_envelope(raw, host.pin) != payload or current() != payload:
            raise _deny()
        journal._create(fd, names[1], raw)
        if current() != payload or _read_record(fd, names) != (claim, raw, None) or issuer._pin(fd) != host.pin:
            raise _deny()
        marker = sha256(raw).hexdigest().encode('ascii')
        journal._create(fd, names[2], marker)
        if (
            _qualify_record(host, selected, _read_record(fd, names), now=clock())
            != (payload['policy_generation'], review.fingerprint)
            or current() != payload
            or _read_record(fd, names) != (claim, raw, marker)
        ):
            raise _deny()
        host.runtime()
        if current() != payload or _read_record(fd, names) != (claim, raw, marker):
            raise _deny()
        return payload['policy_generation']
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def read_registered_dns_policy_generation(host, selected, *, read_approval, clock):
    """Read current signed generation for package preparation only.

    Preserve the legacy explicitly signed original field; absent policy
    remains None, but conflicted/partial/expired/revoked adoption refuses.
    The host caller must use the actual committed adoption approval reader,
    not an echo of the provided reference. This read never signs or writes.
    """
    fd = None
    try:
        started = clock()
        reference = _registration(host, selected, now=started)
        names = _names(reference)
        fd = issuer._directory_fd(host.directory)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        record = _read_record(fd, names)
        original = selected.payload['policy_generation']
        registered = selected.catalog['sources']['dns_resolution']['state'] == 'registered'
        if not any(value is not None for value in record):
            if original is not None and (not registered or not _digest(original)):
                raise _deny()
            if _registration(host, selected, now=clock()) != reference or _read_record(fd, names) != record:
                raise _deny()
            finished = clock()
            if finished < started or not _timestamp(selected.request['issued_at']) <= finished < _timestamp(
                selected.request['expires_at']
            ):
                raise _deny()
            return original
        if original is not None or not registered or not callable(read_approval):
            raise _deny()
        generation, approval = _qualify_record(host, selected, record, now=clock())
        if read_approval(approval) != approval:
            raise _deny()
        if (
            _registration(host, selected, now=clock()) != reference
            or issuer._pin(fd) != host.pin
            or _read_record(fd, names) != record
            or read_approval(approval) != approval
        ):
            raise _deny()
        finished = clock()
        if (
            finished < started
            or _qualify_record(host, selected, record, now=finished) != (generation, approval)
            or _read_record(fd, names) != record
        ):
            raise _deny()
        last = clock()
        if last < finished or not _window(
            _timestamp(json.loads(record[1])['payload']['issued_at']),
            _timestamp(json.loads(record[1])['payload']['expires_at']),
            last,
        ):
            raise _deny()
        return generation
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
