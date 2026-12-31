"""Separate public fresh-provider initialization decision (#5636).

The provider has no cluster identity before initialization. Bind instead to
the full installer identity, exact source, running operator, provider, database
and public provider TLS CA. The caller independently reads the live virgin
state before each exchange operation. This module cannot initialize, unseal,
or access any secret. A durable consumption claim refuses replay.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope

WINDOW = timedelta(minutes=5)
REQUEST_SCHEMA = 'kaori.native_fresh_preinit.request.v1'
APPROVAL_SCHEMA = 'kaori.native_fresh_preinit.approval.v1'
REQUEST = 'preinit.request.json'
APPROVAL = 'preinit.approval.json'
DELIVERED = 'preinit.delivered.json'
REFUSED = 'preinit.refused'
CLAIM = 'fresh-preinit.consumed.json'
DISPATCH = 'fresh-preinit.dispatch.json'
VIRGIN = {'initialized': False, 'sealed': True, 'storage_type': 'postgresql',
          'services': ['db', 'redis', 'secret-store'], 'provider_rows': 0, 'application_schema_objects': 0}


def _deny():
    return ValueError('Fresh provider initialization decision unqualified; preserve target')


@dataclass(frozen=True, slots=True, repr=False)
class PreInitBinding:
    project: str
    identity: str
    source: str
    operator_container: str
    operator_image: str
    provider_container: str
    provider_image: str
    database_container: str
    database_image: str
    provider_ca_sha256: str


@dataclass(frozen=True, slots=True, repr=False)
class PreInitRequest:
    binding: PreInitBinding
    session_nonce: str
    request_nonce: str
    issued: datetime
    raw: bytes

    @property
    def fingerprint(self):
        return sha256(self.raw).hexdigest()


def _valid(binding):
    if type(binding) is not PreInitBinding:
        return False
    identifiers = (binding.operator_container, binding.provider_container, binding.database_container)
    return (
        re.fullmatch(r'[a-f0-9]{64}', binding.identity) is not None
        and binding.project == 'kaori-dev-fresh-vscode-' + binding.identity[:16]
        and re.fullmatch(r'[a-f0-9]{40}', binding.source) is not None
        and len(set(identifiers)) == 3
        and all(re.fullmatch(r'[a-f0-9]{64}', cid) for cid in identifiers)
        and all(re.fullmatch(r'sha256:[a-f0-9]{64}', image)
                for image in (binding.operator_image, binding.provider_image, binding.database_image))
        and re.fullmatch(r'[a-f0-9]{64}', binding.provider_ca_sha256) is not None
    )


def virgin_status(status, rc, services):
    """Validate public native status readback; no fabricated cluster identity."""
    if (
        type(status) is not dict or type(rc) is not int or rc != 2
        or type(services) is not set or services != {'db', 'redis', 'secret-store'}
        or status.get('initialized') is not False or status.get('sealed') is not True
        or status.get('storage_type') != 'postgresql'
        or status.get('cluster_id') not in (None, '')
        or status.get('cluster_name') not in (None, '')
    ):
        raise _deny()


def request_wire(binding, session_nonce, request_nonce, issued):
    try:
        if (
            not _valid(binding)
            or re.fullmatch(r'[a-f0-9]{32}',session_nonce) is None
            or re.fullmatch(r'[a-f0-9]{32}',request_nonce) is None
            or session_nonce == request_nonce
            or type(issued) is not datetime or issued.utcoffset()!=timedelta(0)
        ):
            raise _deny()
        return public.canonical({
            'schema': REQUEST_SCHEMA, 'binding': asdict(binding),
            'session_nonce': session_nonce, 'request_nonce': request_nonce,
            'virgin_observation': VIRGIN,
            'issued_at': issued.isoformat(), 'expires_at': (issued+WINDOW).isoformat(),
            'provider_initialization_authorized': False, **public.FLAGS,
        })
    except Exception:
        raise _deny() from None


def read_request(raw, *, binding, session_nonce, request_nonce, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= delivery.LIMIT:
            raise _deny()
        issued = _time(json.loads(raw)['issued_at'])
        if (
            type(now) is not datetime or now.utcoffset()!=timedelta(0)
            or not issued <= now < issued+WINDOW
            or request_wire(binding,session_nonce,request_nonce,issued)!=raw
        ):
            raise _deny()
        return PreInitRequest(binding,session_nonce,request_nonce,issued,raw)
    except Exception:
        raise _deny() from None


def _current(request, now):
    if type(request) is not PreInitRequest or read_request(
        request.raw,binding=request.binding,session_nonce=request.session_nonce,
        request_nonce=request.request_nonce,now=now,
    ) != request:
        raise _deny()


def approval_payload(request, now):
    _current(request,now)
    return {
        'schema': APPROVAL_SCHEMA, 'binding': asdict(request.binding),
        'session_nonce': request.session_nonce, 'request_nonce': request.request_nonce,
        'request_sha256': request.fingerprint, 'decision': 'initialize-fresh-provider',
        'issued_at': now.isoformat(), 'expires_at': (request.issued+WINDOW).isoformat(),
        'provider_initialization_authorized': True, **public.FLAGS,
    }


def verify_approval(wire,pin,*,request,now):
    try:
        _current(request,now)
        value=_verify_envelope(wire,pin)
        issued=_time(value['issued_at'])
        if not request.issued<=issued<=now or approval_payload(request,issued)!=value:
            raise _deny()
        return value
    except Exception:
        raise _deny() from None


def _qualify(request, clock, qualify):
    _current(request,clock())
    observed=qualify()
    if type(observed) is not PreInitBinding or observed!=request.binding:
        raise _deny()
    now=clock()
    _current(request,now)
    return now


def _not_refused(fd):
    if REFUSED in os.listdir(fd):
        raise _deny()


def issue_request(folder,request,*,clock,qualify):
    try:
        _qualify(request,clock,qualify)
        with delivery._locked(folder) as fd:
            _not_refused(fd)
            if any(name in os.listdir(fd) for name in (REQUEST,APPROVAL,DELIVERED)):
                raise _deny()
            _current(request,clock())
            delivery._create(fd,REQUEST,request.raw)
            _qualify(request,clock,qualify)
    except Exception:
        raise _deny() from None


def _delivery_record(raw,wire):
    return public.canonical({
        'schema':'kaori.native_fresh_preinit.delivery.v1',
        'request_sha256':sha256(raw).hexdigest(),'approval_sha256':sha256(wire).hexdigest(),
        **public.FLAGS,
    })


def refuse(folder):
    """Cancel incomplete publication; never revoke a fully committed delivery."""
    try:
        with delivery._locked(folder) as fd:
            if DELIVERED in os.listdir(fd):
                try:
                    if delivery._read(fd,DELIVERED)==_delivery_record(
                        delivery._read(fd,REQUEST),delivery._read(fd,APPROVAL)
                    ):
                        return False
                except Exception:
                    pass
                # Partial or altered marker has no delivered authority.

            if REFUSED not in os.listdir(fd):
                delivery._create(fd,REFUSED,b'refused')
            elif delivery._read(fd,REFUSED)!=b'refused':
                raise _deny()
            return True
    except Exception:
        raise _deny() from None


def publish_approval(folder,request,pin,wire,*,clock,qualify):
    try:
        _qualify(request,clock,qualify)
        verify_approval(wire,pin,request=request,now=clock())
        with delivery._locked(folder) as fd:
            _not_refused(fd)
            if delivery._read(fd,REQUEST)!=request.raw:
                raise _deny()
            _qualify(request,clock,qualify)
            _current(request,clock())
            delivery._create(fd,APPROVAL,wire)
            if delivery._read(fd,REQUEST)!=request.raw or delivery._read(fd,APPROVAL)!=wire:
                raise _deny()
            verify_approval(wire,pin,request=request,now=clock())
            _qualify(request,clock,qualify)
            _current(request,clock())
            # Commit point: only after every mandatory host post-write check.
            # Native cannot consume the provisional approval in its absence.
            delivery._create(fd,DELIVERED,_delivery_record(request.raw,wire))
    except Exception:
        raise _deny() from None


def consume_approval(folder,state,request,pin,*,clock,qualify,qualify_consumed):
    try:
        _qualify(request,clock,qualify)
        if folder.resolve(strict=True)==state.resolve(strict=True):
            raise _deny()
        with delivery._locked(folder) as fd, delivery._locked(state) as native:
            _not_refused(fd)
            first,second=os.fstat(fd),os.fstat(native)
            if (first.st_dev,first.st_ino)==(second.st_dev,second.st_ino):
                raise _deny()
            if delivery._read(fd,REQUEST)!=request.raw:
                raise _deny()
            wire=delivery._read(fd,APPROVAL)
            delivered=_delivery_record(request.raw,wire)
            if delivery._read(fd,DELIVERED)!=delivered:
                raise _deny()
            verify_approval(wire,pin,request=request,now=clock())
            _qualify(request,clock,qualify)
            receipt=public.canonical({
                'schema':'kaori.native_fresh_preinit.consumption.v1',
                'request_sha256':request.fingerprint,'approval_sha256':sha256(wire).hexdigest(),
                **public.FLAGS,
            })
            _current(request,clock())
            delivery._create(native,CLAIM,receipt)
            if (delivery._read(native,CLAIM)!=receipt or delivery._read(fd,REQUEST)!=request.raw
                    or delivery._read(fd,APPROVAL)!=wire or delivery._read(fd,DELIVERED)!=delivered):
                raise _deny()
            _qualify(request,clock,lambda:qualify_consumed(receipt))
            verify_approval(wire,pin,request=request,now=clock())
            _current(request,clock())
            return request.fingerprint
    except Exception:
        raise _deny() from None


def respond(folder, *, claim_dir, request, pin, clock, qualify, inspect, approve, sign):
    """Require a separate human click and durable host signing claim."""
    try:
        if folder.resolve(strict=True)==claim_dir.resolve(strict=True):
            raise _deny()
        claim='fresh-preinit-'+request.session_nonce+'.pending'

        def current():
            _qualify(request,clock,qualify)
            with delivery._locked(folder) as fd:
                _not_refused(fd)
                if (APPROVAL in os.listdir(fd) or DELIVERED in os.listdir(fd) or delivery._read(fd,REQUEST)!=request.raw):
                    raise _deny()
            _current(request,clock())

        def readback():
            current()
            if inspect(request)!=request.fingerprint:
                raise _deny()
            current()

        with delivery._locked(claim_dir) as fd:
            if claim in os.listdir(fd):
                raise _deny()
        readback()
        if approve(request)!=request.fingerprint:
            raise _deny()
        readback()
        with delivery._locked(claim_dir) as fd:
            record=public.canonical({
                'schema':'kaori.native_fresh_preinit.host_signing_attempt.v1',
                'binding':asdict(request.binding),'request_sha256':request.fingerprint,
                **public.FLAGS,
            })
            delivery._create(fd,claim,record)
            readback()
            wire=sign(approval_payload(request,clock()))
            verify_approval(wire,pin,request=request,now=clock())
            readback()
            if delivery._read(fd,claim)!=record:
                raise _deny()
            publish_approval(folder,request,pin,wire,clock=clock,qualify=qualify)
        return request.fingerprint
    except Exception:
        raise _deny() from None


def virgin_markers(state, source, *, provider_count, app_count, consumed_claim=None, dispatch_claim=None):
    """Refuse existing or partially attempted native target; no secret reads."""
    from scripts.devcontainer import fresh_native_custody_records as records
    from scripts.devcontainer.fresh_lifecycle_stage_native import _file
    from scripts.devcontainer.portable_worker_custody_setup import MANAGED_TECHNICAL_CLAIM, _read_private

    try:
        if (
            re.fullmatch(r'[a-f0-9]{40}',source) is None
            or _read_private(state/'prepared-source',128)!=(source+'\n').encode('ascii')
            or provider_count!='0' or app_count!='0'
            or any(os.path.lexists(state/name) for name in (
                'cluster-id','installed-source','wizard-bootstrap-attempted','native-schema-ready',
                'native-local-recovery-verified','native-recovery-admitted','recovery-prepared',
                records.PREPARATION_CLAIM,records.PROVISION_CLAIM,records.NATIVE_PENDING,records.NATIVE_LEASE,
                records.PUBLICATION_PENDING,records.PUBLICATION_VERIFIED,MANAGED_TECHNICAL_CLAIM,
                'fresh-credential-consumer.pending','fresh-credential-consumer.session',
            ))
        ):
            raise _deny()
        if consumed_claim is None:
            if os.path.lexists(state/CLAIM):
                raise _deny()
        elif type(consumed_claim) is not bytes or _read_private(state/CLAIM,4096)!=consumed_claim:
            raise _deny()
        if dispatch_claim is None:
            if os.path.lexists(state/DISPATCH):
                raise _deny()
        elif consumed_claim is None or type(dispatch_claim) is not bytes or _read_private(state/DISPATCH,4096)!=dispatch_claim:
            raise _deny()
        _file(state/'native-preinit',0)
        _file(state/'postgres-runtime.input')
        with delivery._locked(state/'startup') as fd:
            if os.listdir(fd):
                raise _deny()
    except Exception:
        raise _deny() from None
