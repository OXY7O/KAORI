"""Nonsecret actual-daemon qualification; no OpenBao, network, credentials or claims."""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import native_five_key_daemon_exec_transport as transport

IMAGE = os.environ.get('KAORI_NATIVE_EXEC_FIXTURE_IMAGE', '')
ROOT = Path(__file__).resolve().parents[2]
LABEL = 'org.kaori.nonsecret-private-exec-fixture'
VALUE = b'synthetic-transport-only'
SERVER = """
import os, socket, sys, time
from datetime import datetime, UTC
from scripts.devcontainer import fresh_installer_native_input as n
from scripts.devcontainer import native_five_key_daemon_exec_transport as t
assert os.getuid() == 1000
pin = bytes.fromhex(sys.argv[1])
req = n.FiveKeyInputRequest('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'custodian-share',1,1,'e'*64,'f'*64,'c'*64)
t.FOLDER.mkdir(mode=0o700)
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
    s.bind(str(t.SOCKET)); t.SOCKET.chmod(0o600); s.listen(1); s.settimeout(12)
    conn,_=s.accept()
    with conn:
        conn.settimeout(8)
        try:
            value=t.receive_input(conn,req,require_current=lambda:None,verify_server=lambda r,p:n.verify_server_proof(p,pin,r,datetime.now(UTC)))
        except ValueError:
            if sys.argv[2]=='wrong-proof': sys.exit(0)
            raise
        assert sys.argv[2]=='valid' and value==b'synthetic-transport-only'
        value[:]=b'\\0'*len(value)
        time.sleep(1)
"""


def fixture(mode):
    nonce = secrets.token_hex(32)
    name = 'kaori-private-exec-fixture-' + nonce[:12]
    key = Ed25519PrivateKey.generate()
    pin = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    command = ['/usr/bin/env', 'python', '-B', '-c', SERVER, pin.hex(), mode]
    # For the foreign PID test, an otherwise identical listener is not PID 1.
    if mode == 'wrong-pid':
        command = ['/usr/bin/env', 'python', '-B', '-c',
                   'import subprocess,sys; subprocess.run(sys.argv[1:],timeout=18)', *command]
    cid = subprocess.check_output([
        'docker', 'run', '--rm', '--detach', '--name', name, '--label', LABEL + '=' + nonce,
        '--network', 'none', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
        '--log-driver', 'none', '--user', '1000:1000',
        '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=16m,uid=1000,gid=1000',
        '--mount', 'type=bind,source='+str(ROOT)+',target=/workspace/kaori,readonly',
        '--workdir', '/workspace/kaori', '--entrypoint', command[0], IMAGE, *command[1:],
    ], text=True, timeout=20).strip()
    assert len(cid) == 64

    def current():
        row = json.loads(subprocess.check_output([
            'docker', 'inspect', '--type', 'container', '--format',
            '{"Id":{{json .Id}},"Image":{{json .Image}},"Running":{{json .State.Running}},'
            '"Name":{{json .Name}},"Labels":{{json .Config.Labels}},"User":{{json .Config.User}},'
            '"Readonly":{{json .HostConfig.ReadonlyRootfs}},"Network":{{json .HostConfig.NetworkMode}}}',
            cid,
        ], text=True, timeout=10))
        assert row['Id'] == cid and row['Image'] == IMAGE and row['Running'] is True
        assert row['Name'] == '/' + name and row['Labels'][LABEL] == nonce
        assert row['User'] == '1000:1000' and row['Readonly'] is True and row['Network'] == 'none'

    # Wait only for the nonsecret fixture's fixed socket existence.
    for _ in range(30):
        current()
        if subprocess.run(['docker','exec',cid,'test','-S',str(transport.SOCKET)],
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=4).returncode==0:
            break
        time.sleep(.15)
    else:
        raise AssertionError('fixture socket not ready')

    current()
    context = subprocess.check_output(['docker', 'context', 'show'], text=True, timeout=5).strip()
    request = native.FiveKeyInputRequest(
        'kaori-dev-fresh-vscode-'+'a'*16, 'b'*40, 'c'*32, 'd'*32,
        'custodian-share', 1, 1, 'e'*64, 'f'*64, 'c'*64,
    )
    peer = transport.DirectDaemonPeer(cid, IMAGE, nonce, request.lifecycle_ref)
    channel = transport.DirectDaemonExecInput(context=context, peer=peer, current=current,
                                               deadline=time.monotonic()+15)
    calls = []
    def qualify(actual, offered):
        assert actual == peer and offered == request
        current()
    def collect(offered):
        assert offered == request
        calls.append('collect')
        return bytearray(VALUE)
    def authenticate(offered):
        payload = native.server_proof_payload(offered, datetime.now(UTC))
        return native.public.canonical(dict(
            payload=payload, signature=key.sign(native.public.canonical(payload)).hex()
        )) if mode == 'valid' else b'wrong-proof'
    try:
        channel.serve(request, qualify, collect, authenticate=authenticate)
    except ValueError:
        assert mode != 'valid' and calls == []
    else:
        assert mode == 'valid' and calls == ['collect']
    # Auto-remove is asynchronous; wait for the exact disposable container only.
    for _ in range(60):
        names = subprocess.check_output(['docker','ps','-a','--no-trunc','-q','--filter','id='+cid],text=True,timeout=5)
        if not names.strip():
            print(mode + '=PASS; exact disposable fixture retired',flush=True)
            return
        time.sleep(.25)
    raise AssertionError('fixture retirement not confirmed')


if __name__ == '__main__':
    assert re.fullmatch(r'sha256:[a-f0-9]{64}', IMAGE), 'Exact preinstalled fixture image required'
    for mode in ('valid','wrong-proof','wrong-pid'):
        fixture(mode)
