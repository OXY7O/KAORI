"""Selected encrypted launcher: three distinct steps, not ciphertext-only success."""
from dataclasses import replace
from hashlib import sha256

import pytest

from scripts.devcontainer import fresh_native_custody_public as public
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_encrypted_recipient_5636 import setup as recipient_setup


@pytest.mark.parametrize('fault',['none','missing','wrong-custody','prior-drift'])
def test_launcher_waits_for_native_commits(tmp_path,monkeypatch,external_directory,fault):
    from scripts.devcontainer import fresh_encrypted_quorum_launcher as launcher
    from scripts.devcontainer import fresh_encrypted_recipient as recipient
    from scripts.devcontainer import fresh_native_unseal_quorum as quorum
    from scripts.devcontainer.fresh_installer_consumer import ClusterObservation

    _,gate,_,_,_,_,_=recipient_setup(tmp_path,monkeypatch,external_directory)
    scope=quorum.UnsealScope(gate.dispatch.binding,gate.saved.dispatch_sha256,
        sha256((gate.state/'fresh-encrypted-custody.complete.json').read_bytes()).hexdigest(),
        gate.roster.fingerprint,gate.roster.quorum,gate.target.readiness)
    if fault=='wrong-custody':
        scope=replace(scope,custody_complete_sha256='f'*64)
    digest=sha256(public.canonical(quorum.asdict(scope))).hexdigest()
    calls=[]
    class Secure:
        def require_browser_trust(self,nonce):
            assert nonce==scope.readiness.session_nonce
        def abort(self):
            self.aborted=True
    class Public:
        phase='preparing'
    secure=Secure()
    ui=Public()
    def step(slot):
        return launcher.RecipientStep(slot,digest,lambda *_:None,lambda *_:None)
    def handoff(_public,_secure,_gate,value,**_):
        calls.append(value.slot)
        return recipient.RecipientHandoff(format(value.slot,'064x'),gate.saved.ciphertext_sha256[value.slot-1])
    monkeypatch.setattr(launcher,'serve_recipient_handoff',handoff)
    reads=[]
    def complete(slot,value):
        if fault=='missing':
            return None
        index=scope.quorum.index(slot)
        observation=quorum.SealObservation(scope.binding,index<2,index+1 if index<2 else 0,
            '11111111-2222-4333-8444-555555555555' if index<2 else '',
            None if index<2 else '22222222-3333-4444-8555-666666666666')
        return launcher.SlotCompletion(digest,slot,value,format(slot+20,'064x'),format(slot+30,'064x'),observation)
    def qualify_native(slot,value):
        reads.append(slot)
        if fault=='prior-drift' and slot==2 and reads.count(2)>=2:
            return None
        return complete(slot,value)
    cluster=ClusterObservation(scope.binding,'22222222-3333-4444-8555-666666666666',True,False)
    kwargs=dict(qualify_scope=lambda:scope,step_for=step,wait_native=lambda slot,value,deadline:complete(slot,value),
        qualify_native=qualify_native,observe_cluster=lambda:cluster,refresh_trust=lambda:None,live=lambda:None,deadline=1e20)
    if fault!='none':
        with pytest.raises(ValueError):
            launcher.service_encrypted_quorum(ui,secure,gate,scope,**kwargs)
        assert ui.phase=='failed' and calls==([] if fault=='wrong-custody' else [2])
    else:
        assert launcher.service_encrypted_quorum(ui,secure,gate,scope,**kwargs)==cluster
        assert calls==[2,4,5]
