"""Native init dispatch is one-way and requires independently encrypted custody."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_preinit_decision as preinit


def fixture(tmp_path,monkeypatch):
    from scripts.devcontainer import fresh_native_bootstrap_admission as admission

    binding=preinit.PreInitBinding('kaori-dev-fresh-vscode-'+'a'*16,'a'*64,'b'*40,
        'c'*64,'sha256:'+'d'*64,'e'*64,'sha256:'+'f'*64,'1'*64,'sha256:'+'2'*64,'3'*64)
    now=datetime.now(UTC)
    args=dict(binding=binding,session_nonce='4'*32,request_nonce='5'*32)
    request=preinit.read_request(preinit.request_wire(issued=now,**args),now=now,**args)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw()
    payload=preinit.approval_payload(request,now)
    wire=public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
    folder=tmp_path/'exchange'
    state=tmp_path/binding.project
    for path in (folder,state):
        path.mkdir(mode=0o700)
    monkeypatch.setattr(admission,'PARENT',tmp_path)
    preinit.issue_request(folder,request,clock=lambda:now,qualify=lambda:binding)
    preinit.publish_approval(folder,request,pin,wire,clock=lambda:now,qualify=lambda:binding)
    preinit.consume_approval(folder,state,request,pin,clock=lambda:now,qualify=lambda:binding,
                             qualify_consumed=lambda _:binding)
    ready=admission.EscrowReadiness(binding,request.session_nonce,'6'*64,'7'*64,
        tuple(format(i+100,'064x') for i in range(5)),format(105,'064x'))
    return admission,binding,now,request,pin,folder,state,ready


def test_dispatch_requires_exact_external_encrypted_readiness_and_one_use(tmp_path,monkeypatch):
    admission,binding,now,request,pin,folder,state,ready=fixture(tmp_path,monkeypatch)
    kwargs=dict(clock=lambda:now,qualify_consumed=lambda _:binding,qualify_dispatched=lambda *_:binding,
                qualify_escrow=lambda:ready)
    changed=replace(ready,root_recipient_sha256=ready.share_recipient_sha256[0])
    with pytest.raises(ValueError):
        admission.claim_dispatch(folder,state,request,pin,changed,**kwargs)
    assert not (state/admission.DISPATCH).exists()
    receipt=admission.claim_dispatch(folder,state,request,pin,ready,**kwargs)
    assert (state/admission.DISPATCH).is_file() and receipt.binding==binding
    with pytest.raises(ValueError):
        admission.claim_dispatch(folder,state,request,pin,ready,**kwargs)


def test_dispatch_refuses_stale_and_foreign_target(tmp_path,monkeypatch):
    admission,binding,now,request,pin,folder,state,ready=fixture(tmp_path,monkeypatch)
    other=tmp_path/'other'/binding.project
    other.mkdir(mode=0o700,parents=True)
    kwargs=dict(clock=lambda:now,qualify_consumed=lambda _:binding,qualify_dispatched=lambda *_:binding,
                qualify_escrow=lambda:ready)
    with pytest.raises(ValueError):
        admission.claim_dispatch(folder,other,request,pin,ready,**kwargs)
    observed=[now]
    def slow():
        observed[0]=now+timedelta(minutes=5)
        return ready
    with pytest.raises(ValueError):
        admission.claim_dispatch(folder,state,request,pin,ready,**(kwargs|{'clock':lambda:observed[0],'qualify_escrow':slow}))
    assert not (state/admission.DISPATCH).exists()


def test_cluster_observation_requires_real_unsealed_native_status():
    from scripts.devcontainer import fresh_native_bootstrap_admission as admission

    binding=preinit.PreInitBinding('kaori-dev-fresh-vscode-'+'a'*16,'a'*64,'b'*40,
        'c'*64,'sha256:'+'d'*64,'e'*64,'sha256:'+'f'*64,'1'*64,'sha256:'+'2'*64,'3'*64)
    cluster='12345678-1234-4234-8234-123456789abc'
    status={'initialized':True,'sealed':False,'storage_type':'postgresql','cluster_id':cluster}
    assert admission.unsealed_observation(binding,status,0).cluster_id==cluster
    for bad in (status|{'sealed':True},status|{'initialized':False},status|{'cluster_id':''},
                status|{'storage_type':'file'}):
        with pytest.raises(ValueError):
            admission.unsealed_observation(binding,bad,0)


def test_encrypted_init_plan_only_uses_exact_independent_public_recipients(tmp_path,monkeypatch):
    admission,binding,now,request,pin,folder,state,ready=fixture(tmp_path,monkeypatch)
    receipt=admission.claim_dispatch(folder,state,request,pin,ready,clock=lambda:now,qualify_consumed=lambda _:binding,
        qualify_dispatched=lambda *_:binding,qualify_escrow=lambda:ready)
    observed=dict(zip(admission.RECIPIENT_PATHS,(*ready.share_recipient_sha256,ready.root_recipient_sha256),strict=True))
    args=admission.encrypted_init_plan(receipt,ready,read_public_digest=observed.__getitem__,qualify_dispatch=lambda:receipt)
    assert args[:3]==['docker','exec',binding.provider_container]
    assert args[-3:]==['-format=json','-pgp-keys='+','.join(admission.RECIPIENT_PATHS[:5]),
                      '-root-token-pgp-key='+admission.RECIPIENT_PATHS[5]]
    assert '-key-shares=5' in args and '-key-threshold=3' in args
    assert not any('keybase:' in x for x in args)
    assert all(args[args.index(name)-1]=='-u' for name in ('BAO_CLIENT_CERT','BAO_CLIENT_KEY','VAULT_CLIENT_CERT','VAULT_CLIENT_KEY'))
    observed[admission.RECIPIENT_PATHS[0]]='f'*64
    with pytest.raises(ValueError):
        admission.encrypted_init_plan(receipt,ready,read_public_digest=observed.__getitem__,qualify_dispatch=lambda:receipt)
