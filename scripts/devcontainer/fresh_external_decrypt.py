"""Recipient-side POSIX GnuPG decrypt adapter, not an installer entrypoint.

Run only in independently authenticated recipient custody with an existing
qualified private key and protected native sink. No key import/export,
passphrase input, terminal fallback, persistent plaintext or provider call.
The independently admitted controller must supply the exact request and sink.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public

MAX_MATERIAL=1024
WINDOW=timedelta(seconds=90)


def _deny():
    return ValueError('External recipient decrypt not qualified; preserve credential custody and native target')


@dataclass(frozen=True,slots=True)
class DecryptRequest:
    project: str
    source: str
    session_nonce: str
    slot: int
    quorum: tuple[int,...]
    challenge_sha256: str
    ciphertext_sha256: str
    encryption_fingerprint: str
    primary_fingerprint: str
    sink_ref: str
    key_home: Path
    key_identity: custody.DirectoryIdentity
    claim_directory: Path
    claim_identity: custody.DirectoryIdentity
    issued: datetime
    expires: datetime


@dataclass(frozen=True,slots=True)
class DecryptDelivery:
    challenge_sha256: str
    sink_ref: str
    slot: int


def _request(req,raw,now):
    if (
        type(req) is not DecryptRequest or type(raw) is not bytes or not 0<len(raw)<=custody.MAX_PACKET
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}',req.project)
        or not re.fullmatch(r'[a-f0-9]{40}',req.source) or not re.fullmatch(r'[a-f0-9]{32}',req.session_nonce)
        or type(req.quorum) is not tuple or len(req.quorum)!=3 or len(set(req.quorum))!=3
        or any(type(slot) is not int or not 1<=slot<=5 for slot in req.quorum)
        or type(req.slot) is not int or req.slot not in (*req.quorum,6)
        or any(not re.fullmatch(r'[a-f0-9]{64}',x) for x in (req.challenge_sha256,req.ciphertext_sha256,req.sink_ref))
        or any(not re.fullmatch(r'[A-F0-9]{40}',x) for x in (req.encryption_fingerprint,req.primary_fingerprint))
        or sha256(raw).hexdigest()!=req.ciphertext_sha256
        or type(now) is not datetime or now.utcoffset()!=timedelta(0)
        or type(req.issued) is not datetime or req.issued.utcoffset()!=timedelta(0)
        or req.expires!=req.issued+WINDOW or not req.issued<=now<req.expires
        or not isinstance(req.key_home,Path) or not isinstance(req.claim_directory,Path)
        or req.key_home==req.claim_directory or req.key_home in req.claim_directory.parents or req.claim_directory in req.key_home.parents
        or type(req.key_identity) is not custody.DirectoryIdentity or type(req.claim_identity) is not custody.DirectoryIdentity
        or (req.key_identity.device,req.key_identity.inode)==(req.claim_identity.device,req.claim_identity.inode)
    ):
        raise _deny()


def _status(raw,req):
    if len(raw)>8192:
        raise _deny()
    statuses=[line.removeprefix('[GNUPG:] ').split() for line in raw.decode('utf-8',errors='strict').splitlines()
              if line.startswith('[GNUPG:] ')]
    names=[value[0] for value in statuses if value]
    keys=[value for value in statuses if value and value[0]=='DECRYPTION_KEY']
    if (
        len(keys)!=1 or len(keys[0])!=4 or keys[0][1:3]!=[req.encryption_fingerprint,req.primary_fingerprint]
        or any(names.count(name)!=1 for name in ('BEGIN_DECRYPTION','DECRYPTION_OKAY','GOODMDC','END_DECRYPTION'))
        or any(name in names for name in ('DECRYPTION_FAILED','BADMDC','ERROR','FAILURE','NODATA','NO_SECKEY','BAD_PASSPHRASE'))
    ):
        raise _deny()


def _decrypt(req,raw):
    # GnuPG writes directly to anonymous memory-backed file descriptor.
    # No plaintext output appears in stdout of the installer or command args.
    fd=os.memfd_create('kaori-recipient-material',os.MFD_CLOEXEC)
    value=None
    try:
        result=subprocess.run(['/usr/bin/gpg','--no-options','--homedir',str(req.key_home),'--batch','--no-tty',
            '--pinentry-mode','error','--no-auto-key-retrieve','--no-auto-key-import','--no-auto-key-locate',
            '--no-auto-check-trustdb','--max-output',str(MAX_MATERIAL),'--status-fd','2','--decrypt'],
            input=raw,stdout=fd,stderr=subprocess.PIPE,env={'HOME':str(req.key_home),'PATH':'/usr/bin:/bin',
                'LANG':'C','LC_ALL':'C'},timeout=20,check=False)
        if result.returncode!=0:
            raise _deny()
        _status(result.stderr,req)
        size=os.fstat(fd).st_size
        if not 0<size<=MAX_MATERIAL:
            raise _deny()
        os.lseek(fd,0,os.SEEK_SET)
        value=bytearray(size)
        with os.fdopen(os.dup(fd),'rb',buffering=0) as reader:
            if reader.readinto(value)!=size or reader.read(1):
                raise _deny()
        result_value=value
        value=None
        return result_value
    finally:
        if value is not None:
            value[:]=b'\0'*len(value)
        os.ftruncate(fd,0)
        os.close(fd)


def decrypt_to_sink(req,raw,*,clock,qualify,deliver,qualify_delivery):
    """One independent recipient -> one qualified native sink; never return material."""
    value=None
    try:
        def current():
            _request(req,raw,clock())
            if (
                qualify()!=req or custody.observe_directory(req.key_home)!=req.key_identity
                or custody.observe_directory(req.claim_directory)!=req.claim_identity
            ):
                raise _deny()
            _request(req,raw,clock())

        current()
        custody.inspect_ciphertext(raw,req.encryption_fingerprint)
        name=f'fresh-decrypt-{req.session_nonce}-{req.slot}.claim'
        provisional=name+'.delivery-pending'
        finish=name+'.delivered'
        marker=public.canonical({'schema':'kaori.external_decrypt.claim.v1','project':req.project,'source':req.source,
            'session_nonce':req.session_nonce,'slot':req.slot,'quorum':req.quorum,'challenge_sha256':req.challenge_sha256,
            'ciphertext_sha256':req.ciphertext_sha256,'encryption_fingerprint':req.encryption_fingerprint,
            'primary_fingerprint':req.primary_fingerprint,'sink_ref':req.sink_ref,
            'issued_at':req.issued.isoformat(),'expires_at':req.expires.isoformat(),
            'key_identity':asdict(req.key_identity),'claim_identity':asdict(req.claim_identity),**public.FLAGS})
        with delivery._locked(req.claim_directory) as fd:
            info=os.fstat(fd)
            if (info.st_dev,info.st_ino)!=(req.claim_identity.device,req.claim_identity.inode):
                raise _deny()
            current()
            delivery._create(fd,name,marker)
            current()
            value=_decrypt(req,raw)
            current()
            if delivery._read(fd,name)!=marker:
                raise _deny()
            expected=DecryptDelivery(req.challenge_sha256,req.sink_ref,req.slot)
            current()
            if delivery._read(fd,name)!=marker:
                raise _deny()
            _request(req,raw,clock())
            if deliver(req,value)!=expected or qualify_delivery(req)!=expected:
                raise _deny()
            current()
            if delivery._read(fd,name)!=marker:
                raise _deny()
            prepared=public.canonical({'schema':'kaori.external_decrypt.delivery_pending.v1',
                'claim_sha256':sha256(marker).hexdigest(),'delivery':asdict(expected),**public.FLAGS})
            delivery._create(fd,provisional,prepared)
            # A delivered marker is a commit, not a provisional transport response.
            # Every fallible external qualification must precede that commit.
            current()
            if qualify_delivery(req)!=expected:
                raise _deny()
            current()
            if delivery._read(fd,provisional)!=prepared or delivery._read(fd,name)!=marker:
                raise _deny()
            _request(req,raw,clock())
            receipt=public.canonical({'schema':'kaori.external_decrypt.delivered.v2',
                'claim_sha256':sha256(marker).hexdigest(),'pending_sha256':sha256(prepared).hexdigest(),
                'delivery':asdict(expected),**public.FLAGS})
            delivery._create(fd,finish,receipt)
            return expected
    except Exception:
        raise _deny() from None
    finally:
        if type(value) is bytearray:
            value[:]=b'\0'*len(value)
