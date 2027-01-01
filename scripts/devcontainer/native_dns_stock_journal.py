"""Existing owner custody's one-shot stock DNS native signing claim.

Standard-library host journal. The actual role signs only the exact reviewed
statement; OpenSSL independently verifies public native completion. A lost or
partial signature is held and never silently retried.
"""

from __future__ import annotations

import json
import os
from hashlib import sha256

from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer import native_dns_stock_approval as approval
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _utc


def _deny():
    return ValueError('Protected stock DNS signing claim unavailable or uncertain; preserve attempt')


class StockDnsSigningJournal:
    def __init__(self, custody, request, packet, *, read_approved, clock):
        self.custody, self.request, self.packet = custody, request, packet
        self.read_approved, self.clock = read_approved, clock
        self.approved = read_approved()
        self.binding = approval.approval_binding(request, self.approved, packet, now=clock())
        self.name = 'dns-policy-' + packet['review_fingerprint'] + '.pending'
        self.completed = self.name.removesuffix('.pending') + '.completed'
        self.intent_file = self.name.removesuffix('.pending') + '.intent.json'
        self.intent_raw = canonical(dict(request=request, packet=packet))
        self.marker = self.completed + '.verified'
        self.claim = canonical(
            dict(
                schema='kaori.automation.native_dns_policy_signing_claim.v2',
                scope=request['scope'],
                review_fingerprint=packet['review_fingerprint'],
                intent_fingerprint=packet['intent_fingerprint'],
                **self.binding,
                execution_authorized=False,
                mutation_authorized=False,
            )
        )

    def current(self):
        start = self.clock()
        actual = self.read_approved()
        if (
            actual != self.approved
            or approval.approval_binding(self.request, actual, self.packet, now=self.clock()) != self.binding
        ):
            raise _deny()
        if self.read_approved() != actual or not start <= self.clock() < _utc(self.request['expires_at']):
            raise _deny()
        return self.packet['intent_fingerprint']

    def _records(self, fd):
        pending, completed, marker = tuple(
            journal._optional(fd, name) for name in (self.name, self.completed, self.marker)
        )
        intent = journal._optional(fd, self.intent_file)
        if pending is None and intent is not None or pending is not None and intent != self.intent_raw:
            raise _deny()
        return pending, completed, marker

    def claim_once(self):
        fd = None
        try:
            intent = self.current()
            fd = journal._folder(self.custody, create=True)
            if self._records(fd) != (None, None, None) or self.current() != intent:
                raise _deny()
            journal._create(fd, self.name, self.claim)
            journal._create(fd, self.intent_file, self.intent_raw)
            if self._records(fd) != (self.claim, None, None) or self.current() != intent:
                raise _deny()
            return intent
        except Exception:
            raise _deny() from None
        finally:
            if fd is not None:
                os.close(fd)

    def read_claim(self):
        fd = None
        try:
            intent = self.current()
            try:
                fd = journal._folder(self.custody)
            except FileNotFoundError:
                return None
            pending, completed, marker = self._records(fd)
            if (pending, completed, marker) == (None, None, None):
                return None
            if pending != self.claim or (completed is None) != (marker is None):
                raise _deny()
            if self.current() != intent or self._records(fd) != (pending, completed, marker):
                raise _deny()
            return intent
        except Exception:
            raise _deny() from None
        finally:
            if fd is not None:
                os.close(fd)

    def _result(self, signature):
        if type(signature) is not bytes or len(signature) != 64:
            raise _deny()
        payload = json.loads(bytes.fromhex(self.packet['statement']))
        wire = canonical(dict(payload=payload, signature=signature.hex()))
        root = bytes.fromhex(json.loads(bytes.fromhex(self.approved['offer_wire']))['dns_policy_root'])
        if _verify_envelope(wire, root) != payload or canonical(payload).hex() != self.packet['statement']:
            raise _deny()
        return dict(
            schema='kaori.automation.native_dns_policy_signing_completion.v2',
            intent_fingerprint=self.packet['intent_fingerprint'],
            review_fingerprint=self.packet['review_fingerprint'],
            generation=sha256(wire).hexdigest(),
            wire=wire.hex(),
            **self.binding,
            execution_authorized=False,
            mutation_authorized=False,
        )

    def _validate_completion(self, raw):
        value = json.loads(raw)
        wire = bytes.fromhex(value['wire'])
        signature = bytes.fromhex(json.loads(wire)['signature'])
        result = self._result(signature)
        if canonical(result) != raw:
            raise _deny()
        return result

    def record_signature(self, signature):
        fd = None
        try:
            intent = self.current()
            result = self._result(signature)
            raw = canonical(result)
            fd = journal._folder(self.custody)
            if self._records(fd) != (self.claim, None, None) or self.current() != intent:
                raise _deny()
            journal._create(fd, self.completed, raw)
            if (
                self._records(fd) != (self.claim, raw, None)
                or self._validate_completion(raw) != result
                or self.current() != intent
            ):
                raise _deny()
            marker = sha256(raw).hexdigest().encode('ascii')
            journal._create(fd, self.marker, marker)
            if self._records(fd) != (self.claim, raw, marker) or self.current() != intent:
                raise _deny()
            return result
        except Exception:
            raise _deny() from None
        finally:
            if fd is not None:
                os.close(fd)

    def read_signed(self):
        fd = None
        try:
            intent = self.current()
            fd = journal._folder(self.custody)
            pending, raw, marker = self._records(fd)
            if pending != self.claim or type(raw) is not bytes or marker != sha256(raw).hexdigest().encode('ascii'):
                raise _deny()
            result = self._validate_completion(raw)
            if self.current() != intent or self._records(fd) != (pending, raw, marker):
                raise _deny()
            return result
        except Exception:
            raise _deny() from None
        finally:
            if fd is not None:
                os.close(fd)


def require_no_adoption(host, request):
    """Do not sign another generation over an active or uncertain adoption."""
    from scripts.devcontainer import managed_issuer_host_controller as issuer

    reference = sha256(bytes.fromhex(request['selection']['registration_wire'])).hexdigest()
    fd = issuer._directory_fd(host.directory)
    try:
        if issuer._pin(fd) != host.pin or any(
            journal._optional(fd, 'native-dns-policy-adoption-' + reference + suffix) is not None
            for suffix in ('.pending', '.json', '.verified')
        ):
            raise _deny()
    finally:
        os.close(fd)


def signing_owner_reader(host, selected, request, workspace, native_readers, *, offer_fingerprint, clock):
    """Exact protected host RPC; no generic signing or authority selection."""
    from scripts.devcontainer import native_dns_policy_stock_review as stock

    base_read = stock.host_reader(host, selected, request, workspace, native_readers, clock=clock)
    if host.permit.job_image != request['scope']['image']:
        raise _deny()

    def read_approval():
        base_read('selection', None)
        approved = workspace.read_dns_approved_context(offer_fingerprint)
        if approved is None:
            raise _deny()
        raw, wire, decision = approved
        if sha256(raw).hexdigest() != offer_fingerprint:
            raise _deny()
        value = dict(offer_wire=raw.hex(), declaration_wire=wire.hex(), approval=decision)
        approval.qualify_approval(request, value, now=clock())
        return value

    initial = read_approval()
    require_no_adoption(host, request)
    baseline = host.runtime()
    claim = None
    packet = None
    packet_ref = None
    adopting = False
    delivered = None

    def current_approval():
        actual = read_approval()
        if actual != initial:
            raise _deny()
        if not adopting:
            require_no_adoption(host, request)
        return actual

    def read(op, argument):
        nonlocal claim, packet, packet_ref, adopting, delivered
        if op in ('selection', 'base', 'pin'):
            return base_read(op, argument)
        if op == 'approval' and argument == offer_fingerprint:
            return current_approval()
        if op == 'signing-claim':
            if claim is not None or type(argument) is not dict or host.runtime() != baseline:
                raise _deny()
            actual = current_approval()
            approval.require_stock_approval(request, actual, argument, now=clock())
            packet = json.loads(canonical(argument))
            packet_ref = sha256(canonical(packet)).hexdigest()
            claim = StockDnsSigningJournal(host.directory, request, packet, read_approved=current_approval, clock=clock)
            return claim.claim_once()
        if claim is None or packet is None:
            raise _deny()
        if op == 'signing-current' and argument == packet_ref:
            value = approval.require_stock_approval(request, current_approval(), packet, now=clock())
            if claim.read_claim() != value['claim_fingerprint']:
                raise _deny()
            return value
        if op == 'signing-complete' and type(argument) is dict and set(argument) == {'packet_fingerprint', 'signature'}:
            if argument['packet_fingerprint'] != packet_ref or host.runtime() != baseline:
                raise _deny()
            signature = bytes.fromhex(argument['signature'])
            if signature.hex() != argument['signature']:
                raise _deny()
            result = claim.record_signature(signature)
            if claim.read_signed() != result:
                raise _deny()
            return result
        if op == 'signed-readback' and argument == packet_ref:
            return claim.read_signed()
        if op == 'adopt' and type(argument) is dict and set(argument) == {'packet_fingerprint', 'publication'}:
            from scripts.devcontainer import native_dns_stock_adoption as adoption
            from scripts.devcontainer import native_dns_stock_publication as publication
            from scripts.devcontainer.combined_native_setup_owner_transport import ROOT

            if adopting or argument['packet_fingerprint'] != packet_ref or host.runtime() != baseline:
                raise _deny()
            result = claim.read_signed()
            expected = dict(
                state='verified', generation=result['generation'], execution_authorized=False, mutation_authorized=False
            )
            if argument['publication'] != expected:
                raise _deny()
            require_no_adoption(host, request)
            adopting = True

            def reader_current(*, deep=False):
                value = approval.require_stock_approval(request, current_approval(), packet, now=clock())
                if claim.read_claim() != value['claim_fingerprint']:
                    raise _deny()
                return value

            def read_published():
                # Independent host-launched networkless readonly child, not
                # the operator's returned digest or UI status. The original
                # portable lifecycle lease remains held until this RPC ends.
                return publication.invoke_public_role(
                    'reader',
                    packet,
                    result,
                    checkout=str(ROOT),
                    read_current=reader_current,
                    read_signed=claim.read_signed,
                    clock=clock,
                    docker_context=host.context,
                )

            generation = adoption.install_stock_dns_adoption(
                host,
                selected,
                request,
                packet,
                result,
                read_approved=current_approval,
                read_signed=claim.read_signed,
                read_published=read_published,
                clock=clock,
            )
            body = adoption.adoption_statement(request, current_approval(), packet, result, now=clock())
            if generation != body['policy_generation']:
                raise _deny()
            delivered = dict(
                state='dns_policy_adopted',
                generation=generation,
                packet_fingerprint=packet_ref,
                adoption_fingerprint=sha256(canonical(body)).hexdigest(),
                execution_authorized=False,
                mutation_authorized=False,
                full_preflight_verified=False,
            )
            return delivered
        if op == 'delivery-result' and delivered is not None and argument == delivered:
            if host.runtime() != baseline or claim.read_signed()['generation'] != delivered['generation']:
                raise _deny()
            current_approval()
            return delivered
        raise _deny()

    return read
