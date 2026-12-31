"""One-way pre-init dispatch admission and real post-unseal cluster identity.

The native init command is deliberately not issued by this module. Before
dispatch the selected launcher must independently qualify external encrypted
custody for all five original shares and the initial root token. OpenBao
supports native PGP-encrypted init outputs; no plaintext recovery escrow,
retry, fake cluster UUID or user-supplied boolean is admitted.
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from uuid import UUID

from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_preinit_decision as preinit
from scripts.devcontainer.fresh_installer_consumer import ClusterObservation
from scripts.devcontainer.portable_docker import PARENT

DISPATCH = 'fresh-preinit.dispatch.json'


def _deny():
    return ValueError('Native initialization dispatch not qualified; preserve target and independent custody')


@dataclass(frozen=True,slots=True)
class EscrowReadiness:
    binding: preinit.PreInitBinding
    session_nonce: str
    roster_sha256: str
    independent_escrow_receipt_sha256: str
    share_recipient_sha256: tuple[str,...]
    root_recipient_sha256: str


@dataclass(frozen=True,slots=True,repr=False)
class DispatchReceipt:
    binding: preinit.PreInitBinding
    request_sha256: str
    raw: bytes


def _ready(value,request):
    if type(value) is not EscrowReadiness or value.binding!=request.binding or value.session_nonce!=request.session_nonce:
        raise _deny()
    shares=value.share_recipient_sha256
    if (
        type(shares) is not tuple or len(shares)!=5 or len(set((*shares,value.root_recipient_sha256)))!=6
        or any(not re.fullmatch(r'[a-f0-9]{64}',item) for item in
               (*shares,value.root_recipient_sha256,value.roster_sha256,value.independent_escrow_receipt_sha256))
    ):
        raise _deny()


def claim_dispatch(folder,state,request,pin,readiness,*,clock,qualify_consumed,qualify_dispatched,qualify_escrow):
    """Create one durable dispatch record, never execute or replay initialization.

    Actual qualifier callbacks must be the independently bound native observer
    and external escrow readiness source; a later runtime adapter is required.
    """
    try:
        expected=PARENT/request.binding.project
        if state!=expected or state.resolve(strict=True)!=expected or folder.resolve(strict=True)==expected:
            raise _deny()
        _ready(readiness,request)
        with delivery._locked(folder) as fd,delivery._locked(state) as protected:
            preinit._not_refused(fd)
            if delivery._read(fd,preinit.REQUEST)!=request.raw or DISPATCH in os.listdir(protected):
                raise _deny()
            wire=delivery._read(fd,preinit.APPROVAL)
            delivered=preinit._delivery_record(request.raw,wire)
            if delivery._read(fd,preinit.DELIVERED)!=delivered:
                raise _deny()
            consumed=public.canonical({
                'schema':'kaori.native_fresh_preinit.consumption.v1',
                'request_sha256':request.fingerprint,'approval_sha256':sha256(wire).hexdigest(),**public.FLAGS,
            })
            if delivery._read(protected,preinit.CLAIM)!=consumed:
                raise _deny()
            preinit.verify_approval(wire,pin,request=request,now=clock())
            preinit._qualify(request,clock,lambda:qualify_consumed(consumed))
            if qualify_escrow()!=readiness:
                raise _deny()
            preinit._current(request,clock())
            record=public.canonical({
                'schema':'kaori.native_fresh_preinit.dispatch.v1','request_sha256':request.fingerprint,
                'consumption_sha256':sha256(consumed).hexdigest(),
                'escrow_readiness_sha256':sha256(public.canonical(asdict(readiness))).hexdigest(),
                'initialization_mode':'native-encrypted-output','provider_initialization_authorized':True,
                **public.FLAGS,
            })
            delivery._create(protected,DISPATCH,record)
            if (
                delivery._read(protected,DISPATCH)!=record or delivery._read(protected,preinit.CLAIM)!=consumed
                or delivery._read(fd,preinit.REQUEST)!=request.raw or delivery._read(fd,preinit.APPROVAL)!=wire
                or delivery._read(fd,preinit.DELIVERED)!=delivered
            ):
                raise _deny()
            preinit._qualify(request,clock,lambda:qualify_dispatched(consumed,record))
            if qualify_escrow()!=readiness:
                raise _deny()
            preinit.verify_approval(wire,pin,request=request,now=clock())
            preinit._current(request,clock())
            return DispatchReceipt(request.binding,request.fingerprint,record)
    except Exception:
        raise _deny() from None


def unsealed_observation(binding,status,rc):
    try:
        if (
            not preinit._valid(binding) or type(rc) is not int or rc!=0 or type(status) is not dict
            or status.get('initialized') is not True or status.get('sealed') is not False
            or status.get('storage_type')!='postgresql'
            or str(UUID(status['cluster_id']))!=status['cluster_id']
        ):
            raise _deny()
        return ClusterObservation(binding,status['cluster_id'],True,False)
    except Exception:
        raise _deny() from None


RECIPIENT_PATHS=tuple('/openbao/config/tls/installer-custody/'+name+'.pgp'
                      for name in (*(f'custodian-{n}' for n in range(1,6)),'initial-root'))


def encrypted_init_plan(receipt,readiness,*,read_public_digest,qualify_dispatch):
    """Plan fixed native encrypted-output init only; never execute the command.

    Recipient files are public and bound to independently admitted custody.
    The future executor must additionally qualify safe durable ciphertext
    output, provider identity and fresh dispatch immediately before execution.
    """
    import json

    try:
        if type(receipt) is not DispatchReceipt or type(readiness) is not EscrowReadiness or readiness.binding!=receipt.binding:
            raise _deny()
        record=json.loads(receipt.raw)
        if (
            public.canonical(record)!=receipt.raw
            or set(record)!={'schema','request_sha256','consumption_sha256','escrow_readiness_sha256',
                             'initialization_mode','provider_initialization_authorized',*public.FLAGS}
            or record.get('schema')!='kaori.native_fresh_preinit.dispatch.v1'
            or record.get('request_sha256')!=receipt.request_sha256
            or record.get('escrow_readiness_sha256')!=sha256(public.canonical(asdict(readiness))).hexdigest()
            or record.get('initialization_mode')!='native-encrypted-output'
            or record.get('provider_initialization_authorized') is not True
            or any(record.get(key) is not value for key,value in public.FLAGS.items())
            or qualify_dispatch()!=receipt
        ):
            raise _deny()
        digests=(*readiness.share_recipient_sha256,readiness.root_recipient_sha256)
        if len(digests)!=6 or len(set(digests))!=6:
            raise _deny()
        for path,digest in zip(RECIPIENT_PATHS,digests,strict=True):
            if not re.fullmatch(r'[a-f0-9]{64}',digest) or read_public_digest(path)!=digest:
                raise _deny()
        if qualify_dispatch()!=receipt:
            raise _deny()
        return [
            'docker','exec',receipt.binding.provider_container,'env',
            *sum((['-u',name] for name in ('BAO_TOKEN','VAULT_TOKEN','BAO_SKIP_VERIFY','VAULT_SKIP_VERIFY',
                'BAO_CAPATH','VAULT_CAPATH','BAO_TLS_SERVER_NAME','VAULT_TLS_SERVER_NAME','VAULT_ADDR','VAULT_CACERT',
                'BAO_NAMESPACE','VAULT_NAMESPACE','BAO_CLIENT_CERT','BAO_CLIENT_KEY','VAULT_CLIENT_CERT','VAULT_CLIENT_KEY','HTTPS_PROXY','HTTP_PROXY','ALL_PROXY',
                'https_proxy','http_proxy','all_proxy')),[]),
            'NO_PROXY=secret-store','no_proxy=secret-store','BAO_MAX_RETRIES=0','VAULT_MAX_RETRIES=0',
            'BAO_ADDR=https://secret-store:8200','BAO_CACERT=/openbao/config/tls/ca.crt',
            'bao','operator','init','-key-shares=5','-key-threshold=3','-format=json',
            '-pgp-keys='+','.join(RECIPIENT_PATHS[:5]),'-root-token-pgp-key='+RECIPIENT_PATHS[5],
        ]
    except Exception:
        raise _deny() from None
