"""Selected composed lifecycle, real signatures and synthetic native worker evidence."""
import os
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_daemon_observer as daemon
from scripts.devcontainer import fresh_native_init_completion as completion
from scripts.devcontainer import fresh_native_init_control as control
from scripts.devcontainer import fresh_native_init_supervisor as supervisor
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from tests.unit.test_fresh_encrypted_custody_5636 import context
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_native_executor_5636 import init_output
from tests.unit.test_fresh_native_executor_5636 import quarantine_directory as quarantine_directory


@pytest.mark.parametrize('fault',['none','false-owner-ack','false-observer-ack','wrong-control-scope','wrong-observer-pin'])
def test_selected_init_requires_durable_records_not_notifications(tmp_path,monkeypatch,external_directory,quarantine_directory,fault):
    custody,dispatch,state,target,values=context(tmp_path,monkeypatch,external_directory)
    now=datetime.now(UTC)
    selected=executor.InitAdmission(dispatch,target,'a'*64,now,now+timedelta(seconds=90))
    capture=executor.CaptureLease(replace(target,directory=quarantine_directory,
        directory_identity=custody.observe_directory(quarantine_directory)),selected.operation_ref,'b'*64)
    plan=dict(zip(executor.admission.RECIPIENT_PATHS,(*target.readiness.share_recipient_sha256,
        target.readiness.root_recipient_sha256),strict=True))
    command=executor.bound_init_plan(selected,read_public_digest=plan.__getitem__,qualify_dispatch=lambda:dispatch)
    attempt=executor.init_attempt(selected,command)
    actual=owner.observe_process(os.getpid())
    key=Ed25519PrivateKey.generate()
    ident=daemon.DaemonIdentity(1,2,0,3,'1.57','c'*64)
    calls=[]
    with TemporaryDirectory(prefix='kaori-supervisor-owner-',dir='/dev/shm') as owner_dir, TemporaryDirectory(prefix='kaori-supervisor-observer-',dir='/dev/shm') as receipt_dir, TemporaryDirectory(prefix='kaori-owner-control-',dir='/dev/shm') as oc_dir, TemporaryDirectory(prefix='kaori-observer-control-',dir='/dev/shm') as ob_dir:
        claim=replace(target,directory=Path(owner_dir),directory_identity=custody.observe_directory(Path(owner_dir)))
        receipt=replace(target,directory=Path(receipt_dir),directory_identity=custody.observe_directory(Path(receipt_dir)))
        capture_owner=owner.CaptureOwner(selected.operation_ref,sha256(attempt).hexdigest(),sha256(public.canonical(command)).hexdigest(),
            capture,claim,replace(actual,pid=actual.pid+100),replace(actual,pid=actual.pid+200),
            owner.ExecutableIdentity('/usr/bin/docker',1,2,'d'*64),'e'*64,'f'*64)
        scope=completion.CompletionObserver(capture_owner,ident,actual,key.public_key().public_bytes_raw().hex(),'2'*64,receipt)
        dispatched=owner.dispatch_value(capture_owner,selected,command,attempt,now)
        observed=daemon.ExecEvidence(sha256(attempt).hexdigest(),capture_owner.command_sha256,
            sha256(owner.dispatch_wire(dispatched)).hexdigest(),sha256(public.canonical(asdict(ident))).hexdigest(),
            dispatch.binding.provider_container,dispatch.binding.provider_image,'1'*64,
            (int(now.timestamp())+1)*1_000_000_000,(int(now.timestamp())+2)*1_000_000_000,(int(now.timestamp())+3)*1_000_000_000,0)
        seal=quorum.SealObservation(dispatch.binding,True,0,'',None)
        kwargs=dict(clock=lambda:now+timedelta(seconds=4),qualify_observer=lambda:scope,qualify_owner=lambda:capture_owner,qualify_capture=lambda:capture,
            qualify_daemon=lambda:ident,qualify_dispatch=lambda:dispatch,
            read_public_digest=plan.__getitem__,read_daemon=lambda:observed,read_seal=lambda:seal)
        def request_owner(bound,offered,raw):
            calls.append('owner')
            assert (bound,offered,raw)==(capture_owner,command,attempt)
            if fault=='false-owner-ack':
                return 'unverified-success'
            for path,wire in ((claim.directory/owner.CLAIM,owner.claim_wire(capture_owner)),(claim.directory/owner.DISPATCH,owner.dispatch_wire(dispatched))):
                path.touch(mode=0o600)
                path.write_bytes(wire)
            executor.capture_output(state,capture,attempt,init_output(values),returncode=0)
            return 'not-authority'
        def request_observer(bound,result,offered,raw):
            calls.append('observer')
            assert (bound,offered,raw)==(scope,command,attempt)
            if fault=='false-observer-ack':
                return 'unverified-success'
            completion.publish_completion(state,selected,capture,result,command,attempt,scope,sign=key.sign,
                qualify_attempt=lambda:attempt,**kwargs)
        args=dict(qualify_before=lambda:selected,qualify_target=lambda:target,deadline=time.monotonic()+(1 if fault!='none' else 20),**kwargs)
        oc=replace(target,directory=Path(oc_dir),directory_identity=custody.observe_directory(Path(oc_dir)))
        ob=replace(target,directory=Path(ob_dir),directory_identity=custody.observe_directory(Path(ob_dir)))
        control_owner=control.ControlBinding('capture-owner',selected.operation_ref,sha256(attempt).hexdigest(),
            '0'*64 if fault=='wrong-control-scope' else supervisor.owner_scope_digest(capture_owner),'4'*32,oc,capture_owner.dispatcher,capture_owner.owner,'5'*64,'6'*64,capture_owner.independent_owner_receipt_sha256,now,now+timedelta(seconds=30))
        control_observer=[]
        captured_result=[]
        def for_observer(result):
            captured_result.append(result)
            value=control.ControlBinding('completion-observer',selected.operation_ref,sha256(attempt).hexdigest(),
                supervisor.observer_scope_digest(scope,result),'7'*32,ob,capture_owner.dispatcher,scope.observer,'5'*64,'8'*64 if fault=='wrong-observer-pin' else scope.pin,scope.enrollment_sha256,now,now+timedelta(seconds=30))
            control_observer.append(value)
            return value
        def notify(_state,binding,**_kwargs):
            if binding.role=='capture-owner':
                assert binding==control_owner
                return request_owner(capture_owner,command,attempt)
            assert binding==control_observer[0]
            return request_observer(scope,captured_result[0],command,attempt)
        monkeypatch.setattr(control,'request_control',notify)
        args.update(owner_control=control_owner,observer_control_for=for_observer,qualify_owner_control=lambda:control_owner,
            qualify_observer_control=lambda:control_observer[0],sign_owner_request=key.sign,sign_observer_request=key.sign)
        if fault=='none':
            saved=supervisor.run_selected_control_init(state,selected,capture,scope,**args)
            assert saved.ciphertext_sha256==tuple(sha256(value).hexdigest() for value in values)
            assert (state/executor.COMPLETE).exists() and calls==['owner','observer']
        else:
            with pytest.raises(ValueError):
                supervisor.run_selected_control_init(state,selected,capture,scope,**args)
            assert not (state/executor.COMPLETE).exists() and (state/executor.PENDING).exists()
            assert calls==([] if fault=='wrong-control-scope' else ['owner'] if fault in {'false-owner-ack','wrong-observer-pin'} else ['owner','observer'])
