"""Selected three custodian AF_UNIX transport; synthetic provider result only."""
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from threading import Thread

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_external_decrypt as decrypt
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_protected_sink as sink
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_native_sink_transport as transport
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from scripts.devcontainer import fresh_native_unseal_session as session
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_encrypted_recipient_5636 import setup


@pytest.mark.parametrize('fault',['none','foreign-client','wrong-slot'])
def test_selected_three_custodians_share_one_quorum_and_sink(tmp_path,monkeypatch,external_directory,fault):
    _,gate,keys,encrypted,state,target,clock=setup(tmp_path,monkeypatch,external_directory)
    clock[0]=gate.roster.issued+timedelta(seconds=1)
    scope=quorum.UnsealScope(gate.dispatch.binding,gate.saved.dispatch_sha256,
        sha256((state/custody.COMPLETE).read_bytes()).hexdigest(),gate.roster.fingerprint,gate.roster.quorum,target.readiness)
    observed=[quorum.SealObservation(scope.binding,True,0,'',None)]
    calls=[]
    class SyntheticNativeCommand:
        def __init__(self,*_args,**_kwargs):
            pass
        def __call__(self,slot,material):
            assert material==b'78'*33
            calls.append(slot)
            i=len(calls)
            observed[0]=quorum.SealObservation(scope.binding,i<3,i if i<3 else 0,
                '22222222-3333-4444-8555-666666666666' if i<3 else '',
                None if i<3 else '11111111-2222-4333-8444-555555555555')
            return observed[0]
    monkeypatch.setattr(executor,'NativeUnsealCommand',SyntheticNativeCommand)
    monkeypatch.setattr(decrypt,'_decrypt',lambda *_:bytearray(b'78'*33))
    active={}
    selected=session.SelectedUnsealSession(state,scope,clock=lambda:clock[0],qualify_scope=lambda:scope,
        qualify_roster=lambda:gate.roster,qualify_recipient=gate.qualify_enrollment,qualify_peer=active.__getitem__,
        qualify_init=lambda:None,observe=lambda:observed[0],qualify_stopped=lambda _:None,
        qualify_docker=lambda:None,qualify_daemon=lambda:None)
    native=Ed25519PrivateKey.generate()
    for index,slot in enumerate(scope.quorum):
        home=tmp_path/f'key-{slot}'
        claim=tmp_path/f'claim-{slot}'
        folder=external_directory/f'sock-{slot}'
        for path in (home,claim,folder):
            path.mkdir(mode=0o700)
        req=decrypt.DecryptRequest(scope.binding.project,scope.binding.source,scope.readiness.session_nonce,
            slot,scope.quorum,format(slot,'064x'),gate.saved.ciphertext_sha256[slot-1],
            target.recipient_fingerprints[slot-1],target.recipient_fingerprints[slot-1],format(slot+100,'064x'),
            home,custody.observe_directory(home),claim,custody.observe_directory(claim),clock[0],clock[0]+timedelta(seconds=90))
        peer=sink.SinkPeer(req,sha256(public.canonical(quorum.asdict(scope))).hexdigest(),format(slot+200,'064x'))
        active.clear()
        active[req]=peer
        signer=keys[slot+1]
        binding=transport.TransportBinding(peer.scope_sha256,peer.peer_receipt_sha256,req.session_nonce,slot,
            req.challenge_sha256,req.ciphertext_sha256,req.sink_ref,format(slot,'032x'),
            native.public_key().public_bytes_raw().hex(),signer.public_key().public_bytes_raw().hex(),req.issued,req.expires)
        if fault=='foreign-client':
            binding=replace(binding,client_pin=keys[0].public_key().public_bytes_raw().hex())
        elif fault=='wrong-slot':
            peer=replace(peer,request=replace(req,slot=4))
        kwargs=dict(qualify_binding=lambda:binding,qualify_transport_peer=lambda value:value,sign=native.sign)
        if fault!='none':
            with pytest.raises(ValueError):
                with selected.open_slot(folder,binding,peer,**kwargs):
                    pytest.fail('foreign slot or signer must not start')
            assert not calls
            return
        failures=[]
        with selected.open_slot(folder,binding,peer,**kwargs) as server:
            def serve():
                try:
                    server.serve()
                except Exception as exc:
                    failures.append(type(exc).__name__)
            worker=Thread(target=serve,daemon=True)
            worker.start()
            try:
                with transport.SinkClient(folder,binding,peer,clock=lambda:clock[0],qualify_binding=lambda:binding,
                        qualify_transport_peer=lambda value:value,sign=signer.sign) as client:
                    decrypt.decrypt_to_sink(req,encrypted[slot-1],clock=lambda:clock[0],qualify=lambda:req,
                        deliver=client.deliver,qualify_delivery=client.qualify_delivery)
                    result=client.commit(transport.read_external_commit(req))
                    assert result['sealed'] is (index<2)
            finally:
                worker.join(5)
            assert not worker.is_alive() and not failures
        assert len(selected._completed)==index+1
    assert calls==[2,4,5]
    assert selected.cluster().cluster_id=='11111111-2222-4333-8444-555555555555'
