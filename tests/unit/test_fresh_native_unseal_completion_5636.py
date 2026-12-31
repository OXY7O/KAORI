"""Real signing, synthetic daemon/peer qualification, no native mutation."""
from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_daemon_observer as daemon
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_native_unseal_completion as completion
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_native_unseal_quorum_5636 import context


@pytest.fixture
def observer_directory():
    with TemporaryDirectory(prefix='kaori-unseal-observer-',dir='/dev/shm') as folder:
        yield Path(folder)


@pytest.mark.parametrize('fault',['none','wrong-pin','drift-after-write','wrong-progress','receipt-tamper','foreign-slot'])
def test_signed_unseal_completion_requires_current_exact_cohort(tmp_path,monkeypatch,external_directory,observer_directory,fault):
    _,ctrl,admit,_,state,_=context(tmp_path,monkeypatch,external_directory)
    offered=admit(2)
    before=ctrl._status
    after=quorum.SealObservation(ctrl.scope.binding,True,1,'22222222-3333-4444-8555-666666666666',None)
    attempt=executor.unseal_attempt(ctrl.scope,offered,before)
    pending=state/quorum.PENDING
    pending.touch(mode=0o600)
    pending.write_bytes(attempt)
    marker=state/'fresh-native-unseal-command-2.dispatch'
    marker.touch(mode=0o600)
    marker.write_bytes(executor.unseal_dispatch_wire(ctrl.scope,offered,before,offered.issued))
    target=ctrl.fixture_gate.target
    folder=observer_directory
    receipt=replace(target,directory=folder,directory_identity=completion.custody.observe_directory(folder))
    dispatcher=owner.ProcessIdentity(101,1,1000,1,2,3)
    observer=owner.ProcessIdentity(102,2,1000,1,2,3)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw().hex()
    identity=daemon.DaemonIdentity(1,2,0,3,'1.57','b'*64)
    selected=completion.UnsealObserver(ctrl.scope,4 if fault=='foreign-slot' else 2,dispatcher,observer,
        owner.ExecutableIdentity('/usr/bin/docker',1,2,'c'*64),identity,pin,'d'*64,target,receipt)
    digest=sha256(attempt).hexdigest()
    result=daemon.ExecEvidence(digest,sha256(public.canonical(executor.bound_unseal_plan(ctrl.scope,digest))).hexdigest(),
        sha256(marker.read_bytes()).hexdigest(),sha256(public.canonical(asdict(identity))).hexdigest(),ctrl.scope.binding.provider_container,ctrl.scope.binding.provider_image,
        '1'*64,1,2,3,0)
    end=offered.issued+timedelta(seconds=1)
    monkeypatch.setattr(owner,'observe_process',lambda pid:dispatcher if pid==dispatcher.pid else observer)
    monkeypatch.setattr(daemon,'readback_unseal',lambda *_args,**_kw:result)
    monkeypatch.setattr(completion,'read_seal',lambda *_args,**_kw:replace(after,progress=2) if fault=='wrong-progress' else after)
    def qualified():
        if fault=='drift-after-write' and (folder/completion.RECEIPT).exists():
            return replace(selected,enrollment_sha256='e'*64)
        return selected
    args=dict(clock=lambda:end,qualify_observer=qualified,qualify_scope=lambda:ctrl.scope,qualify_share=admit,qualify_daemon=lambda:identity)
    sign=Ed25519PrivateKey.generate().sign if fault=='wrong-pin' else key.sign
    if fault in ('wrong-pin','drift-after-write','wrong-progress','foreign-slot'):
        with pytest.raises(ValueError):
            completion.publish(state,selected,offered,before,end,sign=sign,**args)
        assert not (folder/completion.COMMITTED).exists()
        return
    receipt_hash=completion.publish(state,selected,offered,before,end,sign=sign,**args)
    if fault=='receipt-tamper':
        (folder/completion.RECEIPT).write_bytes(b'foreign')
        with pytest.raises(ValueError):
            completion.read_completion(state,selected,offered,before,end,**args)
    else:
        observed=completion.read_completion(state,selected,offered,before,end,**args)
        assert observed==executor.NativeUnsealCompletion(digest,after,receipt_hash)
        with pytest.raises(ValueError):
            completion.publish(state,selected,offered,before,end,sign=sign,**args)
