"""Isolated POSIX GnuPG structural qualification, never OpenBao initialization."""
from __future__ import annotations

import subprocess
import tempfile
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_preinit_decision as preinit


def gpg(home,*args,raw=None):
    return subprocess.run(['/usr/bin/gpg','--no-options','--homedir',str(home),'--batch','--no-tty',*args],
        input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=30).stdout


def refused(callback):
    try:
        callback()
    except ValueError:
        return
    raise AssertionError('Unqualified ciphertext was accepted')


def main():
    with tempfile.TemporaryDirectory(prefix='kaori-encrypted-fixture-') as folder, \
         tempfile.TemporaryDirectory(prefix='kaori-external-fixture-',dir='/dev/shm') as external_folder:
        root=Path(folder)
        home=root/'test-only-keys'
        home.mkdir(mode=0o700)
        fingerprints=[]
        encrypted=[]
        try:
            for index in range(6):
                label=f'KAORI synthetic ciphertext holder {index}'
                gpg(home,'--pinentry-mode','loopback','--passphrase','','--quick-generate-key',label,'rsa2048','encr','0')
                lines=gpg(home,'--with-colons','--list-keys',label).decode('ascii').splitlines()
                fingerprint=next(line.split(':')[9] for line in lines if line.startswith('fpr:'))
                raw=gpg(home,'--trust-model','always','--encrypt','--recipient',fingerprint,
                    raw=f'Test-only dummy payload {index}'.encode())
                custody.inspect_ciphertext(raw,fingerprint)
                fingerprints.append(fingerprint)
                encrypted.append(raw)
            raw=encrypted[0]
            key=fingerprints[0]
            for value,recipient in ((raw,fingerprints[1]),(b'not ciphertext',key),(raw[:-1],key),
                                    (raw+b'plaintext',key),(raw+raw,key)):
                refused(lambda value=value,recipient=recipient:custody.inspect_ciphertext(value,recipient))
            binding=preinit.PreInitBinding('kaori-dev-fresh-vscode-'+'a'*16,'a'*64,'b'*40,
                'c'*64,'sha256:'+'d'*64,'e'*64,'sha256:'+'f'*64,'1'*64,'sha256:'+'2'*64,'3'*64)
            ready=admission.EscrowReadiness(binding,'4'*32,'5'*64,'6'*64,
                tuple(format(i+100,'064x') for i in range(5)),format(105,'064x'))
            # Synthetic dispatched record for this fixture only; actual signed
            # one-use claims are qualified separately by unit tests.
            record=public.canonical({'schema':'kaori.native_fresh_preinit.dispatch.v1',
                'request_sha256':'7'*64,'consumption_sha256':'8'*64,
                'escrow_readiness_sha256':sha256(public.canonical(asdict(ready))).hexdigest(),
                'initialization_mode':'native-encrypted-output','provider_initialization_authorized':True,
                **public.FLAGS})
            receipt=admission.DispatchReceipt(binding,'7'*64,record)
            parent=root/'fixture-portable'
            parent.mkdir(mode=0o700)
            state=parent/binding.project
            state.mkdir(mode=0o700)
            path=state/admission.DISPATCH
            path.touch(mode=0o600)
            path.write_bytes(record)
            external=Path(external_folder)
            target=custody.CustodyTarget(ready,external,tuple(fingerprints),custody.observe_directory(external))
            original_parent=admission.PARENT
            try:
                admission.PARENT=parent
                result=custody.preserve_ciphertext(state,receipt,target,tuple(encrypted),
                    qualify_target=lambda:target,qualify_dispatch=lambda:receipt)
                assert len(list(external.glob('*.pgp.json')))==6
                assert result.ciphertext_sha256==tuple(sha256(raw).hexdigest() for raw in encrypted)
                assert (state/custody.COMPLETE).is_file()
                refused(lambda:custody.preserve_ciphertext(state,receipt,target,tuple(encrypted),
                    qualify_target=lambda:target,qualify_dispatch=lambda:receipt))
            finally:
                admission.PARENT=original_parent
        finally:
            subprocess.run(['/usr/bin/gpgconf','--homedir',str(home),'--kill','all'],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=False)
    print('ENCRYPTED_CUSTODY_FIXTURE=PASS; 6 synthetic recipients; 5 framing negatives; replay refused')


if __name__=='__main__':
    main()
