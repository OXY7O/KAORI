"""POSIX external GPG adapter fixture: disposable synthetic keys, no provider."""
from __future__ import annotations

import subprocess
import tempfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_external_decrypt as decrypt
from tests.integrations.fresh_encrypted_custody_fixture_5636 import gpg, refused


def main():
    with tempfile.TemporaryDirectory(prefix='kaori-external-decrypt-fixture-') as folder:
        root=Path(folder)
        home=root/'recipient'
        home.mkdir(mode=0o700)
        claim=root/'protected-claims'
        claim.mkdir(mode=0o700)
        try:
            label='KAORI disposable decrypt fixture'
            gpg(home,'--pinentry-mode','loopback','--passphrase','','--quick-generate-key',label,'rsa2048','encr','0')
            lines=gpg(home,'--with-colons','--list-keys',label).decode('ascii').splitlines()
            fingerprint=next(line.split(':')[9] for line in lines if line.startswith('fpr:'))
            dummy=b'fixture-only-recovery-material'
            raw=gpg(home,'--trust-model','always','--encrypt','--recipient',fingerprint,raw=dummy)
            now=datetime.now(UTC)
            req=decrypt.DecryptRequest('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,2,(2,4,5),'d'*64,
                sha256(raw).hexdigest(),fingerprint,fingerprint,'e'*64,home,custody.observe_directory(home),
                claim,custody.observe_directory(claim),now,now+timedelta(seconds=90))
            seen=[]
            buffers=[]
            def sink(bound,material):
                assert bound==req and type(material) is bytearray and material==dummy
                buffers.append(material)
                result=decrypt.DecryptDelivery(bound.challenge_sha256,bound.sink_ref,bound.slot)
                seen.append(result)
                return result
            def qualify_delivery(_):
                return seen[-1]
            for bad in (replace(req,slot=1),replace(req,ciphertext_sha256='f'*64)):
                refused(lambda bad=bad:decrypt.decrypt_to_sink(bad,raw,clock=lambda:now,
                    qualify=lambda:bad,deliver=sink,qualify_delivery=qualify_delivery))
            result=decrypt.decrypt_to_sink(req,raw,clock=lambda:now,qualify=lambda:req,deliver=sink,
                qualify_delivery=qualify_delivery)
            assert result==seen[0] and len(seen)==1 and not any(buffers[0])
            refused(lambda:decrypt.decrypt_to_sink(req,raw,clock=lambda:now,qualify=lambda:req,
                deliver=sink,qualify_delivery=qualify_delivery))
            assert len(seen)==1
            wrong=replace(req,slot=4,challenge_sha256='f'*64,primary_fingerprint='A'*40,sink_ref='1'*64)
            refused(lambda:decrypt.decrypt_to_sink(wrong,raw,clock=lambda:now,qualify=lambda:wrong,
                deliver=sink,qualify_delivery=qualify_delivery))
            assert len(seen)==1 and (claim/f'fresh-decrypt-{req.session_nonce}-4.claim').is_file()
            assert not (claim/f'fresh-decrypt-{req.session_nonce}-4.claim.delivered').exists()
            assert all(dummy not in item.read_bytes() for item in claim.iterdir())
        finally:
            subprocess.run(['/usr/bin/gpgconf','--homedir',str(home),'--kill','all'],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=False)
    print('EXTERNAL_DECRYPT_FIXTURE=PASS; isolated synthetic material; exact recipient; no replay; no provider')


if __name__=='__main__':
    main()
