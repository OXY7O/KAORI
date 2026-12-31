"""Public pre-init request transport and native/host orchestration.

No provider mutation. The stock launcher must select this guarded bridge only
after the protected credential/custodian and browser trust path is qualified.
The native wait returns only a consumed public decision; it never initializes.
"""
from __future__ import annotations

import json
import os
import secrets
import stat
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime

from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_lifecycle_stage_native as stage
from scripts.devcontainer import fresh_native_custody_exchange as exchange
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_custody_retirement as finish
from scripts.devcontainer import fresh_preinit_decision as decision
from scripts.devcontainer import fresh_preinit_native as native


def _deny():
    return ValueError('Fresh pre-init bridge unavailable; preserve target without retry')


def _read(folder):
    with delivery._locked(folder) as fd:
        decision._not_refused(fd)
        return delivery._read(fd,decision.REQUEST)


def read_host_request(folder,*,identity,source,operator_image,session_nonce,now):
    try:
        raw=_read(folder)
        data=json.loads(raw)
        binding=decision.PreInitBinding(**data['binding'])
        if (binding.identity,binding.source,binding.operator_image)!=(identity,source,operator_image):
            raise _deny()
        return decision.read_request(raw,binding=binding,session_nonce=session_nonce,
                                     request_nonce=data['request_nonce'],now=now)
    except Exception:
        raise _deny() from None


def respond_host(folder,*,claim_dir,request,pin,clock,qualify,inspect,approve,sign):
    try:
        return decision.respond(folder,claim_dir=claim_dir,request=request,pin=pin,clock=clock,
                                qualify=qualify,inspect=inspect,approve=approve,sign=sign)
    except Exception:
        decision.refuse(folder)
        raise _deny() from None


def wait_native_exchange(folder,state,binding,nonce,pin,*,clock,qualify,qualify_consumed,pause=time.sleep):
    """Exchange one request, observe independent state on both sides of claim."""
    try:
        # Never reopen a consumed session. Actual native caller supplies only
        # the canonical verified state path, not a caller-chosen directory.
        if os.path.lexists(state/decision.CLAIM):
            raise _deny()
        now=clock()
        args=dict(binding=binding,session_nonce=nonce,request_nonce=secrets.token_hex(16))
        request=decision.read_request(decision.request_wire(issued=now,**args),now=now,**args)
        decision.issue_request(folder,request,clock=clock,qualify=qualify)
        deadline=time.monotonic()+decision.WINDOW.total_seconds()
        while time.monotonic()<deadline:
            decision._qualify(request,clock,qualify)
            with delivery._locked(folder) as fd:
                decision._not_refused(fd)
                if delivery._read(fd,decision.REQUEST)!=request.raw:
                    raise _deny()
                approved=decision.DELIVERED in os.listdir(fd)
            if approved:
                return decision.consume_approval(folder,state,request,pin,clock=clock,
                    qualify=qualify,qualify_consumed=qualify_consumed)
            pause(1)
        raise _deny()
    except Exception:
        raise _deny() from None


def _mount(nonce):
    row=exchange._mount_row(stage.STAGES)
    info=stage.STAGES.lstat()
    if (
        not row[3].endswith('/kaori-fresh-lifecycle-'+nonce)
        or 'rw' not in row[5].split(',') or 'ro' in row[5].split(',')
        or not stat.S_ISDIR(info.st_mode) or info.st_uid!=1000 or stat.S_IMODE(info.st_mode)!=0o700
        or os.statvfs(stage.STAGES).f_flag&os.ST_RDONLY
    ):
        raise _deny()
    return info.st_dev,info.st_ino


def _current(project,*,independent,consumed_claim=None,dispatch_claim=None):
    value=native.current(project,independent=independent,consumed_claim=consumed_claim,dispatch_claim=dispatch_claim)
    state=finish._state(project)
    binding,nonce,pin,selection,owner_mount=value
    return binding,nonce,pin,selection,owner_mount,_mount(nonce),state


def wait_native(project):
    """Fixed canonical-target native side. No reference to arbitrary paths."""
    expected=_current(project,independent=False)
    binding,nonce,pin,_,_,_,state=expected

    def qualify(consumed_claim=None):
        if _current(project,independent=False,consumed_claim=consumed_claim)!=expected:
            raise _deny()
        return binding

    result=wait_native_exchange(stage.STAGES,state,binding,nonce,pin,clock=lambda:datetime.now(UTC),
                                qualify=qualify,qualify_consumed=qualify)
    # Caller receives only the decision consumed during this invocation.
    # It must not treat an old claim as authority to resume initialization.
    return result


def claim_native_dispatch(project,request_fingerprint,readiness,qualify_escrow):
    """Exact native dispatch claim under the already held wizard/lifecycle locks.

    Returns public decision metadata only. A future native encrypted-output
    initializer must be selected after the external escrow/custodian path is
    qualified. No provider command is executed here.
    """
    from scripts.devcontainer import fresh_native_bootstrap_admission as admission
    from scripts.devcontainer.portable_worker_custody_setup import _read_private

    state=finish._state(project)
    consumed=_read_private(state/decision.CLAIM,4096)
    expected=_current(project,independent=False,consumed_claim=consumed)
    binding,nonce,pin,_,_,_,bound_state=expected
    if bound_state!=state:
        raise _deny()
    raw=_read(stage.STAGES)
    value=decision.read_request(raw,binding=binding,session_nonce=nonce,
        request_nonce=json.loads(raw)['request_nonce'],now=datetime.now(UTC))
    if value.fingerprint!=request_fingerprint:
        raise _deny()

    def qualify(claim,dispatch=None):
        if claim!=consumed or _current(project,independent=False,consumed_claim=claim,dispatch_claim=dispatch)!=expected:
            raise _deny()
        return binding

    return admission.claim_dispatch(stage.STAGES,state,value,pin,readiness,clock=lambda:datetime.now(UTC),
        qualify_consumed=qualify,qualify_dispatched=qualify,qualify_escrow=qualify_escrow)


def inspect_native(project,*,request):
    """Independent native inspector with or without reading the exchange lock.

    Binding-only is used inside host publication locks to avoid recursive flock.
    Request inspection proves the exact fingerprint outside those locks.
    """
    expected=_current(project,independent=True)
    binding,nonce,_,_,_,_,_=expected
    value={'binding':asdict(binding),'session_nonce':nonce}
    if request:
        raw=_read(stage.STAGES)
        request_value=decision.read_request(raw,binding=binding,session_nonce=nonce,
            request_nonce=json.loads(raw)['request_nonce'],now=datetime.now(UTC))
        value['request_sha256']=request_value.fingerprint
    if _current(project,independent=True)!=expected:
        raise _deny()
    if request and _read(stage.STAGES)!=raw:
        raise _deny()
    return public.canonical(value)


if __name__=='__main__':
    try:
        if len(sys.argv)==3 and sys.argv[1]=='inspect-request':
            print(inspect_native(sys.argv[2],request=True).decode('ascii'))
        elif len(sys.argv)==3 and sys.argv[1]=='inspect-binding':
            print(inspect_native(sys.argv[2],request=False).decode('ascii'))
        elif len(sys.argv)==3 and sys.argv[1]=='wait':
            print(wait_native(sys.argv[2]))
        else:
            raise _deny()
    except Exception:
        raise SystemExit('ABORT: fresh pre-init bridge unavailable; preserve target') from None
