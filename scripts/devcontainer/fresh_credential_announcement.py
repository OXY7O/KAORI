"""Create-only public request mailbox for the selected native credential wizard.

The host/native controller must independently qualify the actual mount, exact
source/session/peer and current lifecycle phase. A delivery receipt is only
transport completion, never proof that an administrator or recovery command
completed. There is no credential material in any mailbox record.
"""
from __future__ import annotations

import os
from hashlib import sha256

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public


def _deny():
    return ValueError('Fresh credential announcement unavailable; preserve target without retry')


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


def _previous(fd,index,project,source,session_nonce):
    for previous in range(1,index):
        _,receipt=_names(previous)
        request=_read(fd,previous,project,source,session_nonce)
        if delivery._read(fd,receipt)!=_receipt(request):
            raise _deny()


def announce(directory,request):
    try:
        raw=native._wire(request)
        req,receipt=_names(request.sequence)
        with delivery._locked(directory) as fd:
            _previous(fd,request.sequence,request.project,request.source,request.session_nonce)
            if req in os.listdir(fd) or receipt in os.listdir(fd):
                raise _deny()
            delivery._create(fd,req,raw)
    except Exception:
        raise _deny() from None


def read_next(directory,*,project,source,session_nonce,index):
    try:
        _,receipt=_names(index)
        with delivery._locked(directory) as fd:
            _previous(fd,index,project,source,session_nonce)
            if receipt in os.listdir(fd):
                raise _deny()
            return _read(fd,index,project,source,session_nonce)
    except Exception:
        raise _deny() from None


def mark_delivered(directory,request):
    try:
        _,receipt=_names(request.sequence)
        with delivery._locked(directory) as fd:
            _previous(fd,request.sequence,request.project,request.source,request.session_nonce)
            if _read(fd,request.sequence,request.project,request.source,request.session_nonce)!=request:
                raise _deny()
            delivery._create(fd,receipt,_receipt(request))
    except Exception:
        raise _deny() from None
