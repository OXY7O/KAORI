"""One in-memory recipient sink, independent committed receipt, no live provider."""
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_external_decrypt as decrypt
from scripts.devcontainer import fresh_native_custody_public as public
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_native_unseal_quorum_5636 import context


def setup(tmp_path,monkeypatch,external_directory):
    from scripts.devcontainer import fresh_native_protected_sink as sink

    _,controller,_,_,state,_=context(tmp_path,monkeypatch,external_directory)
    home=tmp_path/'holder'
    claims=tmp_path/'holder-claims'
    for path in (home,claims):
        path.mkdir(mode=0o700)
    now=datetime.now(UTC)
    controller.clock=lambda:now
    scope=controller.scope
    req=decrypt.DecryptRequest(scope.binding.project,scope.binding.source,scope.readiness.session_nonce,2,scope.quorum,'d'*64,json.loads((state/'fresh-encrypted-custody.complete.json').read_bytes())['ciphertext_sha256'][1],
        'A'*40,'A'*40,'f'*64,home,custody.observe_directory(home),claims,custody.observe_directory(claims),now,now+timedelta(seconds=90))
    peer=sink.SinkPeer(req,controller.scope_sha256,'9'*64)
    result=decrypt.DecryptDelivery(req.challenge_sha256,req.sink_ref,req.slot)
    claim=public.canonical({'schema':'kaori.external_decrypt.claim.v1','project':req.project,'source':req.source,
        'session_nonce':req.session_nonce,'slot':req.slot,'quorum':req.quorum,'challenge_sha256':req.challenge_sha256,
        'ciphertext_sha256':req.ciphertext_sha256,'encryption_fingerprint':req.encryption_fingerprint,
        'primary_fingerprint':req.primary_fingerprint,'sink_ref':req.sink_ref,
        'issued_at':req.issued.isoformat(),'expires_at':req.expires.isoformat(),
        'key_identity':asdict(req.key_identity),'claim_identity':asdict(req.claim_identity),**public.FLAGS})
    pending=public.canonical({'schema':'kaori.external_decrypt.delivery_pending.v1',
        'claim_sha256':sha256(claim).hexdigest(),'delivery':asdict(result),**public.FLAGS})
    committed=public.canonical({'schema':'kaori.external_decrypt.delivered.v2','claim_sha256':sha256(claim).hexdigest(),
        'pending_sha256':sha256(pending).hexdigest(),'delivery':asdict(result),**public.FLAGS})
    commit=sink.DecryptCommit(claim,pending,committed)
    holder=[commit]
    incoming=sink.ProtectedUnsealSink(state,scope,clock=lambda:now,qualify_peer=lambda _:peer,
        qualify_commit=lambda _:holder[0])
    return sink,controller,req,peer,result,incoming,holder,state


def test_sink_stages_only_memory_and_waits_for_exact_committed_delivery(tmp_path,monkeypatch,external_directory):
    sink,controller,req,peer,result,incoming,_,state=setup(tmp_path,monkeypatch,external_directory)
    value=bytearray(b'test-only material')
    assert incoming.stage(peer,value)==result
    assert incoming.qualify_delivery(req)==result
    assert all(b'test-only material' not in x.read_bytes() for x in state.iterdir() if x.is_file())
    controller.qualify_share=incoming.current_admission
    assert incoming.consume(controller).progress==1
    assert (state/sink.verified_name(req.slot)).is_file()
    assert not (state/sink.PENDING).exists()
    with pytest.raises(ValueError):
        incoming.stage(peer,bytearray(b'dummy'))


def test_sink_refuses_provisional_only_and_latches_hold(tmp_path,monkeypatch,external_directory):
    sink,controller,req,peer,_,incoming,holder,state=setup(tmp_path,monkeypatch,external_directory)
    incoming.stage(peer,bytearray(b'dummy'))
    holder[0]=sink.DecryptCommit(holder[0].claim,holder[0].pending,b'')
    controller.qualify_share=incoming.current_admission
    with pytest.raises(ValueError):
        incoming.consume(controller)
    assert (state/sink.PENDING).is_file()
    assert not (state/sink.verified_name(req.slot)).exists()
    with pytest.raises(ValueError):
        incoming.stage(peer,bytearray(b'dummy'))


def test_three_independent_sink_commits_required_for_cluster(tmp_path,monkeypatch,external_directory):
    from dataclasses import replace

    sink,controller,req,peer,_,incoming,holder,state=setup(tmp_path,monkeypatch,external_directory)
    controller.qualify_share=incoming.current_admission
    digests=json.loads((state/'fresh-encrypted-custody.complete.json').read_bytes())['ciphertext_sha256']
    for slot in (2,4,5):
        value=replace(req,slot=slot,ciphertext_sha256=digests[slot-1],
            challenge_sha256=format(slot,'064x'),sink_ref=format(slot+100,'064x'))
        bound=replace(peer,request=value,peer_receipt_sha256=format(slot+200,'064x'))
        raw=json.loads(holder[0].claim)
        raw.update(slot=slot,ciphertext_sha256=value.ciphertext_sha256,challenge_sha256=value.challenge_sha256,sink_ref=value.sink_ref)
        claim=public.canonical(raw)
        expected=asdict(decrypt.DecryptDelivery(value.challenge_sha256,value.sink_ref,slot))
        pending=public.canonical({'schema':'kaori.external_decrypt.delivery_pending.v1','claim_sha256':sha256(claim).hexdigest(),
            'delivery':expected,**public.FLAGS})
        receipt=public.canonical({'schema':'kaori.external_decrypt.delivered.v2','claim_sha256':sha256(claim).hexdigest(),
            'pending_sha256':sha256(pending).hexdigest(),'delivery':expected,**public.FLAGS})
        holder[0]=sink.DecryptCommit(claim,pending,receipt)
        incoming.qualify_peer=lambda _,bound=bound:bound
        incoming.stage(bound,bytearray(b'dummy'))
        incoming.consume(controller)
    assert incoming.cluster(controller).cluster_id=='11111111-2222-4333-8444-555555555555'
    assert all((state/sink.verified_name(slot)).is_file() for slot in (2,4,5))


def test_sink_rejects_wrong_session_even_if_peer_callback_echoes_it(tmp_path,monkeypatch,external_directory):
    from dataclasses import replace

    sink,_,req,peer,_,incoming,_,state=setup(tmp_path,monkeypatch,external_directory)
    foreign=replace(peer,request=replace(req,session_nonce='0'*32))
    incoming.qualify_peer=lambda _:foreign
    with pytest.raises(ValueError):
        incoming.stage(foreign,bytearray(b'dummy'))
    assert not (state/sink.PENDING).exists()
