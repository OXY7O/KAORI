"""Exact command and output boundary; native provider invocation simulated."""
import base64
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from tests.unit.test_fresh_encrypted_custody_5636 import context
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory


@pytest.fixture
def quarantine_directory():
    with TemporaryDirectory(prefix="kaori-quarantine-fixture-",dir="/dev/shm") as path:
        yield Path(path)


def init_output(values):
    return json.dumps({'unseal_keys_b64':[base64.b64encode(x).decode() for x in values[:5]],
        'unseal_keys_hex':[x.hex() for x in values[:5]],'unseal_shares':5,'unseal_threshold':3,
        'recovery_keys_b64':[],'recovery_keys_hex':[],'recovery_keys_shares':0,'recovery_keys_threshold':0,
        'root_token':base64.b64encode(values[5]).decode()}).encode()


def test_native_init_executor_custodies_exact_ciphertext_once(tmp_path,monkeypatch,external_directory,quarantine_directory):
    from scripts.devcontainer import fresh_native_provider_executor as executor
    from scripts.devcontainer import fresh_native_unseal_quorum as quorum

    custody,dispatch,state,target,values=context(tmp_path,monkeypatch,external_directory)
    now=datetime.now(UTC)
    selected=executor.InitAdmission(dispatch,target,'a'*64,now,now+timedelta(seconds=90))
    calls=[]
    raw=init_output(values)
    expected=quorum.SealObservation(dispatch.binding,True,0,'',None)
    capture=executor.CaptureLease(replace(target,directory=quarantine_directory,directory_identity=custody.observe_directory(quarantine_directory)),selected.operation_ref,"c"*64)
    def run(args,attempt):
        assert executor.require_capture_ready(state,capture,attempt)==sha256(attempt).hexdigest()
        assert args[:3]==['docker','exec',dispatch.binding.provider_container]
        assert 'BAO_MAX_RETRIES=0' in args and 'VAULT_MAX_RETRIES=0' in args
        calls.append(args)
        return executor.capture_output(state,capture,attempt,raw,returncode=0)
    def completion(attempt,digest):
        assert digest==sha256(raw).hexdigest()
        return executor.NativeInitCompletion(attempt,digest,expected,'b'*64)
    plan=dict(zip(executor.admission.RECIPIENT_PATHS,(*target.readiness.share_recipient_sha256,
        target.readiness.root_recipient_sha256),strict=True))
    kwargs=dict(clock=lambda:now,qualify_before=lambda:selected,qualify_target=lambda:target,
        qualify_dispatch=lambda:dispatch,read_public_digest=plan.__getitem__,qualify_completion=completion,
        capture=capture,qualify_capture=lambda:capture,run_captured=run)
    result=executor.execute_encrypted_init(state,selected,**kwargs)
    assert result.ciphertext_sha256==tuple(sha256(x).hexdigest() for x in values)
    assert (state/executor.COMPLETE).is_file() and len(calls)==1
    with pytest.raises(ValueError):
        executor.execute_encrypted_init(state,selected,**kwargs)
    assert len(calls)==1


@pytest.mark.parametrize('fault',['plaintext-root','wrong-hex','wrong-threshold','unknown-field','duplicate-json'])
def test_native_init_output_refuses_unqualified_encrypted_json(tmp_path,monkeypatch,external_directory,fault):
    from scripts.devcontainer import fresh_native_provider_executor as executor

    _,_,_,target,values=context(tmp_path,monkeypatch,external_directory)
    result=json.loads(init_output(values))
    if fault=='plaintext-root':
        result['root_token']='plaintext'
    elif fault=='wrong-hex':
        result['unseal_keys_hex'][0]=values[1].hex()
    elif fault=='wrong-threshold':
        result['unseal_threshold']=2
    elif fault=='unknown-field':
        result['secret']='unexpected'
    raw=json.dumps(result).encode()
    if fault=='duplicate-json':
        raw=raw[:-1]+b',"root_token":"foreign"}'
    with pytest.raises(ValueError):
        executor.parse_encrypted_init_output(raw,target)


def test_native_unseal_command_uses_stdin_and_exact_pending(tmp_path,monkeypatch,external_directory):
    import os
    from dataclasses import asdict
    from hashlib import sha256

    from scripts.devcontainer import fresh_native_capture_owner as owner
    from scripts.devcontainer import fresh_native_custody_public as public
    from scripts.devcontainer import fresh_native_daemon_observer as daemon
    from scripts.devcontainer import fresh_native_provider_executor as executor
    from scripts.devcontainer import fresh_native_unseal_quorum as quorum
    from tests.unit.test_fresh_native_unseal_quorum_5636 import context as quorum_context

    _,controller,admit,_,state,_=quorum_context(tmp_path,monkeypatch,external_directory)
    offer=admit(2)
    before=controller._status
    status=quorum.SealObservation(controller.scope.binding,True,1,'22222222-3333-4444-8555-666666666666',None)
    init=public.canonical({'schema':'kaori.native_init_executor.complete.v1',
        'attempt_sha256':'a'*64,'custody_complete_sha256':controller.scope.custody_complete_sha256,
        'native_completion':asdict(executor.NativeInitCompletion('a'*64,'b'*64,before,'c'*64)),**public.FLAGS})
    path=state/executor.COMPLETE
    path.touch(mode=0o600)
    path.write_bytes(init)
    attempt=public.canonical({'schema':'kaori.native_unseal.attempt.v1','scope_sha256':controller.scope_sha256,
        'slot':2,'delivery':asdict(offer.delivery),'issued_at':offer.issued.isoformat(),
        'expires_at':offer.expires.isoformat(),'before':asdict(before),**public.FLAGS})
    path=state/quorum.PENDING
    path.touch(mode=0o600)
    path.write_bytes(attempt)
    called=[]
    observations=[before]
    def run(args,**kwargs):
        assert kwargs['executable'].startswith('/proc/self/fd/')
        assert kwargs['env']['DOCKER_CONFIG']=='/dev/null' and kwargs['env']['DOCKER_HOST']=='unix:///var/run/docker.sock'
        assert args[:4]==['docker','exec','-i',controller.scope.binding.provider_container]
        assert args[-4:]==['write','-format=json','sys/unseal','-']
        assert 'BAO_MAX_RETRIES=0' in args
        assert 'KAORI_NATIVE_UNSEAL_OPERATION='+sha256(attempt).hexdigest() in args
        record=json.loads((state/'fresh-native-unseal-command-2.dispatch').read_bytes())
        assert record['command_sha256']==sha256(public.canonical(args)).hexdigest()
        assert record['dispatched_at']==offer.issued.isoformat()
        assert json.loads(kwargs['input'])=={'key':base64.b64encode(b'x'*33).decode()}
        assert b'x'*33 not in ' '.join(args).encode()
        called.append(1)
        observations[0]=status
        return SimpleNamespace(returncode=0)
    docker=owner.ExecutableIdentity('/usr/bin/docker',1,2,'a'*64)
    identity=daemon.DaemonIdentity(3,4,0,5,'1.57','b'*64)
    monkeypatch.setattr(owner,'open_pinned_docker',lambda value:os.open('/dev/null',os.O_RDONLY))
    monkeypatch.setattr(daemon,'observe_local_daemon',lambda value:identity)
    monkeypatch.setattr(daemon,'socket_identity',lambda:(3,4,0,5))
    monkeypatch.setattr(daemon,'_get_exact',lambda *_: {'Id':controller.scope.binding.provider_container,
        'Image':controller.scope.binding.provider_image,'State':{'Running':True}})
    monkeypatch.setattr(executor.subprocess,'run',run)
    command=executor.NativeUnsealCommand(state,controller.scope,clock=controller.clock,qualify_scope=lambda:controller.scope,
        qualify_share=admit,qualify_init=lambda:init,observe=lambda:observations[0],
        qualify_stopped=lambda digest:executor.NativeUnsealCompletion(digest,status,'d'*64),
        qualify_docker=lambda:docker,qualify_daemon=lambda:identity)
    # Real pinned OpenBao PGP output is canonical lowercase hex, not raw bytes.
    assert command(2,bytearray(b'78'*33))==status and called==[1]
    with pytest.raises(ValueError):
        command(2,bytearray(b'78'*33))
    assert called==[1]


def test_native_init_refuses_occupied_external_custody_before_dispatch(tmp_path,monkeypatch,external_directory,quarantine_directory):
    from scripts.devcontainer import fresh_native_provider_executor as executor

    custody,dispatch,state,target,_=context(tmp_path,monkeypatch,external_directory)
    (target.directory/'existing').write_bytes(b'other custody')
    now=datetime.now(UTC)
    selected=executor.InitAdmission(dispatch,target,'a'*64,now,now+timedelta(seconds=90))
    calls=[]
    capture=executor.CaptureLease(replace(target,directory=quarantine_directory,directory_identity=custody.observe_directory(quarantine_directory)),selected.operation_ref,"c"*64)
    plan=dict(zip(executor.admission.RECIPIENT_PATHS,(*target.readiness.share_recipient_sha256,
        target.readiness.root_recipient_sha256),strict=True))
    with pytest.raises(ValueError):
        executor.execute_encrypted_init(state,selected,clock=lambda:now,qualify_before=lambda:selected,
            qualify_target=lambda:target,qualify_dispatch=lambda:dispatch,read_public_digest=plan.__getitem__,
            qualify_completion=lambda *_:None,capture=capture,qualify_capture=lambda:capture,run_captured=lambda *_:calls.append(1))
    assert not calls and not (state/executor.PENDING).exists()


@pytest.mark.parametrize('fault',['timeout','failed-completion'])
def test_valid_ciphertext_quarantined_even_if_native_completion_uncertain(tmp_path,monkeypatch,external_directory,quarantine_directory,fault):
    from scripts.devcontainer import fresh_native_provider_executor as executor

    custody,dispatch,state,target,values=context(tmp_path,monkeypatch,external_directory)
    now=datetime.now(UTC)
    selected=executor.InitAdmission(dispatch,target,'a'*64,now,now+timedelta(seconds=90))
    capture=executor.CaptureLease(replace(target,directory=quarantine_directory,
        directory_identity=custody.observe_directory(quarantine_directory)),selected.operation_ref,'c'*64)
    calls=[]
    raw=init_output(values)
    def run(args,attempt):
        calls.append(1)
        result=executor.capture_output(state,capture,attempt,raw,returncode=None if fault=='timeout' else 0)
        if fault=='timeout':
            raise TimeoutError()
        return result
    plan=dict(zip(executor.admission.RECIPIENT_PATHS,(*target.readiness.share_recipient_sha256,
        target.readiness.root_recipient_sha256),strict=True))
    kwargs=dict(clock=lambda:now,qualify_before=lambda:selected,qualify_target=lambda:target,
        qualify_dispatch=lambda:dispatch,read_public_digest=plan.__getitem__,qualify_completion=lambda *_:None,
        capture=capture,qualify_capture=lambda:capture,run_captured=run)
    with pytest.raises(ValueError):
        executor.execute_encrypted_init(state,selected,**kwargs)
    assert (state/executor.PENDING).exists() and not (state/executor.COMPLETE).exists()
    assert (capture.target.directory/executor.CAPTURE_COMPLETE).is_file()
    assert len(list(capture.target.directory.glob('quarantine-*.pgp.json')))==6
    assert not list(target.directory.iterdir())
    with pytest.raises(ValueError):
        executor.execute_encrypted_init(state,selected,**kwargs)
    assert calls==[1]


def test_dispatch_refuses_quarantine_marker_drift_after_preparation(tmp_path,monkeypatch,external_directory,quarantine_directory):
    from scripts.devcontainer import fresh_native_provider_executor as executor

    custody,dispatch,state,target,_=context(tmp_path,monkeypatch,external_directory)
    now=datetime.now(UTC)
    selected=executor.InitAdmission(dispatch,target,'a'*64,now,now+timedelta(seconds=90))
    capture=executor.CaptureLease(replace(target,directory=quarantine_directory,
        directory_identity=custody.observe_directory(quarantine_directory)),selected.operation_ref,'c'*64)
    calls=[]
    def qualify_before():
        marker=capture.target.directory/executor.CAPTURE_PENDING
        if marker.exists():
            marker.write_bytes(b'foreign')
        return selected
    plan=dict(zip(executor.admission.RECIPIENT_PATHS,(*target.readiness.share_recipient_sha256,
        target.readiness.root_recipient_sha256),strict=True))
    with pytest.raises(ValueError):
        executor.execute_encrypted_init(state,selected,clock=lambda:now,qualify_before=qualify_before,
            qualify_target=lambda:target,qualify_dispatch=lambda:dispatch,read_public_digest=plan.__getitem__,
            qualify_completion=lambda *_:None,capture=capture,qualify_capture=lambda:capture,run_captured=lambda *_:calls.append(1))
    assert not calls


@pytest.mark.parametrize("raw",[b"x"*33,b"78"*32,b"AB"*33,b"78"*33+b"\n",b"g0"*33,b"eHh4"*11])
def test_native_unseal_frame_rejects_noncanonical_provider_representation(raw):
    from scripts.devcontainer import fresh_native_provider_executor as executor
    with pytest.raises(ValueError):
        executor.native_unseal_frame(bytearray(raw))


def test_native_unseal_frame_normalizes_only_qualified_lower_hex():
    from scripts.devcontainer import fresh_native_provider_executor as executor
    material=bytearray(b"78"*33)
    frame=executor.native_unseal_frame(material)
    assert type(frame) is bytearray
    assert json.loads(frame)=={"key":base64.b64encode(b"x"*33).decode()}
    assert material==b"78"*33


def capture_fixture(tmp_path,monkeypatch,external_directory,quarantine_directory):
    from scripts.devcontainer import fresh_native_provider_executor as executor

    custody,dispatch,state,target,values=context(tmp_path,monkeypatch,external_directory)
    capture=executor.CaptureLease(replace(target,directory=quarantine_directory,
        directory_identity=custody.observe_directory(quarantine_directory)),'a'*64,'c'*64)
    attempt=b'fixture-only exact attempt'
    marker=quarantine_directory/executor.CAPTURE_PENDING
    marker.touch(mode=0o600)
    marker.write_bytes(executor._capture_marker(capture,attempt))
    return executor,state,capture,attempt,values


def test_partial_native_capture_preserves_only_complete_qualified_packets(tmp_path,monkeypatch,external_directory,quarantine_directory):
    executor,state,capture,attempt,values=capture_fixture(tmp_path,monkeypatch,external_directory,quarantine_directory)
    raw=init_output(values)
    first=base64.b64encode(values[0])
    second=base64.b64encode(values[1])
    prefix=raw[:raw.index(second)+len(second)//2]
    assert executor.capture_partial_output(state,capture,attempt,prefix)==(1,)
    assert (quarantine_directory/'quarantine-1.pgp.json').is_file()
    assert not (quarantine_directory/'quarantine-2.pgp.json').exists()
    assert not (quarantine_directory/executor.CAPTURE_COMPLETE).exists()
    assert first in (quarantine_directory/'quarantine-1.pgp.json').read_bytes()
    result=executor.capture_output(state,capture,attempt,raw,returncode=0)
    assert executor._read_capture(state,capture,attempt,result)==values


def test_partial_native_capture_keeps_original_when_prefix_conflicts(tmp_path,monkeypatch,external_directory,quarantine_directory):
    executor,state,capture,attempt,values=capture_fixture(tmp_path,monkeypatch,external_directory,quarantine_directory)
    raw=init_output(values)
    first=base64.b64encode(values[0])
    prefix=raw[:raw.index(first)+len(first)+1]
    executor.capture_partial_output(state,capture,attempt,prefix)
    marker=quarantine_directory/'quarantine-1.pgp.json'
    original=marker.read_bytes()
    foreign=raw.replace(first,base64.b64encode(values[1]),1)
    with pytest.raises(ValueError):
        executor.capture_partial_output(state,capture,attempt,foreign)
    assert marker.read_bytes()==original and not (quarantine_directory/executor.CAPTURE_COMPLETE).exists()
    assert (quarantine_directory/executor.CAPTURE_REFUSED).is_file()
    with pytest.raises(ValueError):
        executor.capture_output(state,capture,attempt,raw,returncode=0)
    assert not (quarantine_directory/executor.CAPTURE_COMPLETE).exists()


def test_partial_stream_capture_survives_dispatcher_exit(tmp_path,monkeypatch,external_directory,quarantine_directory):
    import os
    import select
    import time

    executor,state,capture,attempt,values=capture_fixture(tmp_path,monkeypatch,external_directory,quarantine_directory)
    raw=init_output(values)
    final=base64.b64encode(values[5])
    prefix=raw[:raw.index(final)+len(final)//2]
    reader,writer=os.pipe()
    done_read,done_write=os.pipe()
    launcher=os.fork()
    if launcher==0:
        os.close(writer)
        os.close(done_read)
        capture_owner=os.fork()
        if capture_owner==0:
            result=b'0'
            try:
                executor.capture_owned_stream(state,capture,attempt,reader,
                    qualify_capture=lambda:capture,read_returncode=lambda:None,timeout=2)
            except ValueError:
                result=b'1'
            except BaseException:
                pass
            finally:
                os.close(reader)
                os.write(done_write,result)
                os.close(done_write)
                os._exit(0 if result==b'1' else 1)
        os.close(reader)
        os.close(done_write)
        os._exit(0)
    os.close(reader)
    os.close(done_write)
    _,status=os.waitpid(launcher,0)
    assert os.WEXITSTATUS(status)==0
    # Actual pipe stream is delivered after its dispatcher has exited.
    try:
        for offset in range(0,len(prefix),73):
            os.write(writer,prefix[offset:offset+73])
    finally:
        os.close(writer)
    try:
        assert select.select([done_read],[],[],4)[0] and os.read(done_read,1)==b'1'
    finally:
        os.close(done_read)
    deadline=time.monotonic()+3
    while not (quarantine_directory/executor.CAPTURE_REFUSED).exists() and time.monotonic()<deadline:
        time.sleep(0.025)
    assert all((quarantine_directory/f'quarantine-{n}.pgp.json').exists() for n in range(1,6))
    assert not (quarantine_directory/'quarantine-6.pgp.json').exists()
    assert (quarantine_directory/executor.CAPTURE_REFUSED).is_file()
    assert not (quarantine_directory/executor.CAPTURE_COMPLETE).exists()


def test_capture_owner_stream_complete_only_after_eof(tmp_path,monkeypatch,external_directory,quarantine_directory):
    import os
    from threading import Thread

    executor,state,capture,attempt,values=capture_fixture(tmp_path,monkeypatch,external_directory,quarantine_directory)
    raw=init_output(values)
    reader,writer=os.pipe()
    def emit():
        try:
            for offset in range(0,len(raw),71):
                os.write(writer,raw[offset:offset+71])
        finally:
            os.close(writer)
    thread=Thread(target=emit,daemon=True)
    thread.start()
    try:
        result=executor.capture_owned_stream(state,capture,attempt,reader,
            qualify_capture=lambda:capture,read_returncode=lambda:0,timeout=3)
        assert executor._read_capture(state,capture,attempt,result)==values
    finally:
        os.close(reader)
        thread.join(3)


def test_partial_capture_never_persists_unqualified_root_or_unknown_json(tmp_path,monkeypatch,external_directory,quarantine_directory):
    executor,state,capture,attempt,values=capture_fixture(tmp_path,monkeypatch,external_directory,quarantine_directory)
    raw=init_output(values)
    root=base64.b64encode(values[5])
    bad=raw.replace(root,b'plaintext-fixture-only')
    with pytest.raises(ValueError):
        executor.capture_partial_output(state,capture,attempt,bad)
    assert all((quarantine_directory/f'quarantine-{n}.pgp.json').is_file() for n in range(1,6))
    assert not (quarantine_directory/'quarantine-6.pgp.json').exists()
    assert not (quarantine_directory/executor.CAPTURE_COMPLETE).exists()
    assert all(b'plaintext-fixture-only' not in path.read_bytes() for path in quarantine_directory.iterdir())


def test_incomplete_eof_latches_hold_and_no_later_promotion(tmp_path,monkeypatch,external_directory,quarantine_directory):
    import os

    executor,state,capture,attempt,values=capture_fixture(tmp_path,monkeypatch,external_directory,quarantine_directory)
    raw=init_output(values)
    root=base64.b64encode(values[5])
    reader,writer=os.pipe()
    try:
        os.write(writer,raw[:raw.index(root)+3])
    finally:
        os.close(writer)
    try:
        with pytest.raises(ValueError):
            executor.capture_owned_stream(state,capture,attempt,reader,
                qualify_capture=lambda:capture,read_returncode=lambda:None,timeout=2)
    finally:
        os.close(reader)
    assert (quarantine_directory/executor.CAPTURE_REFUSED).is_file()
    assert all((quarantine_directory/f'quarantine-{n}.pgp.json').exists() for n in range(1,6))
    with pytest.raises(ValueError):
        executor.capture_output(state,capture,attempt,raw,returncode=0)
    assert not (quarantine_directory/executor.CAPTURE_COMPLETE).exists()


def test_capture_timeout_is_terminal(tmp_path,monkeypatch,external_directory,quarantine_directory):
    import os
    executor,state,capture,attempt,values=capture_fixture(tmp_path,monkeypatch,external_directory,quarantine_directory)
    reader,writer=os.pipe()
    try:
        with pytest.raises(ValueError):
            executor.capture_owned_stream(state,capture,attempt,reader,
                qualify_capture=lambda:capture,read_returncode=lambda:0,timeout=1)
    finally:
        os.close(reader)
        os.close(writer)
    assert (quarantine_directory/executor.CAPTURE_REFUSED).exists()
    with pytest.raises(ValueError):
        executor.capture_output(state,capture,attempt,init_output(values),returncode=0)
    assert not (quarantine_directory/executor.CAPTURE_COMPLETE).exists()
