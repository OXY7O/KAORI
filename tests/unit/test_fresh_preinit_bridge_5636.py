"""Synthetic host/native pre-init exchange: no provider mutation."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_preinit_decision as decision


def binding_fixture():
    return decision.PreInitBinding(
        'kaori-dev-fresh-vscode-'+'a'*16,'a'*64,'b'*40,'c'*64,'sha256:'+'d'*64,
        'e'*64,'sha256:'+'f'*64,'1'*64,'sha256:'+'2'*64,'3'*64)


def test_native_wait_and_host_response_bind_one_exact_request(tmp_path):
    from scripts.devcontainer import fresh_preinit_bridge as bridge

    binding=binding_fixture()
    now=datetime.now(UTC)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw()
    folder=tmp_path/'exchange'
    state=tmp_path/'state'
    custody=tmp_path/'custody'
    for path in (folder,state,custody):
        path.mkdir(mode=0o700)
    notified=Event()
    completed=Event()
    events=[]
    def wait(_):
        notified.set()
        assert completed.wait(4)
    def observed():
        return binding
    def observed_consumed(receipt):
        assert (state/decision.CLAIM).read_bytes()==receipt
        events.append('consumed')
        return binding
    def sign(payload):
        events.append('sign')
        return public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
    with ThreadPoolExecutor(max_workers=1) as pool:
        result=pool.submit(bridge.wait_native_exchange,folder,state,binding,'4'*32,pin,
                           clock=lambda:now,qualify=observed,qualify_consumed=observed_consumed,pause=wait)
        try:
            assert notified.wait(3)
            request=bridge.read_host_request(folder,identity=binding.identity,source=binding.source,
                 operator_image=binding.operator_image,session_nonce='4'*32,now=now)
            assert bridge.respond_host(folder,claim_dir=custody,request=request,pin=pin,clock=lambda:now,
                qualify=observed,inspect=lambda r:r.fingerprint,
                approve=lambda r:(events.append('click') or r.fingerprint),sign=sign)==request.fingerprint
        finally:
            completed.set()
        assert result.result(timeout=5)==request.fingerprint
    assert events==['click','sign','consumed']
    assert decision.refuse(folder) is False
    with pytest.raises(ValueError):
        bridge.wait_native_exchange(folder,state,binding,'4'*32,pin,clock=lambda:now,
                                    qualify=observed,qualify_consumed=observed_consumed,pause=wait)


def test_host_reader_refuses_different_session_identity_or_image(tmp_path):
    from scripts.devcontainer import fresh_preinit_bridge as bridge

    binding=binding_fixture()
    now=datetime.now(UTC)
    raw=decision.request_wire(binding,'4'*32,'5'*32,now)
    request=decision.read_request(raw,binding=binding,session_nonce='4'*32,request_nonce='5'*32,now=now)
    folder=tmp_path/'exchange'
    folder.mkdir(mode=0o700)
    decision.issue_request(folder,request,clock=lambda:now,qualify=lambda:binding)
    args=dict(identity=binding.identity,source=binding.source,operator_image=binding.operator_image,session_nonce='4'*32,now=now)
    assert bridge.read_host_request(folder,**args)==request
    for changed in ({'identity':'6'*64},{'source':'6'*40},{'operator_image':'sha256:'+'6'*64},{'session_nonce':'6'*32}):
        with pytest.raises(ValueError):
            bridge.read_host_request(folder,**(args|changed))


def test_host_preinit_inspector_requires_exact_operator_mounts_and_native_request(tmp_path):
    import json
    from dataclasses import asdict
    from subprocess import CompletedProcess

    from scripts.devcontainer import fresh_native_custody_host_exchange as host

    binding=binding_fixture()
    now=datetime.now(UTC)
    nonce='4'*32
    args=dict(binding=binding,session_nonce=nonce,request_nonce='5'*32)
    value=decision.read_request(decision.request_wire(issued=now,**args),now=now,**args)
    owner=tmp_path/('kaori-fresh-owner-'+nonce)
    stages=tmp_path/('kaori-fresh-lifecycle-'+nonce)
    owner.mkdir(mode=0o700)
    stages.mkdir(mode=0o700)
    session=host.Session(binding.identity,binding.source,nonce,owner,tmp_path/'private',bytes(32),b'public',stages)
    mounts=[
        {'Destination':'/workspace/kaori','Source':'/fixture/source','Type':'bind','RW':True},
        {'Destination':'/run/kaori/fresh-owner-exchange','Source':str(owner),'Type':'bind','RW':True},
        {'Destination':'/run/kaori/fresh-lifecycle-exchange','Source':str(stages),'Type':'bind','RW':True},
        {'Destination':'/run/kaori/fresh-installer-owner.pub','Name':binding.project+'-issuer-authority','Type':'volume','RW':False},
        {'Destination':'/home/vscode/.kaori-dev/fresh','Name':'kaori-dev-native-portable-state-v1','Type':'volume','RW':True},
    ]
    commands=[]
    expected=('/fixture/source',str(owner),str(stages))
    def docker(context,args,**_):
        commands.append(args)
        if args[0]=='inspect':
            raw='|'.join((binding.operator_container,binding.operator_image,'true',json.dumps(mounts))).encode()
        else:
            assert args[0]=='exec' and binding.operator_container in args
            assert '--privileged' not in args and args[-1]==binding.project
            assert 'setpriv --reuid=1000 --regid=1000' in args[args.index('-ec')+1]
            result={'binding':asdict(binding),'session_nonce':nonce}
            if args[-2]=='inspect-request':
                result['request_sha256']=value.fingerprint
            else:
                assert args[-2]=='inspect-binding'
            raw=public.canonical(result)
        return CompletedProcess(args,0,stdout=raw,stderr=b'')
    assert host._inspect_preinit_live(docker,'fixture',session,value,binding.operator_image,[],expected,request=True)==value.fingerprint
    assert host._inspect_preinit_live(docker,'fixture',session,value,binding.operator_image,[],expected,request=False)==binding
    mounts[2]['Source']='/foreign/stages'
    before=len(commands)
    with pytest.raises(ValueError):
        host._inspect_preinit_live(docker,'fixture',session,value,binding.operator_image,[],expected,request=True)
    assert len(commands)==before+1


def test_cancelled_preinit_bridge_refuses_native_consumption_without_signing(tmp_path):
    from scripts.devcontainer import fresh_preinit_bridge as bridge

    binding=binding_fixture()
    now=datetime.now(UTC)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw()
    folder=tmp_path/'exchange'
    state=tmp_path/'state'
    custody=tmp_path/'custody'
    for path in (folder,state,custody):
        path.mkdir(mode=0o700)
    notified=Event()
    cancelled=Event()
    def wait(_):
        notified.set()
        assert cancelled.wait(4)
    with ThreadPoolExecutor(max_workers=1) as pool:
        native=pool.submit(bridge.wait_native_exchange,folder,state,binding,'4'*32,pin,clock=lambda:now,
            qualify=lambda:binding,qualify_consumed=lambda _:pytest.fail('cancelled claim'),pause=wait)
        try:
            assert notified.wait(3)
            value=bridge.read_host_request(folder,identity=binding.identity,source=binding.source,
                operator_image=binding.operator_image,session_nonce='4'*32,now=now)
            with pytest.raises(ValueError):
                bridge.respond_host(folder,claim_dir=custody,request=value,pin=pin,clock=lambda:now,qualify=lambda:binding,
                    inspect=lambda r:r.fingerprint,approve=lambda _:None,sign=lambda _:pytest.fail('cancelled sign'))
        finally:
            cancelled.set()
        with pytest.raises(ValueError):
            native.result(timeout=5)
    assert (folder/decision.REFUSED).read_bytes()==b'refused'
    assert not list(state.iterdir()) and not list(custody.iterdir())


def test_failed_postpublication_qualification_cannot_be_consumed(tmp_path):
    binding=binding_fixture()
    now=datetime.now(UTC)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw()
    folder=tmp_path/'exchange'
    state=tmp_path/'state'
    for path in (folder,state):
        path.mkdir(mode=0o700)
    args=dict(binding=binding,session_nonce='4'*32,request_nonce='5'*32)
    request=decision.read_request(decision.request_wire(issued=now,**args),now=now,**args)
    decision.issue_request(folder,request,clock=lambda:now,qualify=lambda:binding)
    payload=decision.approval_payload(request,now)
    wire=public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
    def qualify_host():
        if (folder/decision.APPROVAL).exists():
            raise ValueError('host observation changed after writing provisional approval')
        return binding
    with pytest.raises(ValueError):
        decision.publish_approval(folder,request,pin,wire,clock=lambda:now,qualify=qualify_host)
    assert (folder/decision.APPROVAL).exists()
    assert not (folder/decision.DELIVERED).exists()
    with pytest.raises(ValueError):
        decision.consume_approval(folder,state,request,pin,clock=lambda:now,qualify=lambda:binding,
                                  qualify_consumed=lambda _:binding)
    assert not list(state.iterdir())
    assert decision.refuse(folder) is True
    with pytest.raises(ValueError):
        decision.consume_approval(folder,state,request,pin,clock=lambda:now,qualify=lambda:binding,
                                  qualify_consumed=lambda _:binding)
    assert not list(state.iterdir())
