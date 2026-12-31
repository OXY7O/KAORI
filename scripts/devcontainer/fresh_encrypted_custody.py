"""Preserve only native encrypted initialization output outside KAORI state.

This is a source-only custody boundary, not an initializer or decryption
service. Independent native dispatch and external recipient enrollment/readback
must be supplied by the eventual controller. OpenPGP packet inspection is only
a structural check; it is never proof of successful recipient decryption.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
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
class CustodyTarget:
    readiness: admission.EscrowReadiness
    directory: Path
    recipient_fingerprints: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CustodyReceipt:
    dispatch_sha256: str
    ciphertext_sha256: tuple[str, ...]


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
        with delivery._locked(state) as protected, delivery._locked(target.directory) as external:
            if (
                delivery._read(protected,admission.DISPATCH)!=receipt.raw
                or {PENDING,COMPLETE}.intersection(os.listdir(protected))
                or os.listdir(external) or qualify_target()!=target or qualify_dispatch()!=receipt
            ):
                raise _deny()
            stat=os.fstat(external)
            marker=public.canonical({
                'schema':'kaori.native_encrypted_custody.pending.v1',
                'dispatch_sha256':dispatch_sha,'recipient_fingerprints':target.recipient_fingerprints,
                'ciphertext_sha256':digests,'external_identity':[stat.st_dev,stat.st_ino],
                'external_path_sha256':sha256(os.fsencode(target.directory)).hexdigest(),**public.FLAGS,
            })
            delivery._create(protected,PENDING,marker)
            if qualify_target()!=target or qualify_dispatch()!=receipt:
                raise _deny()
            envelopes=[]
            for index,(raw,key,digest) in enumerate(zip(encrypted,target.recipient_fingerprints,digests,strict=True)):
                name=('custodian-'+str(index+1) if index<5 else 'initial-root')+'.pgp.json'
                wire=public.canonical({
                    'schema':'kaori.native_encrypted_custody.recipient.v1','dispatch_sha256':dispatch_sha,
                    'recipient_fingerprint':key,'ciphertext_sha256':digest,
                    'ciphertext_base64':base64.b64encode(raw).decode('ascii'),
                })
                delivery._create(external,name,wire)
                envelopes.append((name,wire))
            if (
                qualify_target()!=target or qualify_dispatch()!=receipt
                or delivery._read(protected,PENDING)!=marker
                or set(os.listdir(external))!={name for name,_ in envelopes}
                or any(delivery._read(external,name)!=wire for name,wire in envelopes)
            ):
                raise _deny()
            complete=public.canonical({'schema':'kaori.native_encrypted_custody.complete.v1',
                'pending_sha256':sha256(marker).hexdigest(),'dispatch_sha256':dispatch_sha,
                'ciphertext_sha256':digests,**public.FLAGS})
            delivery._create(protected,COMPLETE,complete)
            return CustodyReceipt(dispatch_sha,digests)
    except Exception:
        raise _deny() from None
