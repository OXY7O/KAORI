"""Selected encrypted-init orchestration over qualified independent services.

No stock activation or external enrollment. Owner/observer dispatch adapters
must be independently authenticated, one-shot, and bound to the selected
scope. Durable records, not IPC acknowledgements, qualify completion.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict
from hashlib import sha256

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_init_completion as completion
from scripts.devcontainer import fresh_native_init_control as control
from scripts.devcontainer import fresh_native_provider_executor as executor


def _deny():
    return ValueError('Selected native initialization supervisor unqualified; preserve target without retry')


def read_capture_result(state,capture,attempt):
    """Read exact public completion; no caller-supplied result authority."""
    with custody._locked_external(state,capture.target) as fd:
        raw=delivery._read(fd,executor.CAPTURE_COMPLETE)
        data=json.loads(raw)
        result=executor.CapturedOutput(data['attempt_sha256'],data['output_sha256'],data['returncode'],tuple(data['ciphertext_sha256']))
        if raw!=executor._capture_wire(result):
            raise _deny()
    executor._read_capture(state,capture,attempt,result)
    return result


def _wait_record(state,target,success,refusal,*,live,deadline):
    while time.monotonic()<deadline:
        live()
        with custody._locked_external(state,target) as fd:
            names=set(os.listdir(fd))
            if refusal in names:
                raise _deny()
            if success in names:
                break
        time.sleep(0.05)
    else:
        raise _deny()
    live()
    if time.monotonic()>=deadline:
        raise _deny()


def run_selected_init(state,selected,capture,scope,*,clock,qualify_before,qualify_target,qualify_dispatch,
                      qualify_capture,qualify_owner,qualify_observer,qualify_daemon,read_public_digest,
                      request_owner,request_observer,read_daemon,read_seal,deadline):
    """Bridge exact existing executor to durable independent capture+observer.

    Request callbacks are public-only notifications; their response is
    ignored. An uncertain launch never automatically replays. Runtime
    adapters still need the enrolled cross-process transport and actual
    durable external directories before invoking this selection.
    """
    if (
        type(scope) is not completion.CompletionObserver or scope.capture_owner.capture!=capture
        or not all(callable(callback) for callback in (request_owner,request_observer,qualify_owner,qualify_observer,
            qualify_daemon,read_daemon,read_seal))
    ):
        raise _deny()
    selected_owner=scope.capture_owner
    command=executor.bound_init_plan(selected,read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)
    attempt=executor.init_attempt(selected,command)
    if selected_owner.attempt_sha256!=sha256(attempt).hexdigest():
        raise _deny()
    requested_owner=False
    requested_observer=False
    captured=None

    def current():
        # Approval TTL gates the initial mutation in the owner; it does
        # not discard valid post-dispatch ciphertext on expiry.
        if (qualify_dispatch()!=selected.dispatch or qualify_target()!=selected.target or qualify_capture()!=capture
                or qualify_owner()!=selected_owner or qualify_observer()!=scope or qualify_daemon()!=scope.daemon
                or executor.bound_init_plan(selected,read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)!=command
                or time.monotonic()>=deadline):
            raise _deny()

    def verify_completion(attempt_sha,output_sha):
        if (
            not requested_owner or not requested_observer or captured is None
            or (attempt_sha,output_sha)!=(sha256(attempt).hexdigest(),captured.output_sha256)
        ):
            raise _deny()
        current()
        if read_capture_result(state,capture,attempt)!=captured:
            raise _deny()
        return completion.read_completion(state,selected,capture,captured,command,attempt,scope,clock=clock,
            qualify_observer=qualify_observer,qualify_owner=qualify_owner,qualify_capture=qualify_capture,
            qualify_daemon=qualify_daemon,qualify_attempt=lambda:attempt,qualify_dispatch=qualify_dispatch,
            read_public_digest=read_public_digest,read_daemon=read_daemon,read_seal=read_seal)

    def run_captured(offered,raw):
        nonlocal requested_owner,requested_observer,captured
        if requested_owner or requested_observer or offered!=command or raw!=attempt:
            raise _deny()
        current()
        requested_owner=True
        # Public notification only; never parse returned material or accept
        # a claimed success. No ambiguous dispatch retry is available.
        request_owner(selected_owner,command,attempt)
        _wait_record(state,capture.target,executor.CAPTURE_COMPLETE,executor.CAPTURE_REFUSED,live=current,deadline=deadline)
        captured=read_capture_result(state,capture,attempt)
        if captured.returncode!=0:
            raise _deny()
        owner.read_owner_dispatch(state,selected_owner,selected,command,attempt)
        current()
        requested_observer=True
        request_observer(scope,captured,command,attempt)
        _wait_record(state,scope.receipt,completion.COMMITTED,completion.REFUSED,live=current,deadline=deadline)
        verify_completion(sha256(attempt).hexdigest(),captured.output_sha256)
        return captured

    return executor.execute_encrypted_init(state,selected,clock=clock,qualify_before=qualify_before,
        qualify_target=qualify_target,qualify_dispatch=qualify_dispatch,read_public_digest=read_public_digest,
        qualify_completion=verify_completion,capture=capture,qualify_capture=qualify_capture,run_captured=run_captured)


def owner_scope_digest(selected_owner):
    return sha256(owner.claim_wire(selected_owner)).hexdigest()


def observer_scope_digest(scope,captured):
    return sha256(public.canonical({'owner_claim_sha256':owner_scope_digest(scope.capture_owner),
        'daemon':asdict(scope.daemon),'observer':asdict(scope.observer),'pin':scope.pin,
        'enrollment_sha256':scope.enrollment_sha256,'receipt_path_sha256':sha256(os.fsencode(scope.receipt.directory)).hexdigest(),
        'receipt_identity':asdict(scope.receipt.directory_identity),'capture_sha256':sha256(executor._capture_wire(captured)).hexdigest()})).hexdigest()


def verify_control(state,selected,capture,scope,binding,role,attempt,*,captured=None,other_control=None):
    if (
        type(binding) is not control.ControlBinding or binding.role!=role
        or type(binding.control) is not custody.CustodyTarget
        or binding.operation_ref!=selected.operation_ref or binding.attempt_sha256!=sha256(attempt).hexdigest()
        or binding.dispatcher!=scope.capture_owner.dispatcher
        or binding.service!=(scope.capture_owner.owner if role=='capture-owner' else scope.observer)
        or binding.service_enrollment_sha256!=(scope.capture_owner.independent_owner_receipt_sha256 if role=='capture-owner' else scope.enrollment_sha256)
        or (role=='completion-observer' and binding.server_pin!=scope.pin)
        or binding.scope_sha256!=(owner_scope_digest(scope.capture_owner) if role=='capture-owner' else observer_scope_digest(scope,captured))
        or (binding.control.readiness,binding.control.recipient_fingerprints)!=(capture.target.readiness,capture.target.recipient_fingerprints)
    ):
        raise _deny()
    directories=(selected.target,capture.target,scope.capture_owner.claim,scope.receipt)
    if other_control is not None:
        directories=(*directories,other_control.control)
    if (
        any(binding.control.directory==target or binding.control.directory in target.parents or target in binding.control.directory.parents
            for target in (state,*(value.directory for value in directories)))
        or (binding.control.directory_identity.device,binding.control.directory_identity.inode) in
            {(value.directory_identity.device,value.directory_identity.inode) for value in directories}
    ):
        raise _deny()
    custody._external_current(state,binding.control)
    return binding


def run_selected_control_init(state,selected,capture,scope,*,owner_control,observer_control_for,
                              qualify_owner_control,qualify_observer_control,sign_owner_request,sign_observer_request,**qualifiers):
    """Actual public signed AF_UNIX notification path for the selected supervisor."""
    clock=qualifiers['clock']
    def request_owner(_selected_owner,_command,attempt):
        verified=verify_control(state,selected,capture,scope,owner_control,'capture-owner',attempt)
        control.request_control(state,verified,clock=clock,qualify=qualify_owner_control,sign=sign_owner_request)

    def request_observer(_scope,captured,_command,attempt):
        binding=observer_control_for(captured)
        verified=verify_control(state,selected,capture,scope,binding,'completion-observer',attempt,
            captured=captured,other_control=owner_control)
        control.request_control(state,verified,clock=clock,qualify=qualify_observer_control,sign=sign_observer_request)

    return run_selected_init(state,selected,capture,scope,request_owner=request_owner,request_observer=request_observer,**qualifiers)


def serve_capture_owner(state,selected,capture,scope,command,attempt,binding,*,clock,qualify_control,sign_control,
                        qualify_owner,qualify_selected,qualify_capture,qualify_dispatch,read_public_digest):
    verify_control(state,selected,capture,scope,binding,'capture-owner',attempt)
    if executor.bound_init_plan(selected,read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)!=command:
        raise _deny()
    with control.ControlServer(state,binding,clock=clock,qualify=qualify_control,sign=sign_control) as server:
        return server.serve(lambda:owner.execute_capture_owner(state,selected,capture,attempt,scope.capture_owner,
            clock=clock,qualify_owner=qualify_owner,qualify_selected=qualify_selected,qualify_capture=qualify_capture,
            qualify_dispatch=qualify_dispatch,read_public_digest=read_public_digest))


def serve_completion_observer(state,selected,capture,scope,captured,command,attempt,binding,*,qualify_control,sign_control,
                              sign_completion,**qualifiers):
    verify_control(state,selected,capture,scope,binding,'completion-observer',attempt,captured=captured)
    if read_capture_result(state,capture,attempt)!=captured:
        raise _deny()
    with control.ControlServer(state,binding,clock=qualifiers['clock'],qualify=qualify_control,sign=sign_control) as server:
        return server.serve(lambda:completion.publish_completion(state,selected,capture,captured,command,attempt,scope,
            sign=sign_completion,**qualifiers))
