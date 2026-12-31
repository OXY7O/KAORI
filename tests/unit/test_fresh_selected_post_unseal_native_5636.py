"""Selected native post-unseal commands require exact durable prefix and phase."""
from dataclasses import asdict
from hashlib import sha256

import pytest

from scripts.devcontainer import fresh_native_custody_public as public
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_native_root_sink_5636 import context


@pytest.mark.parametrize('fault',['none','missing-launch','foreign-phase','tampered-acceptance','refusal'])
def test_selected_native_startup_scope_requires_exact_root_prefix(tmp_path,monkeypatch,external_directory,fault):
    from scripts.devcontainer import fresh_selected_post_unseal_native as selected

    root,protected,peer,scope,state=context(tmp_path,monkeypatch,external_directory)
    protected.stage(peer,bytearray(b'fixture-only-token'))
    protected.accept()
    digest=sha256(public.canonical(asdict(scope))).hexdigest()
    def write(name,value):
        path=state/name
        path.touch(mode=0o600)
        path.write_bytes(value)
    if fault!='missing-launch':
        write(root.LAUNCH,root.launcher_wire(scope))
    phase='startup-schema'
    write('fresh-post-unseal.pending.json',public.canonical({'schema':'kaori.post_unseal.attempt.v1',
        'scope_sha256':digest,'phase':'root-retirement' if fault=='foreign-phase' else phase,**public.FLAGS}))
    if fault=='tampered-acceptance':
        (state/root.ACCEPTED).write_bytes(b'foreign')
    if fault=='refusal':
        write(root.REFUSED,root.refusal_wire(scope))
    wire=public.canonical(asdict(scope))
    if fault=='none':
        assert selected.read_scope(wire)==scope
        proof=selected.qualify_phase(state,scope,phase)
        assert proof.cluster_id==scope.cluster_id and proof.phase==phase
    else:
        with pytest.raises(ValueError):
            selected.qualify_phase(state,scope,phase)


@pytest.mark.parametrize('fault',['none','wrong-stage','missing-recovery-proof','changed-previous','stopped-unverified'])
def test_selected_retirement_requires_ordered_native_recovery_prefix(tmp_path,monkeypatch,external_directory,fault):
    from scripts.devcontainer import fresh_credential_announcement as mailbox
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native
    from scripts.devcontainer import fresh_post_unseal_lifecycle as lifecycle
    from scripts.devcontainer import fresh_selected_post_unseal_native as selected

    root,protected,peer,scope,state=context(tmp_path,monkeypatch,external_directory)
    protected.stage(peer,bytearray(b'fixture-only-token'))
    protected.accept()
    digest=sha256(public.canonical(asdict(scope))).hexdigest()
    def write(name,raw):
        path=state/name
        path.touch(mode=0o600)
        path.write_bytes(raw)
    write(root.LAUNCH,root.launcher_wire(scope))
    prefix=protected.prefix()
    exchange=tmp_path/'announcements'
    exchange.mkdir(mode=0o700)
    monkeypatch.setattr(consumer,'PARENT',state.parent)
    mailbox.authorize_encrypted_prefix(exchange,prefix,qualify=protected.prefix)
    def announce(request):
        mailbox.announce(exchange,request,prefix=prefix,qualify_prefix=protected.prefix)
        mailbox.mark_delivered(exchange,request,prefix=prefix,qualify_prefix=protected.prefix)
    channel=consumer.NativeCredentialConsumer(exchange,prefix.project,prefix.source,prefix.session_nonce,None,
        preinit_binding=scope.unseal.binding,state=state,verify_server=lambda *_:None,
        qualify=lambda *_:None,announce=announce,confirm_done=lambda _,attempt:attempt,
        encrypted_prefix=prefix,qualify_prefix=protected.prefix,announcement_directory=exchange)
    monkeypatch.setattr(native,'native_input',lambda *_args,**_kwargs:bytearray(b'P'*32))
    monkeypatch.setattr(consumer.subprocess,'run',lambda *_args,**_kwargs:type('Result',(),{'returncode':0})())
    channel.administrator()
    channel.enroll_recovery(bytearray(b'fixture-only-token'))
    channel.prove_recovery('pre-retirement-proof')
    for phase in lifecycle.PHASES[:4]:
        attempt=selected._attempt(digest,phase)
        value=lifecycle.StageReceipt(scope.cluster_id,phase,sha256(phase.encode()).hexdigest())
        write(f'fresh-post-unseal-{phase}.verified',public.canonical({'schema':'kaori.post_unseal.verified.v1',
            'attempt_sha256':sha256(attempt).hexdigest(),'receipt':asdict(value),**public.FLAGS}))
    write(lifecycle.PENDING,selected._attempt(digest,'startup-schema' if fault=='wrong-stage' else 'root-retirement'))
    if fault=='missing-recovery-proof':
        (state/'fresh-credential-consumer-pre-retirement-proof.verified').unlink()
    elif fault=='changed-previous':
        (state/'fresh-post-unseal-recovery-enrollment.verified').write_bytes(b'foreign')
    calls=[]
    def run(args,**kwargs):
        assert args[2:6]==['native-selected-post-unseal-step',scope.unseal.binding.project,'root-retirement',scope.cluster_id]
        assert b'fixture-only-token' not in ' '.join(args).encode()
        assert kwargs['input']==bytearray(b'fixture-only-token\n') and kwargs['pass_fds']==(7,8,9)
        calls.append(1)
        return type('Result',(),{'returncode':0})()
    monkeypatch.setattr(selected.subprocess,'run',run)
    expected=lifecycle.StageReceipt(scope.cluster_id,'root-retirement','b'*64)
    driver=selected.SelectedRootCommand(protected,qualify_stopped=lambda _:None if fault=='stopped-unverified' else expected)
    if fault=='none':
        assert driver.retire_root(scope,bytearray(b'fixture-only-token'))==expected
        assert calls==[1]
    else:
        with pytest.raises(ValueError):
            driver.retire_root(scope,bytearray(b'fixture-only-token'))
        assert calls==([1] if fault=='stopped-unverified' else [])
