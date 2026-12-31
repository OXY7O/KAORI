"""Actual cross-process public AF_UNIX with synthetic enrolled identities."""
import multiprocessing
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_init_control as control
from tests.unit.test_fresh_encrypted_custody_5636 import context
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory


@pytest.mark.parametrize('fault',['none','wrong-signer','accepted-tamper','late-ack'])
def test_real_process_control_only_delivers_signed_exact_public_request(tmp_path,monkeypatch,external_directory,fault):
    custody,_,state,target,_=context(tmp_path,monkeypatch,external_directory)
    client=Ed25519PrivateKey.generate()
    server=Ed25519PrivateKey.generate()
    foreign=Ed25519PrivateKey.generate()
    mp=multiprocessing.get_context('fork')
    parent,child=mp.Pipe()
    now=datetime.now(UTC)
    def worker():
        parent.close()
        try:
            binding=child.recv()
            expired=[False]
            real_send=control.native._send_frame
            def send(conn,value,limit):
                real_send(conn,value,limit)
                if fault=='late-ack' and b'"action":"accepted"' in value:
                    expired[0]=True
            control.native._send_frame=send
            def sign(raw):
                if fault=='accepted-tamper' and b'"action":"accepted"' in raw:
                    (binding.control.directory/control.ACCEPTED).write_bytes(b'foreign')
                return server.sign(raw)
            with control.ControlServer(state,binding,clock=lambda:binding.expires if expired[0] else now,qualify=lambda:binding,sign=sign) as service:
                child.send('ready')
                service.serve(lambda:child.send('job'))
        except BaseException:
            child.send('refused')
        finally:
            child.close()
    with TemporaryDirectory(prefix='kaori-init-control-',dir='/dev/shm') as folder:
        path=Path(folder)
        selected=replace(target,directory=path,directory_identity=custody.observe_directory(path))
        process=mp.Process(target=worker,daemon=True)
        process.start()
        child.close()
        try:
            binding=control.ControlBinding('capture-owner','a'*64,'b'*64,'c'*64,'d'*32,selected,
                owner.observe_process(os.getpid()),owner.observe_process(process.pid),
                client.public_key().public_bytes_raw().hex(),server.public_key().public_bytes_raw().hex(),'e'*64,now,now+timedelta(seconds=30))
            parent.send(binding)
            assert parent.poll(4) and parent.recv()=='ready'
            if fault=='wrong-signer':
                with pytest.raises(ValueError):
                    control.request_control(state,binding,clock=lambda:now,qualify=lambda:binding,sign=foreign.sign)
                assert parent.poll(4) and parent.recv()=='refused'
                assert not (path/control.ACCEPTED).exists()
            elif fault in {'accepted-tamper','late-ack'}:
                try:
                    control.request_control(state,binding,clock=lambda:now,qualify=lambda:binding,sign=client.sign)
                except ValueError:
                    pass
                assert parent.poll(4) and parent.recv()=='refused'
                assert (path/control.REFUSED).is_file()
                if fault=='accepted-tamper':
                    assert not (path/control.COMMITTED).exists()
            else:
                result=control.request_control(state,binding,clock=lambda:now,qualify=lambda:binding,sign=client.sign)
                assert len(result)==64
                assert parent.poll(4) and parent.recv()=='job'
                assert (path/control.ACCEPTED).exists()
        finally:
            process.join(5)
            if process.is_alive():
                process.terminate()
                process.join(2)
            parent.close()
