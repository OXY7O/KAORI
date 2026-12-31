"""Preserve only native encrypted initialization output outside KAORI state.

This is a source-only custody boundary, not an initializer or decryption
service. Independent native dispatch and external recipient enrollment/readback
must be supplied by the eventual controller. OpenPGP packet inspection is only
a structural check; it is never proof of successful recipient decryption.
"""
from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public

PENDING = 'fresh-encrypted-custody.pending.json'
COMPLETE = 'fresh-encrypted-custody.complete.json'
MAX_PACKET = 2048


def _deny():
    return ValueError('Native encrypted custody not qualified; preserve provider and external custody without retry')


@dataclass(frozen=True, slots=True)
class DirectoryIdentity:
    device: int
    inode: int
    mount_id: str
    mount_root: str
    mountpoint: str
    namespace_device: int
    namespace_inode: int


@dataclass(frozen=True, slots=True)
class CustodyTarget:
    readiness: admission.EscrowReadiness
    directory: Path
    recipient_fingerprints: tuple[str, ...]
    directory_identity: DirectoryIdentity


@dataclass(frozen=True, slots=True)
class CustodyReceipt:
    dispatch_sha256: str
    ciphertext_sha256: tuple[str, ...]


def _mount_path(value):
    return Path(re.sub(r'\\([0-7]{3})',lambda match:chr(int(match[1],8)),value))


def _mounts():
    rows=[]
    for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines():
        fields=line.split()
        if len(fields)<10 or '-' not in fields:
            raise _deny()
        rows.append((fields[0],fields[2],_mount_path(fields[3]),_mount_path(fields[4])))
    return rows


def observe_directory(directory):
    """Bind a directory to its opened filesystem/mount namespace, not a path alias."""
    try:
        with os.fdopen(os.open('/proc/self/ns/mnt',os.O_RDONLY),'rb') as namespace:
            ns=os.fstat(namespace.fileno())
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            delivery._same_directory(directory,fd)
            info=os.fstat(fd)
            mounts=_mounts()
            covered=[row for row in mounts if row[3]==directory or row[3] in directory.parents]
            depth=max(len(row[3].parts) for row in covered)
            selected=[row for row in covered if len(row[3].parts)==depth]
            if len(selected)!=1 or any(directory in row[3].parents for row in mounts):
                raise _deny()
            mount_id,device,root,mountpoint=selected[0]
            if device!=f'{os.major(info.st_dev)}:{os.minor(info.st_dev)}':
                raise _deny()
            return DirectoryIdentity(info.st_dev,info.st_ino,mount_id,str(root),str(mountpoint),ns.st_dev,ns.st_ino)
        finally:
            os.close(fd)
    except Exception:
        raise _deny() from None


def _external_current(state,target,fd=None):
    identity=observe_directory(target.directory)
    parent=admission.PARENT
    parent_device=os.stat(parent).st_dev
    state_device=os.stat(state).st_dev
    device=f'{os.major(identity.device)}:{os.minor(identity.device)}'
    owned_mounts={row[1] for row in _mounts() if row[3]==parent or parent in row[3].parents}
    if (
        identity!=target.directory_identity or identity.device in {parent_device,state_device}
        or device in owned_mounts
    ):
        raise _deny()
    if fd is not None:
        info=os.fstat(fd)
        if (info.st_dev,info.st_ino)!=(identity.device,identity.inode):
            raise _deny()
        delivery._same_directory(target.directory,fd)
    return identity


@contextmanager
def _locked_external(state,target):
    # Read and compare identity before flock to prevent recursive alias locks.
    _external_current(state,target)
    fd=os.open(target.directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        _external_current(state,target,fd)
        fcntl.flock(fd,fcntl.LOCK_EX)
        _external_current(state,target,fd)
        yield fd
        _external_current(state,target,fd)
    finally:
        os.close(fd)


def inspect_ciphertext(raw, fingerprint):
    """Read packet framing in an empty GnuPG home, without decrypting or importing keys."""
    if (
        type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET
        or not re.fullmatch(r'[0-9A-F]{40}', fingerprint)
    ):
        raise _deny()
    try:
        with tempfile.TemporaryDirectory(prefix='kaori-pgp-inspect-') as home:
            result = subprocess.run(
                ['/usr/bin/gpg','--no-options','--homedir',home,'--batch','--no-tty',
                 '--list-only','--list-packets'],
                input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                timeout=10,check=False,
            )
        if result.returncode != 0 or len(result.stdout) > 8192:
            raise _deny()
        lines = result.stdout.decode('ascii').splitlines()
        headers = [re.fullmatch(r'# off=(\d+) ctb=[a-f0-9]+ tag=(\d+) hlen=(\d+) plen=(\d+)(?: new-ctb)?',line)
                   for line in lines if line.startswith('# off=')]
        if len(headers)!=2 or any(item is None for item in headers):
            raise _deny()
        first,second = (tuple(map(int,item.groups())) for item in headers)
        if (
            first[0]!=0 or first[1]!=1 or second[1] not in (18,20)
            or first[2]+first[3]!=second[0] or sum((second[0],second[2],second[3]))!=len(raw)
            or not any(re.fullmatch(r':pubkey enc packet: version 3, algo \d+, keyid '+fingerprint[-16:],line)
                       for line in lines)
        ):
            raise _deny()
    except Exception:
        raise _deny() from None


def preserve_ciphertext(state, receipt, target, encrypted, *, qualify_target, qualify_dispatch):
    """Create six separately readable ciphertext files and public digest-only receipt.

    No ciphertext enters canonical KAORI state. A partial write is permanently
    held for qualified external recovery; there is no automatic replay.
    """
    try:
        if (
            type(receipt) is not admission.DispatchReceipt or type(target) is not CustodyTarget
            or type(target.readiness) is not admission.EscrowReadiness
            or target.readiness.binding!=receipt.binding
            or state!=admission.PARENT/receipt.binding.project or state.resolve(strict=True)!=state
            or not isinstance(target.directory,Path) or target.directory.resolve(strict=True)!=target.directory
            or target.directory==admission.PARENT or admission.PARENT in target.directory.parents
            or target.directory in state.parents
            or type(target.directory_identity) is not DirectoryIdentity
            or type(target.recipient_fingerprints) is not tuple or len(target.recipient_fingerprints)!=6
            or any(not re.fullmatch(r'[0-9A-F]{40}',key) for key in target.recipient_fingerprints)
            or len({key[-16:] for key in target.recipient_fingerprints})!=6
            or type(encrypted) is not tuple or len(encrypted)!=6
            or any(type(raw) is not bytes or not 0<len(raw)<=MAX_PACKET for raw in encrypted)
            or len(set(encrypted))!=6
        ):
            raise _deny()
        record=json.loads(receipt.raw)
        if (
            public.canonical(record)!=receipt.raw or record.get('schema')!='kaori.native_fresh_preinit.dispatch.v1'
            or record.get('request_sha256')!=receipt.request_sha256
            or record.get('escrow_readiness_sha256')!=sha256(public.canonical(asdict(target.readiness))).hexdigest()
            or record.get('initialization_mode')!='native-encrypted-output'
            or record.get('provider_initialization_authorized') is not True
            or any(record.get(key) is not value for key,value in public.FLAGS.items())
        ):
            raise _deny()
        dispatch_sha=sha256(receipt.raw).hexdigest()
        digests=tuple(sha256(raw).hexdigest() for raw in encrypted)
        for raw,key in zip(encrypted,target.recipient_fingerprints,strict=True):
            inspect_ciphertext(raw,key)
        with delivery._locked(state) as protected, _locked_external(state,target) as external:
            if (
                delivery._read(protected,admission.DISPATCH)!=receipt.raw
                or {PENDING,COMPLETE}.intersection(os.listdir(protected))
                or os.listdir(external) or qualify_target()!=target or qualify_dispatch()!=receipt
            ):
                raise _deny()
            identity=_external_current(state,target,external)
            marker=public.canonical({
                'schema':'kaori.native_encrypted_custody.pending.v1',
                'dispatch_sha256':dispatch_sha,'recipient_fingerprints':target.recipient_fingerprints,
                'ciphertext_sha256':digests,'external_identity':asdict(identity),
                'external_path_sha256':sha256(os.fsencode(target.directory)).hexdigest(),**public.FLAGS,
            })
            delivery._create(protected,PENDING,marker)
            if qualify_target()!=target or qualify_dispatch()!=receipt:
                raise _deny()
            _external_current(state,target,external)
            envelopes=[]
            for index,(raw,key,digest) in enumerate(zip(encrypted,target.recipient_fingerprints,digests,strict=True)):
                name=('custodian-'+str(index+1) if index<5 else 'initial-root')+'.pgp.json'
                wire=public.canonical({
                    'schema':'kaori.native_encrypted_custody.recipient.v1','dispatch_sha256':dispatch_sha,
                    'recipient_fingerprint':key,'ciphertext_sha256':digest,
                    'ciphertext_base64':base64.b64encode(raw).decode('ascii'),
                })
                _external_current(state,target,external)
                delivery._create(external,name,wire)
                envelopes.append((name,wire))
            if (
                qualify_target()!=target or qualify_dispatch()!=receipt
                or delivery._read(protected,PENDING)!=marker
                or set(os.listdir(external))!={name for name,_ in envelopes}
                or any(delivery._read(external,name)!=wire for name,wire in envelopes)
            ):
                raise _deny()
            _external_current(state,target,external)
            complete=public.canonical({'schema':'kaori.native_encrypted_custody.complete.v1',
                'pending_sha256':sha256(marker).hexdigest(),'dispatch_sha256':dispatch_sha,
                'ciphertext_sha256':digests,**public.FLAGS})
            delivery._create(protected,COMPLETE,complete)
            return CustodyReceipt(dispatch_sha,digests)
    except Exception:
        raise _deny() from None
