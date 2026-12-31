"""Create-only public request mailbox for the selected native credential wizard.

The host/native controller must independently qualify the actual mount, exact
source/session/peer and current lifecycle phase. A delivery receipt is only
transport completion, never proof that an administrator or recovery command
completed. There is no credential material in any mailbox record.
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from uuid import UUID

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public


def _deny():
    return ValueError('Fresh credential announcement unavailable; preserve target without retry')


PREFIX='credential-encrypted-bootstrap.json'


@dataclass(frozen=True,slots=True)
class EncryptedPrefix:
    project: str
    source: str
    session_nonce: str
    cluster_id: str
    scope_sha256: str
    custody_complete_sha256: str
    quorum_complete_sha256: str
    root_pending_sha256: str
    root_accepted_sha256: str


def prefix_wire(prefix):
    if (
        type(prefix) is not EncryptedPrefix
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}',prefix.project)
        or not re.fullmatch(r'[a-f0-9]{40}',prefix.source)
        or not re.fullmatch(r'[a-f0-9]{32}',prefix.session_nonce)
        or str(UUID(prefix.cluster_id))!=prefix.cluster_id
        or any(not re.fullmatch(r'[a-f0-9]{64}',value) for value in (
            prefix.scope_sha256,prefix.custody_complete_sha256,prefix.quorum_complete_sha256,
            prefix.root_pending_sha256,prefix.root_accepted_sha256))
    ):
        raise _deny()
    return public.canonical({'schema':'kaori.fresh_credential.encrypted_prefix.v1',**asdict(prefix),
        'first_protected_sequence':6,'plaintext_share_delivery':False,**public.FLAGS})


def authorize_encrypted_prefix(directory,prefix,*,qualify):
    try:
        wire=prefix_wire(prefix)
        if qualify()!=prefix:
            raise _deny()
        with delivery._locked(directory) as fd:
            if PREFIX in os.listdir(fd) or any(name.startswith('credential-') for name in os.listdir(fd)):
                raise _deny()
            delivery._create(fd,PREFIX,wire)
            if qualify()!=prefix or delivery._read(fd,PREFIX)!=wire:
                raise _deny()
    except Exception:
        raise _deny() from None


def _names(index):
    if type(index) is not int or not 1<=index<=len(native.STEPS):
        raise _deny()
    name=f'credential-{index:02d}'
    return name+'.request.json',name+'.delivered.json'


def _read(fd,index,project,source,session_nonce):
    req,_=_names(index)
    raw=delivery._read(fd,req)
    request=native._read_request(raw)
    if (request.project,request.source,request.session_nonce,request.sequence)!=(project,source,session_nonce,index):
        raise _deny()
    return request


def _receipt(request):
    return public.canonical({
        'schema':'kaori.fresh_credential.transport_delivery.v1',
        'request_sha256':sha256(native._wire(request)).hexdigest(),
        'sequence':request.sequence,'native_command_completion_authorized':False,
        **public.FLAGS,
    })


def _previous(fd,index,project,source,session_nonce,prefix=None,qualify_prefix=None):
    start=1
    if prefix is not None:
        if (
            (prefix.project,prefix.source,prefix.session_nonce)!=(project,source,session_nonce)
            or index<6 or not callable(qualify_prefix) or qualify_prefix()!=prefix
            or delivery._read(fd,PREFIX)!=prefix_wire(prefix)
            or any(name in os.listdir(fd) for n in range(1,6) for name in _names(n))
        ):
            raise _deny()
        start=6
    elif PREFIX in os.listdir(fd):
        raise _deny()
    for previous in range(start,index):
        _,receipt=_names(previous)
        request=_read(fd,previous,project,source,session_nonce)
        if delivery._read(fd,receipt)!=_receipt(request):
            raise _deny()


def announce(directory,request,*,prefix=None,qualify_prefix=None):
    try:
        raw=native._wire(request)
        req,receipt=_names(request.sequence)
        with delivery._locked(directory) as fd:
            _previous(fd,request.sequence,request.project,request.source,request.session_nonce,prefix,qualify_prefix)
            if req in os.listdir(fd) or receipt in os.listdir(fd):
                raise _deny()
            delivery._create(fd,req,raw)
    except Exception:
        raise _deny() from None


def read_next(directory,*,project,source,session_nonce,index,prefix=None,qualify_prefix=None):
    try:
        _,receipt=_names(index)
        with delivery._locked(directory) as fd:
            _previous(fd,index,project,source,session_nonce,prefix,qualify_prefix)
            if receipt in os.listdir(fd):
                raise _deny()
            return _read(fd,index,project,source,session_nonce)
    except Exception:
        raise _deny() from None


def mark_delivered(directory,request,*,prefix=None,qualify_prefix=None):
    try:
        _,receipt=_names(request.sequence)
        with delivery._locked(directory) as fd:
            _previous(fd,request.sequence,request.project,request.source,request.session_nonce,prefix,qualify_prefix)
            if _read(fd,request.sequence,request.project,request.source,request.session_nonce)!=request:
                raise _deny()
            delivery._create(fd,receipt,_receipt(request))
    except Exception:
        raise _deny() from None


def verify_encrypted_delivery_records(directory,prefix):
    """Historical transport readback, never authority for a native command."""
    try:
        wire=prefix_wire(prefix)
        with delivery._locked(directory) as fd:
            expected={PREFIX,*(name for index in range(6,len(native.STEPS)+1) for name in _names(index))}
            if {name for name in os.listdir(fd) if name.startswith('credential-')}!=expected or delivery._read(fd,PREFIX)!=wire:
                raise _deny()
            seen=set()
            for index in range(6,len(native.STEPS)+1):
                request=_read(fd,index,prefix.project,prefix.source,prefix.session_nonce)
                if request.request_nonce in seen or delivery._read(fd,_names(index)[1])!=_receipt(request):
                    raise _deny()
                seen.add(request.request_nonce)
        return True
    except Exception:
        raise _deny() from None


def wait_encrypted_delivery(directory,request,prefix,*,live,timeout=30):
    """Wait only for exact host acknowledgement; never repeat protected input."""
    import time

    if type(timeout) is not int or not 1<=timeout<=30 or not callable(live):
        raise _deny()
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        live()
        with delivery._locked(directory) as fd:
            # No callback under the mailbox lock. Live prefix is independently
            # checked immediately before and after exact durable readback.
            _previous(fd,request.sequence,request.project,request.source,request.session_nonce,prefix,lambda:prefix)
            if _read(fd,request.sequence,request.project,request.source,request.session_nonce)!=request:
                raise _deny()
            name=_names(request.sequence)[1]
            present=name in os.listdir(fd)
            if present and delivery._read(fd,name)!=_receipt(request):
                raise _deny()
        live()
        if present and time.monotonic()<deadline:
            return read_encrypted_delivery(directory,request,prefix)
        time.sleep(0.025)
    raise _deny()


def read_encrypted_delivery(directory,request,prefix):
    """Exact read of the current accepted request and its durable receipt."""
    with delivery._locked(directory) as fd:
        _previous(fd,request.sequence,request.project,request.source,request.session_nonce,prefix,lambda:prefix)
        if _read(fd,request.sequence,request.project,request.source,request.session_nonce)!=request:
            raise _deny()
        raw=delivery._read(fd,_names(request.sequence)[1])
        if raw!=_receipt(request):
            raise _deny()
        return raw


def verify_current_deliveries(directory,prefix,accepted):
    """Audit the exact previously accepted requests, not substituted valid rows."""
    if type(accepted) is not tuple:
        raise _deny()
    with delivery._locked(directory) as fd:
        if delivery._read(fd,PREFIX)!=prefix_wire(prefix):
            raise _deny()
        for index,(request,raw) in enumerate(accepted,6):
            if (request.sequence!=index or _read(fd,index,prefix.project,prefix.source,prefix.session_nonce)!=request
                    or raw!=_receipt(request) or delivery._read(fd,_names(index)[1])!=raw):
                raise _deny()
    return True
