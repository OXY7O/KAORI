"""Actual synthetic child pipe; no provider command or native authority."""
import os
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from scripts.devcontainer import fresh_native_capture_owner as owner_module
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_provider_executor as executor
from tests.unit.test_fresh_encrypted_custody_5636 import context
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_native_executor_5636 import init_output
from tests.unit.test_fresh_native_executor_5636 import quarantine_directory as quarantine_directory


@pytest.mark.parametrize('fault',['none','wrong-owner','wrong-command','expired','existing-claim','aliased-claim','docker-drift','dispatcher-drift','readback-expired','readback-dispatcher-drift'])
def test_fixed_capture_owner_requires_exact_scope(tmp_path,monkeypatch,external_directory,quarantine_directory,fault):
    custody,dispatch,state,target,values=context(tmp_path,monkeypatch,external_directory)
    now=datetime.now(UTC)
    selected=executor.InitAdmission(dispatch,target,'a'*64,now,now+timedelta(seconds=90))
    capture=executor.CaptureLease(replace(target,directory=quarantine_directory,
        directory_identity=custody.observe_directory(quarantine_directory)),selected.operation_ref,'b'*64)
    plan=dict(zip(executor.admission.RECIPIENT_PATHS,(*target.readiness.share_recipient_sha256,
        target.readiness.root_recipient_sha256),strict=True))
    command=executor.bound_init_plan(selected,read_public_digest=plan.__getitem__,
        qualify_dispatch=lambda:dispatch)
    attempt=executor.init_attempt(selected,command)
    for path,raw in ((state/executor.PENDING,attempt),(quarantine_directory/executor.CAPTURE_PENDING,executor._capture_marker(capture,attempt))):
        path.touch(mode=0o600)
        path.write_bytes(raw)
    real_popen=subprocess.Popen
    calls=[]
    def launch(args,**kwargs):
        assert args==command and kwargs['shell'] is False and kwargs['start_new_session'] is True
        assert kwargs['env']['DOCKER_HOST']=='unix:///var/run/docker.sock'
        assert kwargs['stdin']==subprocess.DEVNULL and kwargs['stderr']==subprocess.DEVNULL
        assert kwargs['env']['DOCKER_CONFIG']=='/dev/null'
        assert kwargs['executable']==f"/proc/self/fd/{kwargs['pass_fds'][0]}"
        calls.append(1)
        return real_popen([sys.executable,'-c','import sys;sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))',
            init_output(values).hex()],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
    monkeypatch.setattr(owner_module.subprocess,'Popen',launch)
    docker=owner_module.ExecutableIdentity('/usr/bin/docker',1,2,'c'*64)
    drift=[False]
    monkeypatch.setattr(owner_module,'observe_docker',lambda:replace(docker,inode=99) if fault=='docker-drift' and drift[0] else docker)
    monkeypatch.setattr(owner_module,'open_pinned_docker',lambda _:os.open('/bin/true',os.O_RDONLY))
    with TemporaryDirectory(prefix='kaori-capture-owner-claim-',dir='/dev/shm') as folder:
        claim=replace(target,directory=Path(folder),directory_identity=custody.observe_directory(Path(folder)))
        actual=owner_module.observe_process(os.getpid())
        dispatcher=owner_module.observe_process(os.getppid())
        owner=owner_module.CaptureOwner(selected.operation_ref,sha256(attempt).hexdigest(),sha256(public.canonical(command)).hexdigest(),
            capture,claim,actual,dispatcher,docker,'d'*64,'e'*64)
        if fault=='wrong-owner':
            owner=replace(owner,owner=dispatcher)
        elif fault=='wrong-command':
            owner=replace(owner,command_sha256='f'*64)
        elif fault=='aliased-claim':
            owner=replace(owner,claim=capture.target)
        elif fault=='existing-claim':
            path=claim.directory/owner_module.CLAIM
            path.touch(mode=0o600)
            path.write_bytes(owner_module.claim_wire(owner))
        final_read=[False]
        original_read=owner_module.read_owner_dispatch
        def late_read(*args):
            result=original_read(*args)
            final_read[0]=True
            return result
        monkeypatch.setattr(owner_module,'read_owner_dispatch',late_read)
        def clock():
            return selected.expires if fault=='expired' or (fault=='readback-expired' and final_read[0]) else now
        observe=owner_module.observe_process
        def observe_drift(pid):
            if ((fault=='dispatcher-drift' and drift[0]) or (fault=='readback-dispatcher-drift' and final_read[0])) and pid==dispatcher.pid:
                return replace(dispatcher,start_ticks=dispatcher.start_ticks+1)
            return observe(pid)
        monkeypatch.setattr(owner_module,'observe_process',observe_drift)
        def read_public_digest(path):
            if (claim.directory/owner_module.CLAIM).exists():
                drift[0]=True
            return plan[path]
        kwargs=dict(clock=clock,qualify_owner=lambda:owner,qualify_selected=lambda:selected,qualify_capture=lambda:capture,
            qualify_dispatch=lambda:dispatch,read_public_digest=read_public_digest)
        if fault=='none':
            from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
            # Original dispatcher owns the state flock; capture owner reads exact state without recursively taking it.
            with delivery._locked(state):
                result=owner_module.execute_capture_owner(state,selected,capture,attempt,owner,**kwargs)
            assert executor._read_capture(state,capture,attempt,result)==values and calls==[1]
            with pytest.raises(ValueError):
                owner_module.execute_capture_owner(state,selected,capture,attempt,owner,**kwargs)
            assert calls==[1]
        else:
            with pytest.raises(ValueError):
                owner_module.execute_capture_owner(state,selected,capture,attempt,owner,**kwargs)
            assert not calls and not (capture.target.directory/executor.CAPTURE_COMPLETE).exists()
