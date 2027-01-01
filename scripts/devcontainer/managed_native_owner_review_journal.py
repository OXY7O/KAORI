"""Durable exact public review and single owner installation claim.

Stored under existing protected host owner custody, never in the App or a
provider. A crash after an offer or claim does not grant retry authority.
No private key is read or exported here; review history remains immutable.
"""

from __future__ import annotations

import fcntl
import json
import os
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import combined_native_review_offer as offer
from scripts.devcontainer.combined_native_setup_owner_service import NativeSetupOwnerPackageReview
from scripts.devcontainer.combined_native_setup_owner_transport import _qualify_request, qualify_owner_operation_result
from scripts.devcontainer.managed_issuer_host_controller import _directory_fd, _read
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _hex

LIMIT = 131072
DIRECTORY = 'native-owner-review-journal'
SCHEMA = 'kaori.automation.native_source_owner_review_journal.v1'


def _deny():
    return ValueError('Protected native owner review journal incomplete; preserve attempt')


def _folder(custody, *, create=False):
    custody = Path(custody)
    if custody.resolve(strict=True) != custody:
        raise _deny()
    root = _directory_fd(custody)
    try:
        if create:
            try:
                os.mkdir(DIRECTORY, mode=0o700, dir_fd=root)
                os.fsync(root)
            except FileExistsError:
                pass
        path = custody / DIRECTORY
        if path.resolve(strict=True) != path:
            raise _deny()
        fd = _directory_fd(path)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            os.close(fd)
            raise
        return fd
    finally:
        os.close(root)


def _create(fd, name, raw):
    if not 0 < len(raw) <= LIMIT:
        raise _deny()
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(handle, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)
    if _read(fd, name, LIMIT) != raw:
        raise _deny()


def _wire(review, now):
    if type(review) is not NativeSetupOwnerPackageReview or type(review.offer_wire) is not bytes:
        raise _deny()
    request = json.loads(review.prepared_request)
    data = offer.parse_review_offer(review.offer_wire, now=now)
    if (
        request.get('phase') != 'prepare-package'
        or canonical(request) != review.prepared_request
        or data['scope'] != request['scope']
        or data['catalog_fingerprint'] != request['catalog_fingerprint']
        or data['intent_fingerprint'] != review.intent_fingerprint
        or (len(data['registered']), len(data['unavailable'])) != (review.registered_count, review.unavailable_count)
    ):
        raise _deny()
    qualify_owner_operation_result(
        request,
        dict(review.presentation(), intent_wire=review.intent_wire.hex(), intent_fingerprint=review.intent_fingerprint),
    )
    fp = sha256(review.offer_wire).hexdigest()
    raw = canonical(
        dict(
            schema=SCHEMA,
            offer_fingerprint=fp,
            prepared_request=review.prepared_request.hex(),
            intent_wire=review.intent_wire.hex(),
            intent_fingerprint=review.intent_fingerprint,
            registered_count=review.registered_count,
            unavailable_count=review.unavailable_count,
            offer_wire=review.offer_wire.hex(),
        )
    )
    return fp, raw


def persist_owner_review(custody, review, *, now):
    fd = None
    try:
        ref, raw = _wire(review, now)
        fd = _folder(custody, create=True)
        name = ref + '.review.json'
        try:
            old = _read(fd, name, LIMIT)
        except FileNotFoundError:
            _create(fd, name, raw)
        else:
            if old != raw:
                raise _deny()
        return ref
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def read_owner_review(custody, ref, *, now):
    fd = None
    try:
        if not _hex(ref):
            raise _deny()
        fd = _folder(custody)
        raw = _read(fd, ref + '.review.json', LIMIT)
        data = json.loads(raw)
        if type(data) is not dict or data.get('schema') != SCHEMA or data.get('offer_fingerprint') != ref:
            raise _deny()
        value = NativeSetupOwnerPackageReview(
            bytes.fromhex(data['prepared_request']),
            bytes.fromhex(data['intent_wire']),
            data['intent_fingerprint'],
            data['registered_count'],
            data['unavailable_count'],
            bytes.fromhex(data['offer_wire']),
        )
        if _wire(value, now) != (ref, raw):
            raise _deny()
        return value
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def claim_owner_installation(custody, review, approval, *, now):
    """Create before signing/dispatch; no resume after an uncertain claim."""
    fd = None
    try:
        ref, raw = _wire(review, now)
        data = offer.parse_review_offer(review.offer_wire, now=now)
        if (
            type(approval) is not dict
            or approval.get('schema') != 'kaori.automation.native_source_owner_approval.v1'
            or approval.get('purpose') != offer.PURPOSE
            or approval.get('actor_id') != data['source_owner_id']
            or any(
                approval.get(k) != data[k]
                for k in ('scope', 'catalog_fingerprint', 'deployment_ref', 'deployment_evidence_ref', 'expires_at')
            )
            or approval.get('offer_fingerprint') != ref
            or approval.get('intent_fingerprint') != review.intent_fingerprint
            or approval.get('state') != 'approved'
            or any(approval.get(k) is not False for k in offer.FLAGS)
        ):
            raise _deny()
        fd = _folder(custody)
        if _read(fd, ref + '.review.json', LIMIT) != raw:
            raise _deny()
        _create(
            fd,
            ref + '.pending',
            canonical(
                dict(
                    schema=SCHEMA,
                    offer_fingerprint=ref,
                    intent_fingerprint=review.intent_fingerprint,
                    approval_sha256=sha256(canonical(approval)).hexdigest(),
                )
            ),
        )
        return ref
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def record_owner_installation(custody, review, approval, result, *, now):
    fd = None
    try:
        ref, raw = _wire(review, now)
        if (
            result.get('state') not in ('setup_required', 'setup_recorded')
            or (result.get('registered_count'), result.get('unavailable_count'))
            != (review.registered_count, review.unavailable_count)
            or any(result.get(k) is not False for k in offer.FLAGS)
        ):
            raise _deny()
        fd = _folder(custody)
        pending = canonical(
            dict(
                schema=SCHEMA,
                offer_fingerprint=ref,
                intent_fingerprint=review.intent_fingerprint,
                approval_sha256=sha256(canonical(approval)).hexdigest(),
            )
        )
        if _read(fd, ref + '.review.json', LIMIT) != raw or _read(fd, ref + '.pending', LIMIT) != pending:
            raise _deny()
        _create(
            fd,
            ref + '.completed',
            canonical(
                dict(schema=SCHEMA, offer_fingerprint=ref, intent_fingerprint=review.intent_fingerprint, outcome=result)
            ),
        )
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def _cycle(request):
    _qualify_request(request)
    if request['phase'] != 'prepare-package':
        raise _deny()
    ref = sha256(
        canonical(dict(schema=SCHEMA, scope=request['scope'], catalog_fingerprint=request['catalog_fingerprint']))
    ).hexdigest()
    return 'generation-' + ref, canonical(dict(schema=SCHEMA, request=request))


def _optional(fd, name):
    try:
        return _read(fd, name, LIMIT)
    except FileNotFoundError:
        return None


def claim_owner_preparation(custody, request):
    """One immutable preparation claim per same-scope catalog, not per retry."""
    fd = None
    try:
        prefix, claim = _cycle(request)
        fd = _folder(custody, create=True)
        _create(fd, prefix + '.prepare.pending', claim)
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def link_owner_preparation(custody, request, review, *, now):
    fd = None
    try:
        prefix, claim = _cycle(request)
        ref, raw = _wire(review, now)
        if review.prepared_request != canonical(request):
            raise _deny()
        fd = _folder(custody)
        if _read(fd, prefix + '.prepare.pending', LIMIT) != claim or _read(fd, ref + '.review.json', LIMIT) != raw:
            raise _deny()
        _create(fd, prefix + '.prepare.review', canonical(dict(schema=SCHEMA, offer_fingerprint=ref)))
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def read_owner_preparation(custody, request, *, now):
    """Observe durable progress, never infer a retry from an incomplete claim."""
    fd = None
    try:
        prefix, claim = _cycle(request)
        fd = _folder(custody, create=True)
        previous = _optional(fd, prefix + '.prepare.pending')
        link = _optional(fd, prefix + '.prepare.review')
        if previous is None:
            if link is not None:
                raise _deny()
            return 'not_prepared', None
        if previous != claim:
            raise _deny()
        if link is None:
            return 'attempt_uncertain', None
        data = json.loads(link)
        if (
            type(data) is not dict
            or set(data) != {'schema', 'offer_fingerprint'}
            or data['schema'] != SCHEMA
            or canonical(data) != link
            or not _hex(data['offer_fingerprint'])
        ):
            raise _deny()
        ref = data['offer_fingerprint']
        pending = _optional(fd, ref + '.pending')
        completed = _optional(fd, ref + '.completed')
        # Release before using the same protected read routine (same lock).
        os.close(fd)
        fd = None
        review = read_owner_review(custody, ref, now=now)
        if review.prepared_request != canonical(request):
            raise _deny()
        if pending is None:
            if completed is not None:
                raise _deny()
            return 'approval_required', review
        p = json.loads(pending)
        if (
            type(p) is not dict
            or set(p) != {'schema', 'offer_fingerprint', 'intent_fingerprint', 'approval_sha256'}
            or p['schema'] != SCHEMA
            or p['offer_fingerprint'] != ref
            or p['intent_fingerprint'] != review.intent_fingerprint
            or not _hex(p['approval_sha256'])
            or canonical(p) != pending
        ):
            raise _deny()
        if completed is None:
            return 'attempt_uncertain', None
        result = json.loads(completed)
        outcome = result.get('outcome')
        if (
            type(result) is not dict
            or set(result) != {'schema', 'offer_fingerprint', 'intent_fingerprint', 'outcome'}
            or result['schema'] != SCHEMA
            or result['offer_fingerprint'] != ref
            or result['intent_fingerprint'] != review.intent_fingerprint
            or canonical(result) != completed
            or type(outcome) is not dict
            or outcome.get('state') != ('setup_recorded' if review.registered_count == 4 else 'setup_required')
            or (outcome.get('registered_count'), outcome.get('unavailable_count'))
            != (review.registered_count, review.unavailable_count)
            or any(outcome.get(k) is not False for k in offer.FLAGS)
        ):
            raise _deny()
        return 'completed', None
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def bind_completed_owner_review(custody, request, *, read_approval, clock):
    """Read existing exact completed review; never create or replay a claim.

    Every use requalifies the same immutable journal and the still-current
    independently committed App approval. Completion is setup evidence only,
    not combined deployment admission.
    """
    fd = None
    try:
        prefix, claim = _cycle(request)
        request_wire = canonical(request)
        fd = _folder(custody)
        identity = (os.fstat(fd).st_dev, os.fstat(fd).st_ino)
        pending_name, link_name = prefix + '.prepare.pending', prefix + '.prepare.review'
        link = _read(fd, link_name, LIMIT)
        data = json.loads(link)
        if (
            _read(fd, pending_name, LIMIT) != claim
            or type(data) is not dict
            or set(data) != {'schema', 'offer_fingerprint'}
            or data['schema'] != SCHEMA
            or canonical(data) != link
            or not _hex(data['offer_fingerprint'])
        ):
            raise _deny()
        ref = data['offer_fingerprint']
        records = {pending_name: claim, link_name: link}
        for name in (ref + '.review.json', ref + '.pending', ref + '.completed'):
            records[name] = _read(fd, name, LIMIT)
        os.close(fd)
        fd = None
        review = read_owner_review(custody, ref, now=clock())
        if review.prepared_request != request_wire or _wire(review, clock()) != (ref, records[ref + '.review.json']):
            raise _deny()
        offered = offer.parse_review_offer(review.offer_wire, now=clock())
        outcome = dict(
            state='setup_recorded' if review.registered_count == 4 else 'setup_required',
            registered_count=review.registered_count,
            unavailable_count=review.unavailable_count,
            **{flag: False for flag in offer.FLAGS},
        )
        completion = canonical(
            dict(schema=SCHEMA, offer_fingerprint=ref, intent_fingerprint=review.intent_fingerprint, outcome=outcome)
        )
        if records[ref + '.completed'] != completion:
            raise _deny()

        def read_records(current_fd):
            info = os.fstat(current_fd)
            if (info.st_dev, info.st_ino) != identity or any(
                _read(current_fd, name, LIMIT) != raw for name, raw in records.items()
            ):
                raise _deny()

        def current():
            owned = None
            try:
                if canonical(request) != request_wire:
                    raise _deny()
                owned = _folder(custody)
                read_records(owned)
                os.close(owned)
                owned = None
                approval = read_approval(ref)
                if (
                    type(approval) is not dict
                    or approval.get('schema') != 'kaori.automation.native_source_owner_approval.v1'
                    or approval.get('purpose') != offer.PURPOSE
                    or approval.get('state') != 'approved'
                    or approval.get('actor_id') != offered['source_owner_id']
                    or approval.get('offer_fingerprint') != ref
                    or any(
                        approval.get(k) != offered[k]
                        for k in (
                            'scope',
                            'catalog_fingerprint',
                            'deployment_ref',
                            'deployment_evidence_ref',
                            'expires_at',
                            'intent_fingerprint',
                        )
                    )
                    or any(approval.get(flag) is not False for flag in offer.FLAGS)
                    or records[ref + '.pending']
                    != canonical(
                        dict(
                            schema=SCHEMA,
                            offer_fingerprint=ref,
                            intent_fingerprint=review.intent_fingerprint,
                            approval_sha256=sha256(canonical(approval)).hexdigest(),
                        )
                    )
                ):
                    raise _deny()
                owned = _folder(custody)
                read_records(owned)
                if canonical(request) != request_wire or _wire(review, clock()) != (ref, records[ref + '.review.json']):
                    raise _deny()
                return json.loads(canonical(approval))
            except Exception:
                raise _deny() from None
            finally:
                if owned is not None:
                    os.close(owned)

        current()
        return review, current
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
