"""Dedicated installer-activated DNS review-only controller.

This service can publish a public policy review and deliver exactly one current
dual-approved policy for the signed registration. It cannot activate the
independent native owner service, prepare a package, grant access or execute
preflight. All durable claims are create-only; uncertain work is held.
"""

from __future__ import annotations

import fcntl
import json
import os
from hashlib import sha256

from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer import native_dns_policy_input_offer as offer
from scripts.devcontainer import native_dns_policy_stock_review as stock
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _hex, _utc

SCHEMA = 'kaori.automation.native_dns_review_controller_activation.v1'
FLAGS = ('execution_authorized', 'mutation_authorized', 'full_preflight_verified', 'package_activation_authorized')


def _deny():
    return ValueError('Protected DNS review controller unavailable or uncertain; preserve attempt')


def review_activation_statement(host, selected, unit_content, *, now):
    current = stock.selection_for(host, selected, now=now)
    if (
        type(unit_content) is not str
        or not unit_content
        or selected.catalog['sources']['dns_resolution']['state'] != 'registered'
        or selected.payload['policy_generation'] is not None
        or host.permit.source_owner_id == host.permit.checker_id
    ):
        raise _deny()
    return canonical(
        dict(
            schema=SCHEMA,
            scope=selected.request['scope'],
            registration_fingerprint=sha256(selected.wire).hexdigest(),
            catalog_fingerprint=selected.request['catalog_fingerprint'],
            permit_evidence_ref=current['permit_evidence_ref'],
            deployment_ref=host.permit.deployment_ref,
            source_owner_id=host.permit.source_owner_id,
            checker_id=host.permit.checker_id,
            unit_sha256=sha256(unit_content.encode()).hexdigest(),
            expires_at=selected.request['expires_at'],
            **{k: False for k in FLAGS},
        )
    )


def review_activation_fingerprint(host, selected, unit_content, *, now):
    return sha256(review_activation_statement(host, selected, unit_content, now=now)).hexdigest()


def _prefix(selected):
    if type(selected.wire) is not bytes:
        raise _deny()
    return 'native-dns-review-' + sha256(selected.wire).hexdigest()


def review_controller_active(host, selected, unit_content, *, now):
    statement = review_activation_statement(host, selected, unit_content, now=now)
    prefix = _prefix(selected)
    fd = issuer._directory_fd(host.directory)
    try:
        if issuer._pin(fd) != host.pin:
            raise _deny()
        pending = journal._optional(fd, prefix + '.activation.pending')
        active = journal._optional(fd, prefix + '.activation')
        if pending is None and active is None:
            return False
        if pending != statement or active != statement:
            return False  # never start from a partial record
        return True
    finally:
        os.close(fd)


def activate_review_controller(host, unit_content, *, read_approval, start, active, clock):
    """Separate explicit installer authorization for this registration only."""
    selected = registration.read_registered_native_owner(host, now=clock())
    if selected is None or not issuer.controller_activation_ready(host.directory, host.permit):
        raise _deny()
    statement = review_activation_statement(host, selected, unit_content, now=clock())
    fp = sha256(statement).hexdigest()
    if read_approval() != fp:
        raise _deny()
    if review_controller_active(host, selected, unit_content, now=clock()):
        if not active():
            raise _deny()
        return
    from scripts.devcontainer.native_dns_stock_journal import require_no_adoption

    # No package-preparation probe or ordinary native owner activation.
    if selected.request['predecessor_fingerprint'] is None:
        enrollment = registration.read_registered_source_enrollment(host, selected, clock=clock)
    else:
        enrollment = registration.read_registered_source_renewal(host, selected, clock=clock)
    count = sum(row['state'] == 'registered' for row in selected.catalog['sources'].values())
    if (enrollment.get('registered_count'), enrollment.get('unavailable_count')) != (count, 4 - count):
        raise _deny()
    require_no_adoption(host, dict(selection=stock.selection_for(host, selected, now=clock())))
    baseline = host.runtime()
    prefix = _prefix(selected)

    def current():
        if (
            read_approval() != fp
            or host.runtime() != baseline
            or review_activation_statement(host, selected, unit_content, now=clock()) != statement
        ):
            raise _deny()

    current()
    fd = issuer._directory_fd(host.directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any(journal._optional(fd, prefix + suffix) is not None for suffix in ('.activation.pending', '.activation')):
            raise _deny()
        current()
        journal._create(fd, prefix + '.activation.pending', statement)
    finally:
        os.close(fd)
    start()
    if not active():
        raise _deny()
    current()
    fd = issuer._directory_fd(host.directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (
            journal._optional(fd, prefix + '.activation.pending') != statement
            or journal._optional(fd, prefix + '.activation') is not None
        ):
            raise _deny()
        current()
        journal._create(fd, prefix + '.activation', statement)
    finally:
        os.close(fd)
    if not review_controller_active(host, selected, unit_content, now=clock()) or not active():
        raise _deny()


def _records(host, prefix):
    fd = issuer._directory_fd(host.directory)
    try:
        if issuer._pin(fd) != host.pin:
            raise _deny()
        return tuple(
            journal._optional(fd, prefix + suffix)
            for suffix in ('.prepare.pending', '.offer.json', '.delivery.pending', '.delivery.completed')
        )
    finally:
        os.close(fd)


def _commit(host, prefix, before, suffix, raw, current):
    fd = issuer._directory_fd(host.directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (
            issuer._pin(fd) != host.pin
            or tuple(
                journal._optional(fd, prefix + s)
                for s in ('.prepare.pending', '.offer.json', '.delivery.pending', '.delivery.completed')
            )
            != before
        ):
            raise _deny()
        current()
        journal._create(fd, prefix + suffix, raw)
    finally:
        os.close(fd)


def _qualify_offer(host, selected, result):
    if (
        type(result) is not dict
        or set(result) != {'state', 'offer_wire', 'offer_fingerprint', *offer.FLAGS}
        or result['state'] != 'dns_policy_review_required'
    ):
        raise _deny()
    raw = bytes.fromhex(result['offer_wire'])
    data = json.loads(raw)
    parsed = offer.parse_input_offer(raw, now=_utc(data['issued_at']))
    if (
        raw.hex() != result['offer_wire']
        or sha256(raw).hexdigest() != result['offer_fingerprint']
        or data != parsed
        or data['scope'] != selected.request['scope']
        or data['registration_fingerprint'] != sha256(selected.wire).hexdigest()
        or data['catalog_fingerprint'] != selected.request['catalog_fingerprint']
        or data['owner_public_key'] != host.pin.hex()
        or data['deployment_ref'] != host.permit.deployment_ref
        or data['source_owner_id'] != host.permit.source_owner_id
        or data['checker_id'] != host.permit.checker_id
        or any(result[k] is not False for k in offer.FLAGS)
    ):
        raise _deny()
    return raw, data


def _qualify_delivery(result):
    if (
        type(result) is not dict
        or set(result) != {'state', 'generation', 'packet_fingerprint', 'adoption_fingerprint', *offer.FLAGS}
        or result['state'] != 'dns_policy_adopted'
        or not all(_hex(result[k]) for k in ('generation', 'packet_fingerprint', 'adoption_fingerprint'))
        or any(result[k] is not False for k in offer.FLAGS)
    ):
        raise _deny()
    return result


def _refresh_link(host, prefix):
    fd = issuer._directory_fd(host.directory)
    try:
        if issuer._pin(fd) != host.pin:
            raise _deny()
        return journal._optional(fd, prefix + '.refresh.next')
    finally:
        os.close(fd)


def _resolve_attempt(host, selected):
    from scripts.devcontainer.native_dns_review_refresh import qualify_refresh_request

    base = _prefix(selected)
    prefix, refresh, prior = base, None, None
    seen = {base}
    for _ in range(16):
        raw = _refresh_link(host, prefix)
        if raw is None:
            return prefix, refresh, prior
        link = json.loads(raw)
        if (
            type(link) is not dict
            or set(link) != {'schema', 'prior_offer_wire', 'request', 'next_prefix'}
            or link['schema'] != 'kaori.automation.native_dns_review_refresh_link.v1'
            or canonical(link) != raw
        ):
            raise _deny()
        pending, record, delivery, completed = _records(host, prefix)
        if delivery is not None or completed is not None:
            raise _deny()
        if record is not None:
            old_raw, _ = _qualify_offer(host, selected, json.loads(record))
            if old_raw.hex() != link['prior_offer_wire']:
                raise _deny()
        elif pending is not None or prior is None or prior != link['prior_offer_wire']:
            raise _deny()
        old_raw = bytes.fromhex(link['prior_offer_wire'])
        old = offer.parse_input_offer(old_raw, now=_utc(json.loads(old_raw)['issued_at']))
        decision = qualify_refresh_request(
            link['request'],
            scope=selected.request['scope'],
            prior=old,
            old_fingerprint=sha256(old_raw).hexdigest(),
            now=_utc(link['request']['requested_at']),
        )
        next_prefix = base + '-refresh-' + decision['request_fingerprint']
        if link['next_prefix'] != next_prefix or next_prefix in seen:
            raise _deny()
        seen.add(next_prefix)
        prefix, refresh, prior = next_prefix, decision, link['prior_offer_wire']
    raise _deny()


def _link_fresh_attempt(host, selected, prefix, before, prior, decision, current):
    from scripts.devcontainer.native_dns_review_refresh import qualify_refresh_request

    old_raw = bytes.fromhex(prior)
    old = offer.parse_input_offer(old_raw, now=_utc(json.loads(old_raw)['issued_at']))
    qualify_refresh_request(
        decision,
        scope=selected.request['scope'],
        prior=old,
        old_fingerprint=sha256(old_raw).hexdigest(),
        now=_utc(decision['requested_at']),
    )
    next_prefix = _prefix(selected) + '-refresh-' + decision['request_fingerprint']
    raw = canonical(
        dict(
            schema='kaori.automation.native_dns_review_refresh_link.v1',
            prior_offer_wire=prior,
            request=decision,
            next_prefix=next_prefix,
        )
    )
    if before[2] is not None or before[3] is not None or next_prefix == prefix:
        raise _deny()
    fd = issuer._directory_fd(host.directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (
            issuer._pin(fd) != host.pin
            or journal._optional(fd, prefix + '.refresh.next') is not None
            or tuple(
                journal._optional(fd, prefix + s)
                for s in ('.prepare.pending', '.offer.json', '.delivery.pending', '.delivery.completed')
            )
            != before
        ):
            raise _deny()
        current()
        journal._create(fd, prefix + '.refresh.next', raw)
    finally:
        os.close(fd)


def run_review_cycle(host, unit_content, *, clock):
    from scripts.devcontainer.managed_native_owner_host_review import ManagedNativeOwnerWorkspaceRead
    from scripts.devcontainer.native_dns_stock_adoption import registered_dns_policy_port

    selected = registration.read_registered_native_owner(host, now=clock())
    if (
        selected is None
        or selected.catalog['sources']['dns_resolution']['state'] != 'registered'
        or selected.payload['policy_generation'] is not None
        or not review_controller_active(host, selected, unit_content, now=clock())
    ):
        return 'disabled'
    if not issuer.controller_activation_ready(host.directory, host.permit):
        return 'disabled'
    prefix, refresh, prior = _resolve_attempt(host, selected)
    activation = review_activation_fingerprint(host, selected, unit_content, now=clock())

    def current():
        if not review_controller_active(
            host, selected, unit_content, now=clock()
        ) or not issuer.controller_activation_ready(host.directory, host.permit):
            raise _deny()

    def refresh_current(prior_wire, decision):
        current()
        old_raw = bytes.fromhex(prior_wire)
        old = offer.parse_input_offer(old_raw, now=_utc(json.loads(old_raw)['issued_at']))
        with ManagedNativeOwnerWorkspaceRead(host, scope=selected.request['scope'], clock=clock) as workspace:
            if workspace.read_dns_refresh_request(sha256(old_raw).hexdigest(), prior=old) != decision:
                raise _deny()
        current()

    pending, record, delivery, completed = _records(host, prefix)
    prepare_claim = canonical(
        dict(
            schema='kaori.automation.native_dns_review_prepare_claim.v1',
            registration_fingerprint=sha256(selected.wire).hexdigest(),
            activation=activation,
            refresh_fingerprint=None if refresh is None else refresh['request_fingerprint'],
            **{k: False for k in FLAGS},
        )
    )
    if pending is None:
        if any(v is not None for v in (record, delivery, completed)):
            return 'attempt_uncertain'
        # Missing/expired access evidence never claims preparation. No need
        # to repeatedly launch a portable operator before prerequisites.
        with ManagedNativeOwnerWorkspaceRead(host, scope=selected.request['scope'], clock=clock) as workspace:
            if prior is not None:
                old_raw = bytes.fromhex(prior)
                old = offer.parse_input_offer(old_raw, now=_utc(json.loads(old_raw)['issued_at']))
                actual = workspace.read_dns_refresh_request(sha256(old_raw).hexdigest(), prior=old)
                if actual is None:
                    return 'dns_review_expired'
                if actual != refresh:
                    _link_fresh_attempt(
                        host,
                        selected,
                        prefix,
                        (None, None, None, None),
                        prior,
                        actual,
                        lambda: refresh_current(prior, actual),
                    )
                    return 'fresh_review_requested'
            packet = workspace.read_dns_base_context()
            if packet is None or refresh is not None and packet['fingerprint'] != refresh['base_context_fingerprint']:
                return 'access_preparation_required'
            existing = (
                workspace.read_dns_offer_for_registration(sha256(selected.wire).hexdigest())
                if refresh is None
                else None
            )
        _commit(host, prefix, (None, None, None, None), '.prepare.pending', prepare_claim, current)
        if existing is not None:
            result = dict(
                state='dns_policy_review_required',
                offer_wire=existing.hex(),
                offer_fingerprint=sha256(existing).hexdigest(),
                **{k: False for k in offer.FLAGS},
            )
        else:
            result = stock.prepare_registered_dns_policy_input_review(
                host, selected, clock=clock, **({'refresh': refresh, 'prior': prior} if refresh is not None else {})
            )
        raw, data = _qualify_offer(host, selected, result)
        with ManagedNativeOwnerWorkspaceRead(host, scope=selected.request['scope'], clock=clock) as workspace:
            if workspace.read_dns_input_offer(result['offer_fingerprint']) != raw:
                raise _deny()
        _commit(host, prefix, (prepare_claim, None, None, None), '.offer.json', canonical(result), current)
        return 'dns_policy_review_required'
    if pending != prepare_claim or record is None:
        return 'attempt_uncertain'
    result = json.loads(record)
    if canonical(result) != record:
        raise _deny()
    raw, data = _qualify_offer(host, selected, result)
    if clock() >= _utc(data['expires_at']):
        if completed is not None:
            return 'dns_policy_expired'
        if delivery is not None:
            return 'attempt_uncertain'
        with ManagedNativeOwnerWorkspaceRead(host, scope=selected.request['scope'], clock=clock) as workspace:
            decision = workspace.read_dns_refresh_request(result['offer_fingerprint'], prior=data)
        if decision is None:
            return 'dns_review_expired'
        _link_fresh_attempt(
            host,
            selected,
            prefix,
            (pending, record, None, None),
            raw.hex(),
            decision,
            lambda: refresh_current(raw.hex(), decision),
        )
        return 'fresh_review_requested'
    with ManagedNativeOwnerWorkspaceRead(host, scope=selected.request['scope'], clock=clock) as workspace:
        if workspace.read_dns_input_offer(result['offer_fingerprint']) != raw:
            return 'review_changed'
        approved = workspace.read_dns_approved_context(result['offer_fingerprint'])
    if approved is None:
        return 'attempt_uncertain' if delivery is not None or completed is not None else 'dns_policy_review_required'
    offer_wire, declaration_wire, decision = approved
    if offer_wire != raw or decision['offer_fingerprint'] != result['offer_fingerprint']:
        raise _deny()
    delivery_claim = canonical(
        dict(
            schema='kaori.automation.native_dns_review_delivery_claim.v1',
            registration_fingerprint=data['registration_fingerprint'],
            offer_fingerprint=result['offer_fingerprint'],
            declaration_fingerprint=sha256(declaration_wire).hexdigest(),
            approval_fingerprint=sha256(canonical(decision)).hexdigest(),
            **{k: False for k in FLAGS},
        )
    )
    if delivery is not None or completed is not None:
        if delivery != delivery_claim or completed is None:
            return 'attempt_uncertain'
        done = _qualify_delivery(json.loads(completed))
        if canonical(done) != completed:
            raise _deny()
        # Adoption committed; ordinary package startup is not authorized here.
        from scripts.devcontainer.native_dns_stock_adoption import _claim, _read_selection_record

        adoption_record = _read_selection_record(host, data['registration_fingerprint'])
        if any(v is None for v in adoption_record):
            return 'attempt_uncertain'
        body = stock._verify_envelope(adoption_record[1], host.pin)
        if (
            adoption_record[0] != _claim(body)
            or adoption_record[2] != sha256(adoption_record[1]).hexdigest().encode('ascii')
            or body.get('policy_generation') != done['generation']
            or sha256(canonical(body)).hexdigest() != done['adoption_fingerprint']
            or body.get('approval_fingerprint') != sha256(canonical(decision)).hexdigest()
            or body.get('packet_fingerprint') != done['packet_fingerprint']
        ):
            return 'attempt_uncertain'
        current()
        return 'dns_policy_adopted'

    _commit(host, prefix, (prepare_claim, record, None, None), '.delivery.pending', delivery_claim, current)
    with ManagedNativeOwnerWorkspaceRead(host, scope=selected.request['scope'], clock=clock) as workspace:
        if workspace.read_dns_approved_context(result['offer_fingerprint']) != approved:
            raise _deny()
    delivered = _qualify_delivery(
        stock.complete_registered_dns_policy_review(
            host, selected, offer_fingerprint=result['offer_fingerprint'], clock=clock
        )
    )
    with registered_dns_policy_port(host, selected, clock=clock) as read:
        if read() != delivered['generation']:
            raise _deny()
    _commit(
        host,
        prefix,
        (prepare_claim, record, delivery_claim, None),
        '.delivery.completed',
        canonical(delivered),
        current,
    )
    return 'dns_policy_adopted'
