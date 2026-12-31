"""Exact daemon event/inspect evidence, provider mutation never invoked."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_daemon_observer as observer
from scripts.devcontainer import fresh_native_provider_executor as executor
from tests.unit.test_fresh_encrypted_custody_5636 import context
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory


@pytest.mark.parametrize('fault',['none','missing-die','duplicate','wrong-container','wrong-image','running',
    'nonzero','wrong-args','late-start','wrong-exec','wrong-die','before-owner-dispatch','wrong-operation','mixed-pre-dispatch'])
def test_daemon_exec_requires_exact_cohort_and_stopped_identity(tmp_path,monkeypatch,external_directory,fault):
    _,dispatch,_,target,_=context(tmp_path,monkeypatch,external_directory)
    issued=datetime.now(UTC).replace(microsecond=0)
    selected=executor.InitAdmission(dispatch,target,'a'*64,issued,issued+timedelta(seconds=90))
    end=issued+timedelta(seconds=120)
    daemon=observer.DaemonIdentity(1,2,0,3,'1.57','b'*64)
    pin=dict(zip(executor.admission.RECIPIENT_PATHS,(*target.readiness.share_recipient_sha256,
        target.readiness.root_recipient_sha256),strict=True))
    command=executor.bound_init_plan(selected,read_public_digest=pin.__getitem__,
        qualify_dispatch=lambda:dispatch)
    attempt=executor.init_attempt(selected,command)
    container=dispatch.binding.provider_container
    identifier='1'*64
    text=' '.join(command[3:])
    def event(action,offset,exec_id=identifier,exitcode=None):
        attrs={'execID':exec_id}
        if exitcode is not None:
            attrs['exitCode']=exitcode
        return {'Type':'container','Action':action,'Actor':{'ID':container,'Attributes':attrs},
            'timeNano':(int(issued.timestamp())+offset)*1_000_000_000}
    rows=[event('exec_create: '+text,1),event('exec_start: '+text,2),event('exec_die',3,exitcode='0')]
    result={'ID':identifier,'ContainerID':container,'Running':False,'ExitCode':0,'OpenStdin':False,'OpenStdout':True,
        'ProcessConfig':{'entrypoint':command[3],'arguments':command[4:],'tty':False}}
    provider={'Id':container,'Image':dispatch.binding.provider_image,'State':{'Running':True}}
    if fault=='missing-die':
        rows.pop()
    elif fault=='duplicate':
        rows.append(event('exec_create: '+text,4,exec_id='2'*64))
    elif fault=='wrong-container':
        rows[0]['Actor']['ID']='3'*64
    elif fault=='wrong-image':
        provider['Image']='sha256:'+'9'*64
    elif fault=='running':
        result['Running']=True
    elif fault=='nonzero':
        result['ExitCode']=1
    elif fault=='wrong-args':
        result['ProcessConfig']['arguments']=['foreign']
    elif fault=='late-start':
        rows[1]['timeNano']=(int(issued.timestamp())+91)*1_000_000_000
        rows[2]['timeNano']=(int(issued.timestamp())+92)*1_000_000_000
    elif fault=='wrong-exec':
        result['ID']='4'*64
    elif fault=='wrong-die':
        rows[2]['Actor']['Attributes']['execID']='5'*64
    def inspect_exec(value):
        assert value==identifier
        return result
    def inspect_provider(value):
        assert value==container
        return provider
    bound=owner.OwnerDispatch('c'*64,sha256(attempt).hexdigest(),sha256(public.canonical(command)).hexdigest(),
        executor.operation_marker(selected),issued+timedelta(milliseconds=500))
    if fault=='before-owner-dispatch':
        bound=replace(bound,dispatched_at=issued+timedelta(seconds=3))
    elif fault=='wrong-operation':
        bound=replace(bound,operation_marker='d'*64)
    elif fault=='mixed-pre-dispatch':
        rows.insert(0,event('exec_create: '+text,0,exec_id='8'*64))
    kwargs=dict(owner_dispatch=bound,read_exec=inspect_exec,read_provider=inspect_provider)
    if fault=='none':
        evidence=observer.correlate_exec(selected,command,attempt,daemon,end,tuple(rows),**kwargs)
        assert evidence.exec_id==identifier and evidence.returncode==0
    else:
        with pytest.raises(ValueError):
            observer.correlate_exec(selected,command,attempt,daemon,end,tuple(rows),**kwargs)


def test_daemon_event_query_refuses_ambient_scope():
    now=datetime.now(UTC)
    with pytest.raises(ValueError):
        observer.event_endpoint('foreign',now,now)
    with pytest.raises(ValueError):
        observer.event_endpoint('a'*64,now,now+timedelta(seconds=181))


@pytest.mark.parametrize('fault',['none','wrong-stdin','missing-die','foreign-image','pre-dispatch','late-end','other-slot','wrong-command','duplicate'])
def test_unseal_exact_slot_stopped_daemon_evidence(tmp_path,monkeypatch,external_directory,fault):
    from tests.unit.test_fresh_native_unseal_quorum_5636 import context as unseal_context

    _,ctrl,admit,_,_,_=unseal_context(tmp_path,monkeypatch,external_directory)
    offer=admit(2)
    before=ctrl._status
    digest=sha256(executor.unseal_attempt(ctrl.scope,offer,before)).hexdigest()
    command=executor.bound_unseal_plan(ctrl.scope,digest)
    stamp=offer.issued+timedelta(seconds=1)
    end=offer.issued+timedelta(seconds=4)
    dispatch=executor.unseal_dispatch_wire(ctrl.scope,offer,before,stamp),stamp
    daemon=observer.DaemonIdentity(1,2,0,3,'1.57','b'*64)
    container=ctrl.scope.binding.provider_container
    identifier='1'*64
    text=' '.join(command[4:])
    def event(action,offset,exec_id=identifier,exitcode=None):
        attrs={'execID':exec_id}
        if exitcode is not None:
            attrs['exitCode']=exitcode
        return {'Type':'container','Action':action,'Actor':{'ID':container,'Attributes':attrs},
            'timeNano':int((offer.issued+timedelta(seconds=offset)).timestamp()*1e9)}
    rows=[event('exec_create: '+text,2),event('exec_start: '+text,2),event('exec_die',3,exitcode='0')]
    inspected={'ID':identifier,'ContainerID':container,'Running':False,'ExitCode':0,'OpenStdin':True,'OpenStdout':True,
        'ProcessConfig':{'entrypoint':command[4],'arguments':command[5:],'tty':False}}
    provider={'Id':container,'Image':ctrl.scope.binding.provider_image,'State':{'Running':True}}
    if fault=='wrong-stdin':
        inspected['OpenStdin']=False
    elif fault=='missing-die':
        rows.pop()
    elif fault=='foreign-image':
        provider['Image']='sha256:'+'9'*64
    elif fault=='pre-dispatch':
        rows.insert(0,event('exec_create: '+text,0,exec_id='2'*64))
    elif fault=='late-end':
        end=offer.expires
    elif fault=='other-slot':
        offer=admit(4)
    elif fault=='wrong-command':
        inspected['ProcessConfig']['arguments']=['foreign']
    elif fault=='duplicate':
        rows.append(event('exec_create: '+text,3,exec_id='2'*64))
    kwargs=dict(dispatch=dispatch,read_exec=lambda _:inspected,read_provider=lambda _:provider)
    if fault=='none':
        result=observer.correlate_unseal(ctrl.scope,offer,before,daemon,end,tuple(rows),**kwargs)
        assert result.exec_id==identifier and result.attempt_sha256==digest and result.returncode==0
    else:
        with pytest.raises(ValueError):
            observer.correlate_unseal(ctrl.scope,offer,before,daemon,end,tuple(rows),**kwargs)
