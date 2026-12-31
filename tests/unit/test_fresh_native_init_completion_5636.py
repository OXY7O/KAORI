"""Separate synthetic observer signatures; no provider commands or authority."""
import os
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
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from tests.unit.test_fresh_encrypted_custody_5636 import context
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_native_executor_5636 import init_output
from tests.unit.test_fresh_native_executor_5636 import quarantine_directory as quarantine_directory


@pytest.mark.parametrize('fault',['none','wrong-seal','foreign-daemon','wrong-signer','same-observer','tampered-receipt','post-publication-drift','future-daemon'])
def test_signed_native_init_completion_binds_all_existing_evidence(tmp_path,monkeypatch,external_directory,quarantine_directory,fault):
    custody,dispatch,state,target,values=context(tmp_path,monkeypatch,external_directory)
    now=datetime.now(UTC)
    selected=executor.InitAdmission(dispatch,target,'a'*64,now,now+timedelta(seconds=90))
    capture=executor.CaptureLease(replace(target,directory=quarantine_directory,
        directory_identity=custody.observe_directory(quarantine_directory)),selected.operation_ref,'b'*64)
    plan=dict(zip(executor.admission.RECIPIENT_PATHS,(*target.readiness.share_recipient_sha256,
        target.readiness.root_recipient_sha256),strict=True))
    command=executor.bound_init_plan(selected,read_public_digest=plan.__getitem__,qualify_dispatch=lambda:dispatch)
    attempt=executor.init_attempt(selected,command)
    for path,raw in ((state/executor.PENDING,attempt),(quarantine_directory/executor.CAPTURE_PENDING,executor._capture_marker(capture,attempt))):
        path.touch(mode=0o600)
        path.write_bytes(raw)
    captured=executor.capture_output(state,capture,attempt,init_output(values),returncode=0)
    actual=owner.observe_process(os.getpid())
    pin=Ed25519PrivateKey.generate()
    other=Ed25519PrivateKey.generate()
    ident=daemon.DaemonIdentity(1,2,0,3,'1.57','c'*64)
    with TemporaryDirectory(prefix='kaori-observer-owner-',dir='/dev/shm') as owner_dir, TemporaryDirectory(prefix='kaori-observer-receipt-',dir='/dev/shm') as receipt_dir:
        claim=replace(target,directory=Path(owner_dir),directory_identity=custody.observe_directory(Path(owner_dir)))
        receipt=replace(target,directory=Path(receipt_dir),directory_identity=custody.observe_directory(Path(receipt_dir)))
        capture_owner=owner.CaptureOwner(selected.operation_ref,sha256(attempt).hexdigest(),sha256(public.canonical(command)).hexdigest(),
            capture,claim,replace(actual,pid=actual.pid+100),replace(actual,pid=actual.pid+200),
            owner.ExecutableIdentity('/usr/bin/docker',1,2,'d'*64),'e'*64,'f'*64)
        dispatched=owner.dispatch_value(capture_owner,selected,command,attempt,now)
        for path,raw in ((claim.directory/owner.CLAIM,owner.claim_wire(capture_owner)),(claim.directory/owner.DISPATCH,owner.dispatch_wire(dispatched))):
            path.touch(mode=0o600)
            path.write_bytes(raw)
        observed=daemon.ExecEvidence(sha256(attempt).hexdigest(),capture_owner.command_sha256,
            sha256(owner.dispatch_wire(dispatched)).hexdigest(),sha256(public.canonical(asdict(ident))).hexdigest(),
            dispatch.binding.provider_container,dispatch.binding.provider_image,'1'*64,
            (int(now.timestamp())+1)*1_000_000_000,(int(now.timestamp())+2)*1_000_000_000,(int(now.timestamp())+3)*1_000_000_000,0)
        scope=completion.CompletionObserver(capture_owner,ident,actual,pin.public_key().public_bytes_raw().hex(),'2'*64,receipt)
        seal=quorum.SealObservation(dispatch.binding,True,0,'',None)
        if fault=='wrong-seal':
            seal=replace(seal,progress=1,nonce='11111111-2222-4333-8444-555555555555')
        elif fault=='foreign-daemon':
            observed=replace(observed,daemon_sha256='3'*64)
        elif fault=='same-observer':
            scope=replace(scope,observer=capture_owner.owner)
        elif fault=='future-daemon':
            observed=replace(observed,stopped_ns=observed.stopped_ns+60_000_000_000)
        fail_after_write=[fault=='post-publication-drift']
        def read_seal():
            if fail_after_write[0] and (receipt.directory/completion.RECEIPT).exists():
                return replace(seal,progress=1,nonce='11111111-2222-4333-8444-555555555555')
            return seal
        kwargs=dict(clock=lambda:now+timedelta(seconds=4),qualify_observer=lambda:scope,qualify_owner=lambda:capture_owner,qualify_capture=lambda:capture,
            qualify_daemon=lambda:ident,qualify_attempt=lambda:attempt,qualify_dispatch=lambda:dispatch,
            read_public_digest=plan.__getitem__,read_daemon=lambda:observed,read_seal=read_seal)
        args=(state,selected,capture,captured,command,attempt,scope)
        if fault in {'none','tampered-receipt'}:
            result=completion.publish_completion(*args,sign=pin.sign,**kwargs)
            assert result.attempt_sha256==sha256(attempt).hexdigest() and result.observation==seal
            assert result.daemon_receipt_sha256==sha256((receipt.directory/completion.RECEIPT).read_bytes()).hexdigest()
            if fault=='tampered-receipt':
                (receipt.directory/completion.RECEIPT).write_bytes(b'foreign')
                with pytest.raises(ValueError):
                    completion.read_completion(*args,**kwargs)
            else:
                assert completion.read_completion(*args,**kwargs)==result
                with pytest.raises(ValueError):
                    completion.publish_completion(*args,sign=pin.sign,**kwargs)
        elif fault=='post-publication-drift':
            with pytest.raises(ValueError):
                completion.publish_completion(*args,sign=pin.sign,**kwargs)
            assert (receipt.directory/completion.REFUSED).is_file()
            assert not (receipt.directory/completion.COMMITTED).exists()
            fail_after_write[0]=False
            with pytest.raises(ValueError):
                completion.read_completion(*args,**kwargs)
        else:
            with pytest.raises(ValueError):
                completion.publish_completion(*args,sign=other.sign if fault=='wrong-signer' else pin.sign,**kwargs)
            assert not list(receipt.directory.iterdir())


def test_fixed_read_only_seal_status_refuses_foreign_command(tmp_path,monkeypatch,external_directory):
    import json
    from types import SimpleNamespace

    _,dispatch,_,target,_=context(tmp_path,monkeypatch,external_directory)
    now=datetime.now(UTC)
    selected=executor.InitAdmission(dispatch,target,'a'*64,now,now+timedelta(seconds=90))
    plan=dict(zip(executor.admission.RECIPIENT_PATHS,(*target.readiness.share_recipient_sha256,
        target.readiness.root_recipient_sha256),strict=True))
    command=executor.bound_init_plan(selected,read_public_digest=plan.__getitem__,qualify_dispatch=lambda:dispatch)
    ident=daemon.DaemonIdentity(1,2,0,3,'1.57','c'*64)
    docker=owner.ExecutableIdentity('/usr/bin/docker',1,2,'d'*64)
    monkeypatch.setattr(daemon,'observe_local_daemon',lambda _:ident)
    monkeypatch.setattr(daemon,'_get_exact',lambda *_:{'Id':dispatch.binding.provider_container,
        'Image':dispatch.binding.provider_image,'State':{'Running':True}})
    monkeypatch.setattr(owner,'open_pinned_docker',lambda _:os.open('/bin/true',os.O_RDONLY))
    calls=[]
    def run(args,**kwargs):
        assert args[:4]==['docker','exec',dispatch.binding.provider_container,'env']
        assert args[-3:]==['bao','status','-format=json']
        assert not any(arg.startswith('KAORI_NATIVE_INIT_OPERATION=') for arg in args)
        assert kwargs['env']['DOCKER_CONFIG']=='/dev/null'
        calls.append(1)
        return SimpleNamespace(stdout=json.dumps({'initialized':True,'sealed':True,'type':'shamir',
            't':3,'n':5,'progress':0,'nonce':'','storage_type':'postgresql','migration':False,'recovery_seal':False}).encode(),returncode=2)
    monkeypatch.setattr(completion.subprocess,'run',run)
    kwargs=dict(docker=docker,qualify_daemon=lambda:ident,qualify_dispatch=lambda:dispatch,read_public_digest=plan.__getitem__)
    with pytest.raises(ValueError):
        completion.read_seal_status(selected,command[:-1]+['foreign'],ident,**kwargs)
    assert not calls
    assert completion.read_seal_status(selected,command,ident,**kwargs)==quorum.SealObservation(dispatch.binding,True,0,'',None)
    assert calls==[1]
