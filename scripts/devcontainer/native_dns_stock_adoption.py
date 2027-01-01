"""Stdlib protected host adoption of the actual verified stock DNS generation.

A separate append-only owner-signed selection binds the current immutable
registration, exact dual decision, native claim/completion and actual readonly
public policy readback. No original registration is overwritten.
"""

from __future__ import annotations

import fcntl
import json
import os
from hashlib import sha256

from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer import native_dns_policy_stock_review as stock
from scripts.devcontainer import native_dns_stock_approval as approval
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _utc

SCHEMA = 'kaori.automation.native_dns_policy_adoption.v2'
PREFIX = 'native-dns-policy-adoption-'
FLAGS = ('execution_authorized', 'mutation_authorized', 'full_preflight_verified')


def _deny():
    return ValueError('Protected stock DNS adoption incomplete; preserve attempt')


def adoption_statement(request, approved, packet, result, *, now):
    from scripts.devcontainer.native_dns_stock_publication import expected_guard

    expected_guard(packet, result)
    binding = approval.approval_binding(request, approved, packet, now=now)
    if any(result.get(k) != v for k, v in binding.items()):
        raise _deny()
    raw, declared, decision = approval.qualify_approval(request, approved, now=now)
    data = json.loads(raw)
    body = dict(
        schema=SCHEMA,
        scope=request['scope'],
        registration_fingerprint=data['registration_fingerprint'],
        catalog_fingerprint=data['catalog_fingerprint'],
        permit_evidence_ref=request['selection']['permit_evidence_ref'],
        deployment_ref=data['deployment_ref'],
        source_owner_id=data['source_owner_id'],
        checker_id=data['checker_id'],
        owner_public_key=data['owner_public_key'],
        provider_public_key=data['source_public_key'],
        provider_authority_ref=data['source_authority_ref'],
        source_fingerprint=data['source_fingerprint'],
        custody_fingerprint=data['custody_fingerprint'],
        dns_policy_root=data['dns_policy_root'],
        policy_review_fingerprint=packet['review_fingerprint'],
        signing_intent_fingerprint=packet['intent_fingerprint'],
        policy_generation=result['generation'],
        base_context_fingerprint=data['base_context_fingerprint'],
        issued_at=data['issued_at'],
        expires_at=data['expires_at'],
        completion_fingerprint=sha256(canonical(result)).hexdigest(),
        **binding,
        **{flag: False for flag in FLAGS},
    )
    # Native result must stay exact to the independently approved policy.
    wire = bytes.fromhex(result['wire'])
    if canonical(json.loads(wire)['payload']).hex() != packet['statement'] or _verify_envelope(
        wire, bytes.fromhex(data['dns_policy_root'])
    ) != json.loads(bytes.fromhex(packet['statement'])):
        raise _deny()
    if len(canonical(body)) > 3800:
        raise _deny()
    return body


def _names(reference):
    name = PREFIX + reference
    return name + '.pending', name + '.json', name + '.verified'


def _claim(body):
    return canonical(
        dict(
            schema='kaori.automation.native_dns_policy_adoption_claim.v2',
            registration_fingerprint=body['registration_fingerprint'],
            review_fingerprint=sha256(canonical(body)).hexdigest(),
            **{flag: False for flag in FLAGS},
        )
    )


def _records(fd, names):
    return tuple(journal._optional(fd, name) for name in names)


def _qualified_record(host, body, record):
    pending, raw, marker = record
    if (
        pending != _claim(body)
        or type(raw) is not bytes
        or marker != sha256(raw).hexdigest().encode('ascii')
        or _verify_envelope(raw, host.pin) != body
    ):
        raise _deny()
    return body['policy_generation']


def install_stock_dns_adoption(
    host, selected, request, packet, result, *, read_approved, read_signed, read_published, clock
):
    """Only current committed dual approval + actual readonly readback, signed once."""
    fd = None
    try:
        started = clock()
        approved = read_approved()
        body = adoption_statement(request, approved, packet, result, now=started)
        expected = dict(
            state='verified',
            generation=body['policy_generation'],
            execution_authorized=False,
            mutation_authorized=False,
        )
        reference = body['registration_fingerprint']
        names = _names(reference)
        statement = canonical(body)
        runtime = host.runtime()

        def current():
            if (
                stock.selection_for(host, selected, now=clock()) != request['selection']
                or read_approved() != approved
                or read_signed() != result
                or adoption_statement(request, approved, packet, result, now=clock()) != body
                or read_approved() != approved
                or not started <= clock() < _utc(body['expires_at'])
            ):
                raise _deny()

        def mounted():
            current()
            if read_published() != expected or host.runtime() != runtime:
                raise _deny()
            current()

        mounted()
        fd = issuer._directory_fd(host.directory)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        existing = _records(fd, names)
        if any(v is not None for v in existing):
            generation = _qualified_record(host, body, existing)
            mounted()
            if _records(fd, names) != existing:
                raise _deny()
            return generation
        claim = _claim(body)
        if issuer._pin(fd) != host.pin:
            raise _deny()
        current()
        journal._create(fd, names[0], claim)
        # Deep currentness after claim may invalidate the previously read
        # mount. Make the independently mounted final read the last deep
        # operation before the physical owner signature.
        mounted()
        if read_published() != expected:
            raise _deny()
        from scripts.devcontainer.managed_native_owner_registration import require_registered_current

        require_registered_current(host, selected, now=clock())
        if (
            not started <= clock() < _utc(body['expires_at'])
            or _records(fd, names) != (claim, None, None)
            or issuer._pin(fd) != host.pin
        ):
            raise _deny()
        signature = issuer.sign_with_existing_host_key(host.directory, statement, host.pin)
        raw = canonical(dict(payload=body, signature=signature.hex()))
        if _verify_envelope(raw, host.pin) != body:
            raise _deny()
        mounted()
        if _records(fd, names) != (claim, None, None):
            raise _deny()
        journal._create(fd, names[1], raw)
        mounted()
        marker = sha256(raw).hexdigest().encode('ascii')
        if _records(fd, names) != (claim, raw, None):
            raise _deny()
        journal._create(fd, names[2], marker)
        generation = _qualified_record(host, body, _records(fd, names))
        mounted()
        if _records(fd, names) != (claim, raw, marker):
            raise _deny()
        return generation
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def _read_selection_record(host, reference):
    fd = issuer._directory_fd(host.directory)
    try:
        if issuer._pin(fd) != host.pin:
            raise _deny()
        return _records(fd, _names(reference))
    finally:
        os.close(fd)


def registered_dns_policy_port(host, selected, *, clock):
    """Context-bound stock package selection: no adoption, signing or mutation."""
    from contextlib import contextmanager

    from scripts.devcontainer import managed_native_owner_registration as registration
    from scripts.devcontainer.combined_native_setup_owner_transport import ROOT
    from scripts.devcontainer.managed_native_owner_host_review import ManagedNativeOwnerWorkspaceRead
    from scripts.devcontainer.native_dns_stock_journal import StockDnsSigningJournal
    from scripts.devcontainer.native_dns_stock_publication import invoke_public_role
    from scripts.devcontainer.portable_native_setup_display import _hex

    @contextmanager
    def opened():
        current_selection = stock.selection_for(host, selected, now=clock())
        reference = sha256(selected.wire).hexdigest()
        record = _read_selection_record(host, reference)
        original = selected.payload['policy_generation']
        registered = selected.catalog['sources']['dns_resolution']['state'] == 'registered'
        if not any(value is not None for value in record):
            if original is not None and (not registered or not _hex(original)):
                raise _deny()

            def legacy():
                registration.require_registered_current(host, selected, now=clock())
                if _read_selection_record(host, reference) != record:
                    raise _deny()
                return original

            yield legacy
            legacy()
            return
        if original is not None or not registered or any(value is None for value in record):
            raise _deny()
        pending, raw, marker = record
        if marker != sha256(raw).hexdigest().encode('ascii'):
            raise _deny()
        body = _verify_envelope(raw, host.pin)
        if (
            body.get('schema') != SCHEMA
            or body.get('registration_fingerprint') != reference
            or body.get('scope') != selected.request['scope']
            or not _hex(body.get('policy_review_fingerprint'))
            or not _hex(body.get('offer_fingerprint'))
        ):
            raise _deny()
        fd = journal._folder(host.directory)
        try:
            intent_raw = journal._optional(fd, 'dns-policy-' + body['policy_review_fingerprint'] + '.intent.json')
        finally:
            os.close(fd)
        intent = json.loads(intent_raw)
        if type(intent) is not dict or set(intent) != {'request', 'packet'} or canonical(intent) != intent_raw:
            raise _deny()
        request, packet = intent['request'], intent['packet']
        if (
            stock.qualify_request(request, now=clock()) != request
            or request['selection'] != current_selection
            or sha256(canonical(packet)).hexdigest() != body.get('packet_fingerprint')
        ):
            raise _deny()
        scope = selected.request['scope']
        with ManagedNativeOwnerWorkspaceRead(host, scope=scope, clock=clock) as workspace:

            def read_approved():
                registration.require_registered_current(host, selected, now=clock())
                observed = workspace.read_dns_approved_context(body['offer_fingerprint'])
                if observed is None:
                    raise _deny()
                offer_wire, declaration_wire, decision = observed
                return dict(offer_wire=offer_wire.hex(), declaration_wire=declaration_wire.hex(), approval=decision)

            approved = read_approved()
            claim = StockDnsSigningJournal(host.directory, request, packet, read_approved=read_approved, clock=clock)
            completion = claim.read_signed()

            def current():
                if (
                    read_approved() != approved
                    or claim.read_signed() != completion
                    or adoption_statement(request, approved, packet, completion, now=clock()) != body
                    or _read_selection_record(host, reference) != record
                ):
                    raise _deny()
                value = _qualified_record(host, body, record)
                if value != completion['generation'] or read_approved() != approved:
                    raise _deny()
                return value

            def reader_current(*, deep=False):
                current()
                return approval.require_stock_approval(request, read_approved(), packet, now=clock())

            def mounted():
                generation = current()
                result = invoke_public_role(
                    'reader',
                    packet,
                    completion,
                    checkout=str(ROOT),
                    read_current=reader_current,
                    read_signed=claim.read_signed,
                    clock=clock,
                    docker_context=host.context,
                )
                if (
                    result
                    != dict(
                        state='verified', generation=generation, execution_authorized=False, mutation_authorized=False
                    )
                    or current() != generation
                ):
                    raise _deny()

            mounted()
            yield current
            mounted()

    return opened()
