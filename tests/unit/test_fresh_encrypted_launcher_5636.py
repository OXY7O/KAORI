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


@pytest.mark.parametrize('fault',['none','foreign-handoff','missing-completion','changed-acceptance','missing-delivery'])
def test_selected_root_launcher_services_only_verified_post_unseal_prefix(tmp_path,monkeypatch,external_directory,fault):
    from dataclasses import asdict
    from threading import Event, Thread

    from scripts.devcontainer import fresh_credential_announcement as mailbox
    from scripts.devcontainer import fresh_credential_launcher as credentials
    from scripts.devcontainer import fresh_custodian_identity as identity
    from scripts.devcontainer import fresh_encrypted_quorum_launcher as launcher
    from scripts.devcontainer import fresh_encrypted_recipient as recipient
    from scripts.devcontainer import fresh_installer_native_input as native
    from tests.unit.test_fresh_native_root_sink_5636 import context

    root,protected,peer,scope,state=context(tmp_path,monkeypatch,external_directory)
    gate=protected.fixture_gate
    exchange=tmp_path/'exchange'
    exchange.mkdir(mode=0o700)
    sent=[]
    completed=[]
    ready=Event()
    proceed=Event()
    result=root.RootCompletion(scope.cluster_id,'7'*64,'8'*64,'9'*64,'a'*64,'b'*64,'c'*64)
    class Secure:
        def require_browser_trust(self,nonce):
            assert nonce==scope.unseal.readiness.session_nonce
        def abort(self):
            pass
    class UI:
        phase='preparing'
    ui,secure=UI(),Secure()
    digest=sha256(public.canonical(asdict(scope))).hexdigest()
    step=launcher.RecipientStep(6,digest,lambda *_:None,lambda *_:None)
    def perform(_,material):
        assert material==b'dummy-root'
        prefix=protected.prefix()
        mailbox.authorize_encrypted_prefix(exchange,prefix,qualify=protected.prefix)
        ready.set()
        assert proceed.wait(5)
        return result
    def native_job():
        try:
            completed.append(protected.consume(perform=perform,qualify_completion=lambda _:result))
        except ValueError:
            completed.append(None)
    thread=Thread(target=native_job,daemon=True)
    def handoff(*_args,**_kwargs):
        protected.stage(peer,bytearray(b'dummy-root'))
        thread.start()
        assert ready.wait(5)
        return recipient.RecipientHandoff('f'*64 if fault=='foreign-handoff' else peer.request.challenge_sha256,scope.root_ciphertext_sha256)
    monkeypatch.setattr(launcher,'serve_recipient_handoff',handoff)
    def sequence(*_args,**kwargs):
        prefix=kwargs['prefix']
        assert prefix==protected.prefix() and kwargs['qualify_prefix']()==prefix
        sent.append(prefix)
        if fault=='changed-acceptance':
            (state/root.ACCEPTED).write_bytes(b'foreign')
            # Restore only after verifying the selected orchestration refuses drift.
            with pytest.raises(ValueError):
                kwargs['live']()
            raise ValueError()
        end=len(native.STEPS) if fault=='missing-delivery' else len(native.STEPS)+1
        for index in range(6,end):
            _,kind,ordinal=native.STEPS[index-1]
            request=native.Request(prefix.project,prefix.source,prefix.session_nonce,format(index,'032x'),kind,ordinal,index)
            mailbox.announce(exchange,request,prefix=prefix,qualify_prefix=kwargs['qualify_prefix'])
            mailbox.mark_delivered(exchange,request,prefix=prefix,qualify_prefix=kwargs['qualify_prefix'])
    monkeypatch.setattr(credentials,'service_sequence',sequence)
    def wait_complete(_deadline):
        proceed.set()
        thread.join(5)
        return None if fault=='missing-completion' else result
    kwargs=dict(qualify_scope=lambda:scope,step=step,wait_prefix=lambda _deadline:protected.prefix(),
        qualify_prefix=protected.prefix,wait_complete=wait_complete,qualify_complete=lambda:result,
        observe_cluster=protected.observe_cluster,refresh_trust=lambda:None,live=lambda:None,deadline=1e20,
        custodian_gate=identity.CustodianGate(gate.roster),qualify=lambda *_:None,authenticate=lambda *_:None,wait_for=lambda _:None)
    try:
        if fault=='none':
            assert launcher.service_encrypted_root(ui,secure,gate,scope,None,exchange,**kwargs)==result
            assert len(sent)==1 and completed==[result]
        else:
            with pytest.raises(ValueError):
                launcher.service_encrypted_root(ui,secure,gate,scope,None,exchange,**kwargs)
            assert ui.phase=='failed'
            assert kwargs['custodian_gate']._failed
            assert (state/root.REFUSED).is_file()
    finally:
        proceed.set()
        if thread.ident is not None:
            thread.join(5)
            if fault in {'foreign-handoff','changed-acceptance','missing-delivery'}:
                assert completed==[None] and not (state/root.COMPLETE).exists()
                assert protected._failed and protected._material is None
