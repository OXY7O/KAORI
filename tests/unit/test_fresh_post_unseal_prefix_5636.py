"""Encrypted bootstrap supplies an actual public prefix, never five fake share acknowledgements."""
from dataclasses import replace

import pytest

from scripts.devcontainer import fresh_credential_announcement as mailbox
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_native_root_sink_5636 import context


def test_post_unseal_consumer_and_mailbox_start_at_admin(tmp_path,monkeypatch,external_directory):
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native

    root,protected,peer,scope,state=context(tmp_path,monkeypatch,external_directory)
    protected.stage(peer,bytearray(b'dummy-root'))
    exchange=tmp_path/'announcements'
    exchange.mkdir(mode=0o700)
    monkeypatch.setattr(consumer,'PARENT',state.parent)
    result=root.RootCompletion(scope.cluster_id,'7'*64,'8'*64,'9'*64,'a'*64,'b'*64,'c'*64)
    def perform(_scope,_material):
        prefix=protected.prefix()
        def qualify():
            return protected.prefix()
        mailbox.authorize_encrypted_prefix(exchange,prefix,qualify=qualify)
        def announce(request):
            mailbox.announce(exchange,request,prefix=prefix,qualify_prefix=qualify)
            mailbox.mark_delivered(exchange,request,prefix=prefix,qualify_prefix=qualify)
        channel=consumer.NativeCredentialConsumer(exchange,prefix.project,prefix.source,prefix.session_nonce,None,
            preinit_binding=scope.unseal.binding,state=state,verify_server=lambda *_:None,
            qualify=lambda *_:None,announce=announce,confirm_done=lambda _,attempt:attempt,
            encrypted_prefix=prefix,qualify_prefix=qualify,announcement_directory=exchange)
        assert channel._cluster==scope.cluster_id
        assert channel._sequence.index==5
        monkeypatch.setattr(native,'native_input',lambda *_args,**_kwargs:bytearray(b'dummy-password'))
        monkeypatch.setattr(consumer.subprocess,'run',lambda *_args,**_kwargs:type('Result',(),{'returncode':0})())
        channel.administrator()
        assert (exchange/'credential-06.delivered.json').is_file()
        assert all(not (exchange/f'credential-{n:02d}.delivered.json').exists() for n in range(1,6))
        # The independently verified prefix, not a fake transport delivery,
        # authorizes the first protected post-unseal credential request.
        foreign=replace(prefix,session_nonce='0'*32)
        with pytest.raises(ValueError):
            mailbox.read_next(exchange,project=foreign.project,source=foreign.source,session_nonce=foreign.session_nonce,
                index=6,prefix=foreign,qualify_prefix=lambda:foreign)
        return result
    assert protected.consume(perform=perform,qualify_completion=lambda _:result)==result


def test_selected_root_lifecycle_orders_retirement_between_distinct_proofs(tmp_path,monkeypatch,external_directory):
    from hashlib import sha256

    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native
    from scripts.devcontainer import fresh_post_unseal_lifecycle as lifecycle

    root,protected,peer,scope,state=context(tmp_path,monkeypatch,external_directory)
    protected.stage(peer,bytearray(b'dummy-root'))
    exchange=tmp_path/'announcements'
    exchange.mkdir(mode=0o700)
    monkeypatch.setattr(consumer,'PARENT',state.parent)
    order=[]
    receipts={}
    delayed=[]
    def stage(phase):
        order.append(phase)
        value=lifecycle.StageReceipt(scope.cluster_id,phase,sha256(phase.encode()).hexdigest())
        receipts[phase]=value
        return value
    def schema(bound,value):
        assert bound==scope and value==b'dummy-root'
        return stage('startup-schema')
    def retire(bound,value):
        assert bound==scope and value==b'dummy-root'
        return stage('root-retirement')
    def run(command,**_):
        if 'native-admin-bootstrap' in command:
            stage('administrator')
        elif 'enroll-installer-stdin' in command:
            stage('recovery-enrollment')
        elif 'verify-install-recovery-stdin' in command:
            if 'root-retirement' in order:
                assert delayed and delayed[0].is_set()
                assert mailbox.verify_encrypted_delivery_records(exchange,protected.prefix())
            stage('post-retirement-proof' if 'root-retirement' in order else 'pre-retirement-proof')
        return type('Result',(),{'returncode':0})()
    monkeypatch.setattr(consumer.subprocess,'run',run)
    monkeypatch.setattr(native,'native_input',lambda *_args,**_kwargs:bytearray(b'P'*32))
    def build(prefix):
        def qualify():
            return protected.prefix()
        mailbox.authorize_encrypted_prefix(exchange,prefix,qualify=qualify)
        def announce(request):
            mailbox.announce(exchange,request,prefix=prefix,qualify_prefix=qualify)
            if request.sequence==15:
                import time
                from threading import Event, Thread
                event=Event()
                delayed.append(event)
                def delayed_mark():
                    time.sleep(0.12)
                    assert 'post-retirement-proof' not in order
                    event.set()
                    mailbox.mark_delivered(exchange,request,prefix=prefix,qualify_prefix=qualify)
                Thread(target=delayed_mark,daemon=True).start()
            else:
                mailbox.mark_delivered(exchange,request,prefix=prefix,qualify_prefix=qualify)
        return consumer.NativeCredentialConsumer(exchange,prefix.project,prefix.source,prefix.session_nonce,None,
            preinit_binding=scope.unseal.binding,state=state,verify_server=lambda *_:None,
            qualify=lambda *_:None,announce=announce,confirm_done=lambda _,attempt:attempt,
            encrypted_prefix=prefix,qualify_prefix=qualify,announcement_directory=exchange)
    expected=lifecycle.completion(scope,tuple(lifecycle.StageReceipt(scope.cluster_id,phase,sha256(phase.encode()).hexdigest())
        for phase in lifecycle.PHASES))
    assert protected.consume(perform=lambda bound,material:lifecycle.perform_root_lifecycle(protected,bound,material,
        build_consumer=build,provision_schema=schema,retire_root=retire,qualify_stage=lambda phase:receipts.get(phase)),
        qualify_completion=lambda _:expected)==expected
    assert order==list(lifecycle.PHASES)
    assert len(list(exchange.glob('*.delivered.json')))==10


def test_current_receipt_changed_after_wait_refuses_native_command(tmp_path,monkeypatch,external_directory):
    from scripts.devcontainer import fresh_installer_consumer as consumer
    from scripts.devcontainer import fresh_installer_native_input as native

    root,protected,peer,scope,state=context(tmp_path,monkeypatch,external_directory)
    protected.stage(peer,bytearray(b'dummy-root'))
    exchange=tmp_path/'announcements'
    exchange.mkdir(mode=0o700)
    monkeypatch.setattr(consumer,'PARENT',state.parent)
    monkeypatch.setattr(native,'native_input',lambda *_args,**_kwargs:bytearray(b'dummy-password'))
    commands=[]
    monkeypatch.setattr(consumer.subprocess,'run',lambda *_args,**_kwargs:commands.append(1))
    original=mailbox.wait_encrypted_delivery
    def after_read(*args,**kwargs):
        raw=original(*args,**kwargs)
        (exchange/'credential-06.delivered.json').write_bytes(b'foreign')
        return raw
    monkeypatch.setattr(mailbox,'wait_encrypted_delivery',after_read)
    def perform(_scope,_material):
        prefix=protected.prefix()
        mailbox.authorize_encrypted_prefix(exchange,prefix,qualify=protected.prefix)
        def announce(request):
            mailbox.announce(exchange,request,prefix=prefix,qualify_prefix=protected.prefix)
            mailbox.mark_delivered(exchange,request,prefix=prefix,qualify_prefix=protected.prefix)
        channel=consumer.NativeCredentialConsumer(exchange,prefix.project,prefix.source,prefix.session_nonce,None,
            preinit_binding=scope.unseal.binding,state=state,verify_server=lambda *_:None,
            qualify=lambda *_:None,announce=announce,confirm_done=lambda _,attempt:attempt,
            encrypted_prefix=prefix,qualify_prefix=protected.prefix,announcement_directory=exchange)
        channel.administrator()
    with pytest.raises(ValueError):
        protected.consume(perform=perform,qualify_completion=lambda _:None)
    assert not commands and protected._material is None and (state/root.PENDING).exists()
