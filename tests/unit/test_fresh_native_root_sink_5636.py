"""Synthetic root authority after three original qualified shares."""
import json
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_external_decrypt as decrypt
from scripts.devcontainer import fresh_native_custody_public as public
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_native_protected_sink_5636 import setup


def external_commit(sink,req):
    result=asdict(decrypt.DecryptDelivery(req.challenge_sha256,req.sink_ref,req.slot))
    claim=public.canonical({'schema':'kaori.external_decrypt.claim.v1','project':req.project,'source':req.source,
        'session_nonce':req.session_nonce,'slot':req.slot,'quorum':req.quorum,'challenge_sha256':req.challenge_sha256,
        'ciphertext_sha256':req.ciphertext_sha256,'encryption_fingerprint':req.encryption_fingerprint,
        'primary_fingerprint':req.primary_fingerprint,'sink_ref':req.sink_ref,
        'issued_at':req.issued.isoformat(),'expires_at':req.expires.isoformat(),
        'key_identity':asdict(req.key_identity),'claim_identity':asdict(req.claim_identity),**public.FLAGS})
    pending=public.canonical({'schema':'kaori.external_decrypt.delivery_pending.v1',
        'claim_sha256':sha256(claim).hexdigest(),'delivery':result,**public.FLAGS})
    final=public.canonical({'schema':'kaori.external_decrypt.delivered.v2','claim_sha256':sha256(claim).hexdigest(),
        'pending_sha256':sha256(pending).hexdigest(),'delivery':result,**public.FLAGS})
    return sink.DecryptCommit(claim,pending,final)


def context(tmp_path,monkeypatch,external_directory):
    from scripts.devcontainer import fresh_native_provider_executor as executor
    from scripts.devcontainer import fresh_native_root_sink as root
    from scripts.devcontainer import fresh_native_unseal_quorum as quorum

    sink,controller,req,peer,_,incoming,holder,state=setup(tmp_path,monkeypatch,external_directory)
    controller.qualify_share=incoming.current_admission
    data=json.loads((state/'fresh-encrypted-custody.complete.json').read_bytes())
    digests=data['ciphertext_sha256']
    initial=controller._status
    for slot in req.quorum:
        value=replace(req,slot=slot,ciphertext_sha256=digests[slot-1],
            challenge_sha256=format(slot,'064x'),sink_ref=format(slot+100,'064x'))
        bound=replace(peer,request=value,peer_receipt_sha256=format(slot+200,'064x'))
        holder[0]=external_commit(sink,value)
        incoming.qualify_peer=lambda _,bound=bound:bound
        incoming.stage(bound,bytearray(b'dummy'))
        incoming.consume(controller)
    cluster=incoming.cluster(controller)
    init=public.canonical({'schema':'kaori.native_init_executor.complete.v1','attempt_sha256':'a'*64,
        'custody_complete_sha256':controller.scope.custody_complete_sha256,
        'native_completion':asdict(executor.NativeInitCompletion('a'*64,'b'*64,initial,'c'*64)),**public.FLAGS})
    path=state/executor.COMPLETE
    path.touch(mode=0o600)
    path.write_bytes(init)
    owner=identity.Principal('owner',0,'1'*64,'2'*64,'3'*64)
    root_fp=json.loads((state/'fresh-encrypted-custody.pending.json').read_bytes())['recipient_fingerprints'][5]
    scope=root.RootScope(controller.scope,cluster.cluster_id,sha256(init).hexdigest(),
        sha256((state/quorum.COMPLETE).read_bytes()).hexdigest(),
        tuple(sha256((state/sink.verified_name(slot)).read_bytes()).hexdigest() for slot in req.quorum),
        owner,root_fp,digests[5])
    now=datetime.now(UTC)
    root_req=replace(req,slot=6,ciphertext_sha256=digests[5],encryption_fingerprint=root_fp,
        primary_fingerprint=root_fp,challenge_sha256='4'*64,sink_ref='5'*64,issued=now,expires=now+timedelta(seconds=90))
    root_peer=root.RootPeer(root_req,sha256(public.canonical(asdict(scope))).hexdigest(),owner,'6'*64)
    commit=external_commit(sink,root_req)
    protected=root.ProtectedRootSink(state,scope,clock=lambda:now,qualify_scope=lambda:scope,
        qualify_owner=lambda _:root_peer,qualify_commit=lambda _:commit,observe_cluster=lambda:cluster)
    return root,protected,root_peer,scope,state


def test_root_handoff_keeps_token_only_in_memory_and_requires_retirement(tmp_path,monkeypatch,external_directory):
    root,protected,peer,scope,state=context(tmp_path,monkeypatch,external_directory)
    material=bytearray(b'fixture-only-root')
    assert protected.stage(peer,material)==decrypt.DecryptDelivery(peer.request.challenge_sha256,peer.request.sink_ref,6)
    assert protected.qualify_delivery(peer.request).slot==6
    seen=[]
    result=root.RootCompletion(scope.cluster_id,'7'*64,'8'*64,'9'*64,'a'*64,'b'*64,'c'*64)
    def perform(bound,token):
        assert bound==scope and token==material
        seen.append(token)
        return result
    assert protected.consume(perform=perform,qualify_completion=lambda _:result)==result
    assert len(seen)==1 and not any(seen[0])
    assert (state/root.COMPLETE).is_file()
    assert all(material not in item.read_bytes() for item in state.iterdir() if item.is_file())
    with pytest.raises(ValueError):
        protected.stage(peer,material)


@pytest.mark.parametrize('fault',['wrong-owner','wrong-session','missing-quorum','retirement-unconfirmed'])
def test_root_refuses_wrong_authority_or_unconfirmed_retirement(tmp_path,monkeypatch,external_directory,fault):
    root,protected,peer,scope,state=context(tmp_path,monkeypatch,external_directory)
    if fault=='wrong-owner':
        peer=replace(peer,owner=replace(peer.owner,role='custodian',slot=2))
        protected.qualify_owner=lambda _:peer
    elif fault=='wrong-session':
        peer=replace(peer,request=replace(peer.request,session_nonce='0'*32))
        protected.qualify_owner=lambda _:peer
    elif fault=='missing-quorum':
        (state/'fresh-native-unseal.complete.json').unlink()
    calls=[]
    if fault=='retirement-unconfirmed':
        protected.stage(peer,bytearray(b'dummy-root'))
        with pytest.raises(ValueError):
            protected.consume(perform=lambda *_:calls.append(1) or root.RootCompletion(scope.cluster_id,'7'*64,'8'*64,'9'*64,'a'*64,'b'*64,'c'*64),
                qualify_completion=lambda _:None)
        assert calls==[1] and (state/root.PENDING).exists()
    else:
        with pytest.raises(ValueError):
            protected.stage(peer,bytearray(b'dummy-root'))
        assert not (state/root.PENDING).exists()
    assert not (state/root.COMPLETE).exists()


def test_actual_root_transport_does_not_use_share_completion(tmp_path,monkeypatch,external_directory):
    from threading import Thread

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import fresh_native_protected_sink as shares
    from scripts.devcontainer import fresh_native_sink_transport as transport

    root,protected,peer,scope,_=context(tmp_path,monkeypatch,external_directory)
    req=peer.request
    native=Ed25519PrivateKey.generate()
    owner=Ed25519PrivateKey.generate()
    binding=transport.TransportBinding(peer.scope_sha256,peer.peer_receipt_sha256,req.session_nonce,6,
        req.challenge_sha256,req.ciphertext_sha256,req.sink_ref,'a'*32,native.public_key().public_bytes_raw().hex(),
        owner.public_key().public_bytes_raw().hex(),req.issued,req.expires,purpose='initial-root')
    source=transport.VerifiedCommitSource(binding,peer,clock=lambda:req.issued,qualify_binding=lambda:binding,
        qualify_commit=transport.read_external_commit)
    protected.qualify_commit=source.read
    commit=external_commit(shares,req)
    result=root.RootCompletion(scope.cluster_id,'7'*64,'8'*64,'9'*64,'a'*64,'b'*64,'c'*64)
    calls=[]
    def perform(bound,material):
        assert bound==scope and material==b'dummy-root-token'
        calls.append(1)
        return result
    directory=tmp_path/'root-ipc'
    directory.mkdir(mode=0o700)
    failures=[]
    with transport.SinkServer(directory,binding,peer,protected,transport.RootConsumer(perform,lambda _:result),source,
        clock=lambda:req.issued,qualify_binding=lambda:binding,qualify_transport_peer=lambda actual:actual,sign=native.sign) as server:
        def serve():
            try:
                server.serve()
            except ValueError as exc:
                failures.append(str(exc))
        thread=Thread(target=serve,daemon=True)
        thread.start()
        try:
            with transport.SinkClient(directory,binding,peer,clock=lambda:req.issued,qualify_binding=lambda:binding,
                    qualify_transport_peer=lambda actual:actual,sign=owner.sign) as client:
                assert client.deliver(req,bytearray(b'dummy-root-token')).slot==6
                assert client.qualify_delivery(req).slot==6
                name=f'fresh-decrypt-{req.session_nonce}-6.claim'
                for suffix,raw in (('',commit.claim),('.delivery-pending',commit.pending),('.delivered',commit.committed)):
                    path=req.claim_directory/(name+suffix)
                    path.touch(mode=0o600)
                    path.write_bytes(raw)
                assert client.commit_root(commit)==asdict(result)
        finally:
            thread.join(timeout=5)
        assert not thread.is_alive()
        assert not failures and calls==[1]
