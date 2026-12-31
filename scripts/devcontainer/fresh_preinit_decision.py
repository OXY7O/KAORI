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
REFUSED = 'preinit.refused'
CLAIM = 'fresh-preinit.consumed.json'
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


def _qualify(request, now, qualify):
    _current(request,now)
    observed=qualify()
    if type(observed) is not PreInitBinding or observed!=request.binding:
        raise _deny()


def _not_refused(fd):
    if REFUSED in os.listdir(fd):
        raise _deny()


def issue_request(folder,request,*,now,qualify):
    try:
        _qualify(request,now,qualify)
        with delivery._locked(folder) as fd:
            _not_refused(fd)
            if REQUEST in os.listdir(fd) or APPROVAL in os.listdir(fd):
                raise _deny()
            delivery._create(fd,REQUEST,request.raw)
            _qualify(request,now,qualify)
    except Exception:
        raise _deny() from None


def refuse(folder):
    """Cancel a pending pre-init decision without revoking a delivered one."""
    try:
        with delivery._locked(folder) as fd:
            if APPROVAL in os.listdir(fd):
                return False
            if REFUSED not in os.listdir(fd):
                delivery._create(fd,REFUSED,b'refused')
            elif delivery._read(fd,REFUSED)!=b'refused':
                raise _deny()
            return True
    except Exception:
        raise _deny() from None


def publish_approval(folder,request,pin,wire,*,now,qualify):
    try:
        _qualify(request,now,qualify)
        verify_approval(wire,pin,request=request,now=now)
        with delivery._locked(folder) as fd:
            _not_refused(fd)
            if delivery._read(fd,REQUEST)!=request.raw:
                raise _deny()
            _qualify(request,now,qualify)
            delivery._create(fd,APPROVAL,wire)
            if delivery._read(fd,REQUEST)!=request.raw or delivery._read(fd,APPROVAL)!=wire:
                raise _deny()
            verify_approval(wire,pin,request=request,now=now)
            _qualify(request,now,qualify)
    except Exception:
        raise _deny() from None


def consume_approval(folder,state,request,pin,*,now,qualify):
    try:
        _qualify(request,now,qualify)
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
            verify_approval(wire,pin,request=request,now=now)
            _qualify(request,now,qualify)
            receipt=public.canonical({
                'schema':'kaori.native_fresh_preinit.consumption.v1',
                'request_sha256':request.fingerprint,'approval_sha256':sha256(wire).hexdigest(),
                **public.FLAGS,
            })
            delivery._create(native,CLAIM,receipt)
            if (delivery._read(native,CLAIM)!=receipt or delivery._read(fd,REQUEST)!=request.raw
                    or delivery._read(fd,APPROVAL)!=wire):
                raise _deny()
            _qualify(request,now,qualify)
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
            now=clock()
            _qualify(request,now,qualify)
            with delivery._locked(folder) as fd:
                _not_refused(fd)
                if APPROVAL in os.listdir(fd) or delivery._read(fd,REQUEST)!=request.raw:
                    raise _deny()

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
            publish_approval(folder,request,pin,wire,now=clock(),qualify=qualify)
        return request.fingerprint
    except Exception:
        raise _deny() from None


def virgin_markers(state, source, *, provider_count, app_count):
    """Refuse existing or partially attempted native target; no secret reads."""
    from scripts.devcontainer.fresh_lifecycle_stage_native import _file
    from scripts.devcontainer.portable_worker_custody_setup import _read_private

    try:
        if (
            re.fullmatch(r'[a-f0-9]{40}',source) is None
            or _read_private(state/'prepared-source',128)!=(source+'\n').encode('ascii')
            or provider_count!='0' or app_count!='0'
            or any(os.path.lexists(state/name) for name in (
                'cluster-id','installed-source','wizard-bootstrap-attempted','native-schema-ready',
                'native-local-recovery-verified','native-recovery-admitted','recovery-prepared',
                'fresh-custody-native-pending.json','fresh-custody-publication.pending',
                'fresh-custody-publication.verified','fresh-credential-consumer.pending','fresh-credential-consumer.session',
            ))
        ):
            raise _deny()
        _file(state/'native-preinit',0)
        _file(state/'postgres-runtime.input')
        with delivery._locked(state/'startup') as fd:
            if os.listdir(fd):
                raise _deny()
    except Exception:
        raise _deny() from None
