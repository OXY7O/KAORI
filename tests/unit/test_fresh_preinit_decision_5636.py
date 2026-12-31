"""Pre-init authorization has no synthetic cluster UUID and no replay path."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_native_custody_public as public


def fixture_binding():
    from scripts.devcontainer import fresh_preinit_decision as preinit

    return preinit.PreInitBinding(
        project='kaori-dev-fresh-vscode-'+'a'*16,
        identity='a'*64, source='b'*40,
        operator_container='c'*64, operator_image='sha256:'+'d'*64,
        provider_container='e'*64, provider_image='sha256:'+'f'*64,
        database_container='1'*64, database_image='sha256:'+'2'*64,
        provider_ca_sha256='3'*64,
    )


def signed_request():
    from scripts.devcontainer import fresh_preinit_decision as preinit

    binding=fixture_binding()
    now=datetime.now(UTC)
    args=dict(binding=binding,session_nonce='4'*32,request_nonce='5'*32)
    raw=preinit.request_wire(issued=now,**args)
    request=preinit.read_request(raw,now=now,**args)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw()
    payload=preinit.approval_payload(request,now)
    wire=public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
    return binding, now, args, request, key, pin, payload, wire


def test_preinit_is_distinct_from_post_init_and_custody_selection():
    from scripts.devcontainer import fresh_native_custody_exchange as exchange
    from scripts.devcontainer import fresh_preinit_decision as preinit

    binding,now,args,request,key,pin,payload,wire=signed_request()
    assert 'cluster' not in json.loads(request.raw)['binding']
    assert 'cluster' not in payload['binding']
    assert payload['decision']=='initialize-fresh-provider'
    assert payload['provider_initialization_authorized'] is True
    assert all(payload[k] is False for k in public.FLAGS)
    assert preinit.verify_approval(wire,pin,request=request,now=now)==payload
    selection=exchange.selection_payload(binding.identity,binding.source,args['session_nonce'],now)
    wrong=public.canonical({'payload':selection,'signature':key.sign(public.canonical(selection)).hex()})
    with pytest.raises(ValueError):
        preinit.verify_approval(wrong,pin,request=request,now=now)


@pytest.mark.parametrize('field,value',[
    ('identity','6'*64),('operator_container','6'*64),
    ('operator_image','sha256:'+'6'*64),('provider_container','6'*64),
    ('provider_image','sha256:'+'6'*64),('database_container','6'*64),
    ('database_image','sha256:'+'6'*64),('provider_ca_sha256','6'*64),('source','6'*40),
])
def test_exact_observed_binding_cannot_drift(field,value):
    from scripts.devcontainer import fresh_preinit_decision as preinit

    binding,now,args,request,*_=signed_request()
    with pytest.raises(ValueError):
        preinit.read_request(request.raw,now=now,**(args|{'binding':replace(binding,**{field:value})}))


def test_preinit_rejects_expired_reissued_or_expanded_authority():
    from scripts.devcontainer import fresh_preinit_decision as preinit

    _,now,args,request,key,pin,payload,wire=signed_request()
    for extra in ({'cluster':'00000000-0000-0000-0000-000000000000'},
                  {'execution_authorized':True},{'root_token':'synthetic'},
                  {'provider_initialization_authorized':False}):
        modified=payload|extra
        forged=public.canonical({'payload':modified,'signature':key.sign(public.canonical(modified)).hex()})
        with pytest.raises(ValueError):
            preinit.verify_approval(forged,pin,request=request,now=now)
    with pytest.raises(ValueError):
        preinit.verify_approval(wire,pin,request=request,now=now+timedelta(minutes=5))
    with pytest.raises(ValueError):
        preinit.read_request(request.raw,now=now,**(args|{'request_nonce':'6'*32}))


def test_preinit_delivery_is_create_only_and_drift_refuses(tmp_path):
    from scripts.devcontainer import fresh_preinit_decision as preinit

    binding,now,_,request,_,pin,_,wire=signed_request()
    folder=tmp_path/'exchange'
    state=tmp_path/'native-state'
    for path in (folder,state):
        path.mkdir(mode=0o700)
    def qualify():  # synthetic readback of exact fixed native identity
        return binding
    preinit.issue_request(folder,request,clock=lambda:now,qualify=qualify)
    with pytest.raises(ValueError):
        preinit.issue_request(folder,request,clock=lambda:now,qualify=qualify)
    with pytest.raises(ValueError):
        preinit.publish_approval(folder,request,pin,wire,clock=lambda:now,qualify=lambda: replace(binding,source='6'*40))
    preinit.publish_approval(folder,request,pin,wire,clock=lambda:now,qualify=qualify)
    with pytest.raises(ValueError):
        preinit.consume_approval(folder,state,request,pin,clock=lambda:now,qualify=lambda: replace(binding,provider_container='6'*64),qualify_consumed=lambda _:binding)
    assert not list(state.iterdir())
    assert preinit.consume_approval(folder,state,request,pin,clock=lambda:now,qualify=qualify,qualify_consumed=lambda _:binding)==request.fingerprint
    assert len(list(state.iterdir()))==1
    with pytest.raises(ValueError):
        preinit.consume_approval(folder,state,request,pin,clock=lambda:now,qualify=qualify,qualify_consumed=lambda _:binding)


def test_preinit_cancel_does_not_allow_later_publication(tmp_path):
    from scripts.devcontainer import fresh_preinit_decision as preinit

    binding,now,_,request,_,pin,_,wire=signed_request()
    folder=tmp_path/'exchange'
    folder.mkdir(mode=0o700)
    preinit.issue_request(folder,request,clock=lambda:now,qualify=lambda: binding)
    assert preinit.refuse(folder) is True
    assert preinit.refuse(folder) is True
    with pytest.raises(ValueError):
        preinit.publish_approval(folder,request,pin,wire,clock=lambda:now,qualify=lambda: binding)


@pytest.mark.parametrize('status,rc,services',[
    ({'initialized':True,'sealed':True,'storage_type':'postgresql'},2,{'db','redis','secret-store'}),
    ({'initialized':False,'sealed':False,'storage_type':'postgresql'},0,{'db','redis','secret-store'}),
    ({'initialized':False,'sealed':True,'storage_type':'postgresql','cluster_id':'existing'},2,{'db','redis','secret-store'}),
    ({'initialized':False,'sealed':True,'storage_type':'postgresql'},2,{'db','redis','secret-store','workspace'}),
])
def test_virgin_status_refuses_existing_or_unknown_state(status,rc,services):
    from scripts.devcontainer import fresh_preinit_decision as preinit

    with pytest.raises(ValueError):
        preinit.virgin_status(status,rc,services)
    assert preinit.virgin_status({'initialized':False,'sealed':True,'storage_type':'postgresql'},2,
                                 {'db','redis','secret-store'}) is None


def test_host_signs_only_after_exact_click_and_live_readback(tmp_path):
    from scripts.devcontainer import fresh_preinit_decision as preinit

    binding,now,_,request,key,pin,_,_=signed_request()
    folder=tmp_path/'exchange'
    custody=tmp_path/'host-custody'
    for path in (folder,custody):
        path.mkdir(mode=0o700)
    preinit.issue_request(folder,request,clock=lambda:now,qualify=lambda: binding)
    calls=[]
    def sign(payload):
        calls.append(payload)
        return public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
    kwargs=dict(claim_dir=custody,request=request,pin=pin,clock=lambda:now,
                qualify=lambda:binding,inspect=lambda _:request.fingerprint,sign=sign)
    with pytest.raises(ValueError):
        preinit.respond(folder,approve=lambda _:'wrong',**kwargs)
    assert not calls and not list(custody.iterdir())
    with pytest.raises(ValueError):
        preinit.respond(folder,approve=lambda _:request.fingerprint,**(kwargs|{'inspect':lambda _:'wrong'}))
    assert not calls
    assert preinit.respond(folder,approve=lambda _:request.fingerprint,**kwargs)==request.fingerprint
    assert len(calls)==1 and len(list(custody.iterdir()))==1
    with pytest.raises(ValueError):
        preinit.respond(folder,approve=lambda _:request.fingerprint,**kwargs)
    assert len(calls)==1


def test_virgin_markers_require_empty_store_and_schema(tmp_path):
    from scripts.devcontainer import fresh_preinit_decision as preinit

    binding=fixture_binding()
    state=tmp_path/'state'
    state.mkdir(mode=0o700)
    (state/'startup').mkdir(mode=0o700)
    for name,raw in (('prepared-source',(binding.source+'\n').encode()),
                     ('native-preinit',b''),('postgres-runtime.input',b'synthetic')):
        path=state/name
        path.write_bytes(raw)
        path.chmod(0o600)
    preinit.virgin_markers(state,binding.source,provider_count='0',app_count='0')
    for name in ('cluster-id','installed-source','wizard-bootstrap-attempted','native-schema-ready','fresh-credential-consumer.pending','fresh-credential-consumer.session'):
        path=state/name
        path.symlink_to(state/'missing')
        with pytest.raises(ValueError):
            preinit.virgin_markers(state,binding.source,provider_count='0',app_count='0')
        path.unlink()
    for provider,app in (('1','0'),('0','1'),('unknown','0')):
        with pytest.raises(ValueError):
            preinit.virgin_markers(state,binding.source,provider_count=provider,app_count=app)


def test_preinit_wizard_needs_separate_owner_approval_no_credentials():
    from http.client import HTTPConnection
    from threading import Thread
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI

    _,now,_,request,*_=signed_request()
    with InstallerUI() as ui:
        thread=Thread(target=ui.server.serve_forever,daemon=True)
        thread.start()
        try:
            u=urlsplit(ui.url)
            c=HTTPConnection(u.hostname,u.port,timeout=3)
            c.request('GET',u.path)
            r=c.getresponse()
            cookie=r.getheader('Set-Cookie').split(';')[0]
            r.read()
            headers={'Cookie':cookie,'Origin':ui.origin,'Content-Type':'application/x-www-form-urlencoded'}
            def post(action, fingerprint=None):
                fields={'csrf':ui.csrf,'action':action}
                if fingerprint is not None:
                    fields['fingerprint']=fingerprint
                c.request('POST','/',urlencode(fields),headers)
                res=c.getresponse()
                return res.status,res.read()
            assert post('prepare')[0]==303
            ui.await_preinit(request,now)
            c.request('GET','/',headers={'Cookie':cookie})
            r=c.getresponse()
            body=r.read()
            assert r.status==200 and b'Initialize Secret Store' in body
            assert b'Approve Initialization' in body and b'Not Initialized' in body
            assert b'Step 2 of 5' in body and b'type="password"' not in body
            assert post('approve-stage',request.fingerprint)[0]==409
            assert post('approve-preinit','f'*64)[0]==409
            assert post('approve-preinit',request.fingerprint)[0]==303
            assert ui.preinit_approval==request.fingerprint
            assert post('approve-preinit',request.fingerprint)[0]==409
            ui.finish_preinit(request,now)
            assert ui.phase=='preparing'
            with pytest.raises(ValueError):
                ui.await_preinit(request,now)
        finally:
            ui.server.shutdown()
            thread.join(timeout=3)


def test_native_readback_qualifies_only_exact_service_labels_and_storage(monkeypatch):
    from scripts.devcontainer import fresh_preinit_native as native

    binding=fixture_binding()
    project=binding.project
    rows=[
        {'Id':binding.provider_container,'Image':binding.provider_image,'State':{'Running':True},
         'Labels':{'com.docker.compose.project':project,'com.docker.compose.service':'secret-store'},
         'Mounts':[]},
        {'Id':binding.database_container,'Image':binding.database_image,'State':{'Running':True},
         'Labels':{'com.docker.compose.project':project,'com.docker.compose.service':'db'},
         'Mounts':[{'Destination':'/var/lib/postgresql/data','Type':'volume',
                    'Name':project+'_kaori_postgres_data','RW':True}]},
    ]
    native.service_binding(rows[0],project,'secret-store')
    native.service_binding(rows[1],project,'db')
    for bad in (rows[1]|{'Mounts':[]},rows[1]|{'Labels':{'com.docker.compose.project':'other','com.docker.compose.service':'db'}},
                rows[1]|{'State':{'Running':False}}):
        with pytest.raises(ValueError):
            native.service_binding(bad,project,'db')


def test_preinit_ui_cannot_rebind_later_schema_to_different_installation():
    from scripts.devcontainer import fresh_lifecycle_decision as lifecycle
    from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI

    binding,now,_,request,*_=signed_request()
    with InstallerUI() as ui:
        ui.phase='preparing'
        ui.await_preinit(request,now)
        # Test-only synthetic host delivery receipt.
        ui.preinit_approval=request.fingerprint
        ui.phase='preinit-approved'
        ui.finish_preinit(request,now)
        for session,source in (('6'*32,binding.source),(request.session_nonce,'6'*40)):
            post_binding=public.Binding(binding.project,'12345678-1234-4234-8234-123456789abc',source,binding.operator_image)
            args=dict(binding=post_binding,session_nonce=session,request_nonce='7'*32,stage='virgin-schema')
            stage=lifecycle.read_request(lifecycle.request_wire(issued=now,**args),now=now,**args)
            with pytest.raises(ValueError):
                ui.await_stage(stage,now)


def test_preinit_consumption_rechecks_clock_after_slow_readback(tmp_path):
    from scripts.devcontainer import fresh_preinit_decision as preinit

    binding,now,_,request,_,pin,_,wire=signed_request()
    folder=tmp_path/'exchange'
    state=tmp_path/'state'
    for path in (folder,state):
        path.mkdir(mode=0o700)
    preinit.issue_request(folder,request,clock=lambda:now,qualify=lambda:binding)
    preinit.publish_approval(folder,request,pin,wire,clock=lambda:now,qualify=lambda:binding)
    current=[now]
    def observe():
        current[0]=now+timedelta(minutes=5)
        return binding
    with pytest.raises(ValueError):
        preinit.consume_approval(folder,state,request,pin,clock=lambda:current[0],
                                 qualify=observe,qualify_consumed=lambda _:binding)
    assert not list(state.iterdir())


@pytest.mark.parametrize('marker',[
    'fresh-custody-preparation.json','fresh-custody-provision.json','fresh-custody-native-lease.json',
    'managed-technical-custody-claim.json','fresh-preinit.consumed.json',
])
def test_virgin_qualification_refuses_prior_attempt_marker(tmp_path,marker):
    from scripts.devcontainer import fresh_preinit_decision as preinit

    binding=fixture_binding()
    state=tmp_path/'state'
    state.mkdir(mode=0o700)
    (state/'startup').mkdir(mode=0o700)
    for name,raw in (('prepared-source',(binding.source+'\n').encode()),
                     ('native-preinit',b''),('postgres-runtime.input',b'synthetic')):
        path=state/name
        path.write_bytes(raw)
        path.chmod(0o600)
    (state/marker).symlink_to(state/'missing')
    with pytest.raises(ValueError):
        preinit.virgin_markers(state,binding.source,provider_count='0',app_count='0')


def test_preinit_provider_network_binding_rejects_other_database_and_extra_peers():
    from scripts.devcontainer import fresh_preinit_native as native

    binding=fixture_binding()
    project=binding.project
    netid='8'*64
    redis='9'*64
    net={'Id':netid,'Labels':{'com.docker.compose.project':project},
         'Containers':{binding.provider_container:{},binding.database_container:{},redis:{}}}
    provider={project+'_default':{'NetworkID':netid,'Aliases':['secret-store']}}
    database={project+'_default':{'NetworkID':netid,'Aliases':['db']}}
    redis_net={project+'_default':{'NetworkID':netid,'Aliases':['redis']}}
    native.qualify_network(net,provider,database,redis_net,project,binding.provider_container,binding.database_container,redis)
    for bad in (net|{'Containers':net['Containers']|{'7'*64:{}}},
                net|{'Labels':{'com.docker.compose.project':'other'}}):
        with pytest.raises(ValueError):
            native.qualify_network(bad,provider,database,redis_net,project,binding.provider_container,binding.database_container,redis)
    with pytest.raises(ValueError):
        native.qualify_network(net,provider,{project+'_default':{'NetworkID':netid,'Aliases':['other']}},
                               redis_net,project,binding.provider_container,binding.database_container,redis)
    with pytest.raises(ValueError):
        native.qualify_network(net,provider,database,{project+'_default':{'NetworkID':netid,'Aliases':['redis','db']}},
                               project,binding.provider_container,binding.database_container,redis)

@pytest.mark.parametrize('suffix,extra,ok',[
    ('@db:5432/kaori_secret_store?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem','',True),
    ('@other:5432/kaori_secret_store?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem','',False),
    ('@db:5432/kaori_secret_store?sslmode=disable&sslrootcert=/openbao/config/tls/postgres-ca.pem','',False),
    ('@db:5432/other?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem','',False),
    ('@db:5432/kaori_secret_store?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem',
     'VAULT_PG_CONNECTION_URL=foreign\n',False),
])
def test_provider_url_predicate_prints_only_fixed_public_result(suffix,extra,ok):
    import subprocess

    from scripts.devcontainer import fresh_preinit_native as native

    synthetic='a'*64
    data='BAO_PG_CONNECTION_URL=postgresql://kaori_secret_store:'+synthetic+suffix+'\n'+extra
    result=subprocess.run(['awk',native.URL_PREDICATE],input=data,text=True,capture_output=True,check=False)
    assert (result.returncode==0) is ok
    assert result.stdout==('QUALIFIED\n' if ok else '')
    assert synthetic not in result.stderr
