"""The host must independently requalify an exact stage before signing."""
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_lifecycle_decision as decision
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public


@pytest.fixture
def stage(tmp_path):
    now=datetime.now(UTC)
    binding=public.Binding('kaori-dev-fresh-vscode-'+'a'*16,'12345678-1234-4234-8234-123456789abc','b'*40,'sha256:'+'c'*64)
    args=dict(binding=binding,session_nonce='d'*32,request_nonce='e'*32,stage='virgin-schema')
    request=decision.read_request(decision.request_wire(issued=now,**args),now=now,**args)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw()
    folder=tmp_path/'stages'
    folder.mkdir(mode=0o700)
    (tmp_path/'signer').mkdir(mode=0o700)
    delivery.issue_request(folder,request,now=now)
    return now,binding,request,key,pin,folder


def test_host_signs_only_after_exact_live_independent_review_and_owner_click(stage):
    from scripts.devcontainer import fresh_lifecycle_stage_host as host

    now,binding,request,key,pin,folder=stage
    events=[]
    def check():
        events.append('source')
    def inspect(value):
        events.append('native')
        assert value==request
        return value.fingerprint
    def sign(payload):
        events.append('sign')
        return public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
    assert host.respond_stage(folder,claim_dir=folder.parent/"signer",project=binding.project,source=binding.source,image=binding.image,
        session_nonce=request.session_nonce,stage=request.stage,pin=pin,clock=lambda:now,
        check=check,inspect=inspect,approve=lambda r:(events.append('click') or r.fingerprint),sign=sign)==request.fingerprint
    assert events.index('native') < events.index('click') < events.index('sign')
    assert 'native' in events[events.index('click')+1:events.index('sign')]
    assert 'native' in events[events.index('sign')+1:]
    with pytest.raises(ValueError):
        host.respond_stage(folder,claim_dir=folder.parent/"signer",project=binding.project,source=binding.source,image=binding.image,
            session_nonce=request.session_nonce,stage=request.stage,pin=pin,clock=lambda:now,
            check=check,inspect=inspect,approve=lambda r:r.fingerprint,sign=sign)
    assert events.count('sign')==1


def test_host_refuses_stale_native_or_cancel_without_signing(stage):
    from scripts.devcontainer import fresh_lifecycle_stage_host as host

    now,binding,request,key,pin,folder=stage
    params=dict(project=binding.project,source=binding.source,image=binding.image,
                session_nonce=request.session_nonce,stage=request.stage,pin=pin,clock=lambda:now,
                check=lambda:None,sign=lambda p:pytest.fail('no signing authority'))
    for inspect,approve in ((lambda r:'bad',lambda r:r.fingerprint),(lambda r:r.fingerprint,lambda r:None)):
        with pytest.raises(ValueError):
            host.respond_stage(folder,claim_dir=folder.parent/"signer",inspect=inspect,approve=approve,**params)
    assert not (folder/'virgin-schema.approval.json').exists()


def test_new_stage_channel_is_separate_from_exact_custody_exchange(tmp_path):
    from scripts.devcontainer import fresh_native_custody_host_exchange as host

    identity,source,nonce='a'*64,'b'*40,'d'*32
    folder=tmp_path/('kaori-fresh-owner-'+nonce)
    stage=tmp_path/('kaori-fresh-lifecycle-'+nonce)
    folder.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    session=host.Session(identity,source,nonce,folder,tmp_path/'private',bytes(32),b'public',stage)
    image='sha256:'+'c'*64
    project='kaori-dev-fresh-vscode-'+identity[:16]
    args=host._mounts_for_session(['run',image,project,identity,'install'],image,session)
    assert f'type=bind,source={folder},target=/run/kaori/fresh-owner-exchange' in args
    assert f'type=bind,source={stage},target=/run/kaori/fresh-lifecycle-exchange' in args
    assert not list(folder.iterdir())


def test_independent_stage_native_readback_requires_exact_mounts_and_nonroot_transition(tmp_path):
    import json
    from subprocess import CompletedProcess

    from scripts.devcontainer import fresh_native_custody_host_exchange as host

    identity,source,nonce='a'*64,'b'*40,'d'*32
    owner=tmp_path/('kaori-fresh-owner-'+nonce)
    stages=tmp_path/('kaori-fresh-lifecycle-'+nonce)
    owner.mkdir(mode=0o700)
    stages.mkdir(mode=0o700)
    project='kaori-dev-fresh-vscode-'+identity[:16]
    image='sha256:'+'c'*64
    session=host.Session(identity,source,nonce,owner,tmp_path/'private',bytes(32),b'public',stages)
    now=datetime.now(UTC)
    binding=public.Binding(project,'12345678-1234-4234-8234-123456789abc',source,image)
    params=dict(binding=binding,session_nonce=nonce,request_nonce='e'*32,stage='virgin-schema')
    request=decision.read_request(decision.request_wire(issued=now,**params),now=now,**params)
    cid='f'*64
    mounts=[
        {'Destination':'/workspace/kaori','Source':'/fixture/source','Type':'bind','RW':True},
        {'Destination':'/run/kaori/fresh-owner-exchange','Source':str(owner),'Type':'bind','RW':True},
        {'Destination':'/run/kaori/fresh-lifecycle-exchange','Source':str(stages),'Type':'bind','RW':True},
        {'Destination':'/run/kaori/fresh-installer-owner.pub','Name':project+'-issuer-authority','Type':'volume','RW':False},
        {'Destination':'/home/vscode/.kaori-dev/fresh','Name':'kaori-dev-native-portable-state-v1','Type':'volume','RW':True},
    ]
    commands=[]
    def docker(context,args,**kwargs):
        commands.append(args)
        if args[0]=='inspect':
            raw='|'.join((cid,image,'true',json.dumps(mounts)))
        elif args[0]=='exec':
            assert cid in args and '--privileged' not in args
            script=args[args.index('-ec')+1]
            assert 'setpriv --reuid=1000 --regid=1000' in script and '--no-new-privs' in script
            assert args[-3:]==[project,binding.cluster,'virgin-schema']
            raw=request.fingerprint
        else:
            pytest.fail('Unexpected operation')
        return CompletedProcess(args,0,stdout=raw.encode(),stderr=b'')
    expected=('/fixture/source',str(owner),str(stages))
    assert host._inspect_stage_live(docker,'fixture',session,request,image,[],expected)==request.fingerprint
    mounts[2]['Source']='/foreign/stages'
    before=len(commands)
    with pytest.raises(ValueError):
        host._inspect_stage_live(docker,'fixture',session,request,image,[],expected)
    assert len(commands)==before+1


def test_worker_stage_cancel_is_not_masked_by_prior_cohort_response(tmp_path,monkeypatch):
    from scripts.devcontainer import fresh_native_custody_host_exchange as host
    from scripts.devcontainer.fresh_native_custody_exchange import RESPONSE

    identity,nonce='a'*64,'d'*32
    owner=tmp_path/('kaori-fresh-owner-'+nonce)
    stages=tmp_path/('kaori-fresh-lifecycle-'+nonce)
    owner.mkdir(mode=0o700)
    stages.mkdir(mode=0o700)
    (owner/RESPONSE).write_bytes(b'previous-cohort-approval')
    session=host.Session(identity,'b'*40,nonce,owner,tmp_path/'private',bytes(32),b'public',stages)
    def failed(*args,**kwargs):
        raise ValueError('cancelled')
    monkeypatch.setattr(host,'_service_stage_review',failed)
    with pytest.raises(ValueError):
        host._service_stage(None,None,session,'internal-workers',0,check=None,inspect=None,clock=None,operator_image=None)
    assert (stages/'internal-workers.refused').read_bytes()==b'refused'
    assert (owner/RESPONSE).read_bytes()==b'previous-cohort-approval'
