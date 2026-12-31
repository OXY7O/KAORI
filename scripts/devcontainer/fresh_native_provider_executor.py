"""Guarded fixed provider command adapters; no stock installer entrypoint.

Actual selected controller must supply independently qualified native identity,
external escrow, fresh approval and daemon-owned command completion readback.
A failed/uncertain mutation remains held, with no automatic retry.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_unseal_quorum as quorum

PENDING='fresh-init-executor.pending.json'
COMPLETE='fresh-init-executor.complete.json'
CAPTURE_PENDING='quarantine.pending.json'
CAPTURE_COMPLETE='quarantine.complete.json'
CAPTURE_REFUSED='quarantine.refused.json'
MAX_OUTPUT=32768
WINDOW=timedelta(seconds=90)


def _deny():
    return ValueError('Native provider executor unqualified; preserve target and custody without retry')


@dataclass(frozen=True,slots=True)
class InitAdmission:
    dispatch: admission.DispatchReceipt
    target: custody.CustodyTarget
    operation_ref: str
    issued: datetime
    expires: datetime


@dataclass(frozen=True,slots=True)
class NativeInitCompletion:
    attempt_sha256: str
    ciphertext_output_sha256: str
    observation: quorum.SealObservation
    daemon_receipt_sha256: str


@dataclass(frozen=True,slots=True)
class CaptureLease:
    target: custody.CustodyTarget
    operation_ref: str
    independent_durability_receipt_sha256: str


@dataclass(frozen=True,slots=True)
class CapturedOutput:
    attempt_sha256: str
    output_sha256: str
    returncode: int|None
    ciphertext_sha256: tuple[str,...]


def _capture_marker(capture,attempt):
    return public.canonical({'schema':'kaori.native_init_quarantine.pending.v1',
        'attempt_sha256':sha256(attempt).hexdigest(),'operation_ref':capture.operation_ref,
        'durability_receipt_sha256':capture.independent_durability_receipt_sha256,
        'directory_identity':asdict(capture.target.directory_identity),**public.FLAGS})


def _capture_wire(result):
    return public.canonical({'schema':'kaori.native_init_quarantine.complete.v1',
        **asdict(result),**public.FLAGS})


def require_capture_ready(state,capture,attempt):
    """Both dispatcher and independent capture owner must check before dispatch."""
    if type(capture) is not CaptureLease:
        raise _deny()
    with custody._locked_external(state,capture.target) as fd:
        if set(os.listdir(fd))!={CAPTURE_PENDING} or delivery._read(fd,CAPTURE_PENDING)!=_capture_marker(capture,attempt):
            raise _deny()
        custody._external_current(state,capture.target,fd)
    return sha256(attempt).hexdigest()


def _packet_names():
    return {f'quarantine-{index}.pgp.json' for index in range(1,7)}


def _capture_open(fd,capture,attempt):
    names=set(os.listdir(fd))
    if (CAPTURE_PENDING not in names or not names<={CAPTURE_PENDING,*_packet_names()}
            or delivery._read(fd,CAPTURE_PENDING)!=_capture_marker(capture,attempt)):
        raise _deny()


def _terminal_locked(state,capture,attempt,fd):
    """Denial only: latch exact interrupted attempt without claiming cessation."""
    if delivery._read(fd,CAPTURE_PENDING)!=_capture_marker(capture,attempt):
        raise _deny()
    custody._external_current(state,capture.target,fd)
    if CAPTURE_COMPLETE in os.listdir(fd):
        return
    raw=public.canonical({'schema':'kaori.native_init_quarantine.refused.v1',
        'attempt_sha256':sha256(attempt).hexdigest(),
        'pending_sha256':sha256(_capture_marker(capture,attempt)).hexdigest(),
        'native_cessation_verified':False,**public.FLAGS})
    if CAPTURE_REFUSED not in os.listdir(fd):
        delivery._create(fd,CAPTURE_REFUSED,raw)
    if delivery._read(fd,CAPTURE_REFUSED)!=raw:
        raise _deny()


def refuse_capture(state,capture,attempt):
    if type(capture) is not CaptureLease:
        raise _deny()
    with custody._locked_external(state,capture.target) as fd:
        _terminal_locked(state,capture,attempt,fd)


def _preserve_packet(state,capture,attempt,fd,index,value):
    if type(index) is not int or not 1<=index<=6 or len(capture.target.recipient_fingerprints)!=6:
        raise _deny()
    key=capture.target.recipient_fingerprints[index-1]
    custody.inspect_ciphertext(value,key)
    wire=public.canonical({'schema':'kaori.native_init_quarantine.recipient.v1',
        'attempt_sha256':sha256(attempt).hexdigest(),'recipient_fingerprint':key,
        'ciphertext_sha256':sha256(value).hexdigest(),'ciphertext_base64':base64.b64encode(value).decode('ascii')})
    name=f'quarantine-{index}.pgp.json'
    custody._external_current(state,capture.target,fd)
    if name in os.listdir(fd):
        if delivery._read(fd,name)!=wire:
            raise _deny()
    else:
        delivery._create(fd,name,wire)
    if delivery._read(fd,name)!=wire:
        raise _deny()


def _partial_packets(raw):
    """Yield only complete native top-level ciphertext string tokens.

    A truncated or malformed suffix can never manufacture completion.
    No regex extraction from arbitrary nested JSON or unknown fields.
    """
    if type(raw) is not bytes or not 0<len(raw)<=MAX_OUTPUT:
        raise _deny()
    text=raw.decode('ascii')
    decoder=json.JSONDecoder(object_pairs_hook=_unique)
    length=len(text)
    def ws(position):
        while position<length and text[position] in ' \t\r\n':
            position+=1
        return position
    def item(position):
        try:
            return decoder.raw_decode(text,position)
        except json.JSONDecodeError:
            return None
    position=ws(0)
    if position==length:
        return
    if text[position]!='{':
        raise _deny()
    position+=1
    seen=set()
    allowed={'unseal_keys_b64','unseal_keys_hex','unseal_shares','unseal_threshold','root_token',
        'recovery_keys_b64','recovery_keys_hex','recovery_keys_shares','recovery_keys_threshold'}
    while True:
        position=ws(position)
        if position==length or text[position]=='}':
            return
        pair=item(position)
        if pair is None:
            return
        key,position=pair
        if type(key) is not str or key not in allowed or key in seen:
            raise _deny()
        seen.add(key)
        position=ws(position)
        if position==length:
            return
        if text[position]!=':':
            raise _deny()
        position=ws(position+1)
        if position==length:
            return
        if key=='unseal_keys_b64':
            if text[position]!='[':
                raise _deny()
            position+=1
            index=0
            while True:
                position=ws(position)
                if position==length:
                    return
                if text[position]==']':
                    if index!=5:
                        raise _deny()
                    position+=1
                    break
                entry=item(position)
                if entry is None:
                    return
                value,position=entry
                index+=1
                if index>5:
                    raise _deny()
                yield index,_b64(value)
                position=ws(position)
                if position==length:
                    return
                if text[position]==']':
                    if index!=5:
                        raise _deny()
                    position+=1
                    break
                if text[position]!=',':
                    raise _deny()
                position+=1
        else:
            entry=item(position)
            if entry is None:
                return
            value,position=entry
            if key=='root_token':
                yield 6,_b64(value)
        position=ws(position)
        if position==length or text[position]=='}':
            return
        if text[position]!=',':
            raise _deny()
        position+=1


def capture_partial_output(state,capture,attempt,raw):
    """Preserve individually qualified ciphertext only, with no completion authority.

    Called with a cumulative bounded output prefix by the independently
    selected capture owner. Existing packets are immutable and must match.
    """
    if type(capture) is not CaptureLease:
        raise _deny()
    preserved=[]
    with custody._locked_external(state,capture.target) as fd:
        try:
            _capture_open(fd,capture,attempt)
            for index,value in _partial_packets(raw):
                _preserve_packet(state,capture,attempt,fd,index,value)
                preserved.append(index)
        except BaseException as exc:
            _terminal_locked(state,capture,attempt,fd)
            if not isinstance(exc,Exception):
                raise
            raise _deny() from None
    return tuple(preserved)


def capture_output(state,capture,attempt,raw,*,returncode):
    """External capture callback; complete output is still not native authority."""
    if type(capture) is not CaptureLease:
        raise _deny()
    with custody._locked_external(state,capture.target) as fd:
        try:
            _capture_open(fd,capture,attempt)
            if returncode is not None and type(returncode) is not int:
                raise _deny()
            values=parse_encrypted_init_output(raw,capture.target)
            result=CapturedOutput(sha256(attempt).hexdigest(),sha256(raw).hexdigest(),returncode,
                tuple(sha256(value).hexdigest() for value in values))
            for index,value in enumerate(values,1):
                _preserve_packet(state,capture,attempt,fd,index,value)
            custody._external_current(state,capture.target,fd)
            if set(os.listdir(fd))!={CAPTURE_PENDING,*_packet_names()}:
                raise _deny()
            delivery._create(fd,CAPTURE_COMPLETE,_capture_wire(result))
        except BaseException as exc:
            _terminal_locked(state,capture,attempt,fd)
            if not isinstance(exc,Exception):
                raise
            raise _deny() from None
    return result


def capture_owned_stream(state,capture,attempt,read_fd,*,qualify_capture,read_returncode,timeout=90):
    """Bounded capture-owner-side pipe reader; no provider dispatch here.

    A selected independent process must own the pipe and survive the
    dispatcher. A partial/overflow/timeout stream preserves qualified
    packets only and cannot write a complete capture receipt.
    """
    import selectors
    import time

    buffer=bytearray()
    try:
        if (type(read_fd) is not int or read_fd<0 or type(timeout) is not int or not 1<=timeout<=90
                or not callable(qualify_capture) or not callable(read_returncode)
                or qualify_capture()!=capture):
            raise _deny()
        require_capture_ready(state,capture,attempt)
        deadline=time.monotonic()+timeout
        with selectors.DefaultSelector() as selector:
            selector.register(read_fd,selectors.EVENT_READ)
            while time.monotonic()<deadline:
                if qualify_capture()!=capture or not selector.select(max(0,deadline-time.monotonic())):
                    raise _deny()
                if qualify_capture()!=capture or time.monotonic()>=deadline:
                    raise _deny()
                chunk=os.read(read_fd,min(4096,MAX_OUTPUT+1-len(buffer)))
                if not chunk:
                    if qualify_capture()!=capture or time.monotonic()>=deadline:
                        raise _deny()
                    result=read_returncode()
                    if qualify_capture()!=capture or time.monotonic()>=deadline:
                        raise _deny()
                    return capture_output(state,capture,attempt,bytes(buffer),returncode=result)
                if len(buffer)+len(chunk)>MAX_OUTPUT:
                    raise _deny()
                buffer.extend(chunk)
                if qualify_capture()!=capture:
                    raise _deny()
                capture_partial_output(state,capture,attempt,bytes(buffer))
        raise _deny()
    except BaseException as exc:
        refuse_capture(state,capture,attempt)
        if not isinstance(exc,Exception):
            raise
        raise _deny() from None
    finally:
        buffer[:]=b'\0'*len(buffer)


def _read_capture(state,capture,attempt,result):
    if (
        type(result) is not CapturedOutput or result.attempt_sha256!=sha256(attempt).hexdigest()
        or not re.fullmatch(r'[a-f0-9]{64}',result.output_sha256)
        or type(result.ciphertext_sha256) is not tuple or len(result.ciphertext_sha256)!=6
        or len(set(result.ciphertext_sha256))!=6
    ):
        raise _deny()
    values=[]
    with custody._locked_external(state,capture.target) as fd:
        if (
            set(os.listdir(fd))!={CAPTURE_PENDING,CAPTURE_COMPLETE,*(f'quarantine-{n}.pgp.json' for n in range(1,7))}
            or delivery._read(fd,CAPTURE_PENDING)!=_capture_marker(capture,attempt)
            or delivery._read(fd,CAPTURE_COMPLETE)!=_capture_wire(result)
        ):
            raise _deny()
        for index,(key,digest) in enumerate(zip(capture.target.recipient_fingerprints,result.ciphertext_sha256,strict=True),1):
            wire=delivery._read(fd,f'quarantine-{index}.pgp.json')
            data=json.loads(wire,object_pairs_hook=_unique)
            raw=_b64(data['ciphertext_base64'])
            expected=public.canonical({'schema':'kaori.native_init_quarantine.recipient.v1',
                'attempt_sha256':result.attempt_sha256,'recipient_fingerprint':key,
                'ciphertext_sha256':digest,'ciphertext_base64':base64.b64encode(raw).decode('ascii')})
            if wire!=expected or sha256(raw).hexdigest()!=digest:
                raise _deny()
            custody.inspect_ciphertext(raw,key)
            values.append(raw)
    return tuple(values)


def _unique(pairs):
    result={}
    for name,value in pairs:
        if name in result:
            raise _deny()
        result[name]=value
    return result


def _b64(value):
    if type(value) is not str or not 1<=len(value)<=custody.MAX_PACKET*2:
        raise _deny()
    raw=base64.b64decode(value,validate=True)
    if not 0<len(raw)<=custody.MAX_PACKET or base64.b64encode(raw).decode('ascii')!=value:
        raise _deny()
    return raw


def parse_encrypted_init_output(raw,target):
    """Normalize only the expected native CLI JSON, independently verify all packets."""
    try:
        if type(raw) is not bytes or not 0<len(raw)<=MAX_OUTPUT or type(target) is not custody.CustodyTarget:
            raise _deny()
        data=json.loads(raw,object_pairs_hook=_unique)
        required={'unseal_keys_b64','unseal_shares','unseal_threshold','root_token'}
        optional={'unseal_keys_hex','recovery_keys_b64','recovery_keys_hex','recovery_keys_shares','recovery_keys_threshold'}
        if (
            type(data) is not dict or not required<=set(data)<=required|optional
            or type(data['unseal_shares']) is not int or data['unseal_shares']!=5
            or type(data['unseal_threshold']) is not int or data['unseal_threshold']!=3
            or type(data['unseal_keys_b64']) is not list or len(data['unseal_keys_b64'])!=5
            or any(data.get(key) not in (None,[]) for key in ('recovery_keys_b64','recovery_keys_hex'))
            or any(type(data.get(key,0)) is not int or data.get(key,0)!=0 for key in ('recovery_keys_shares','recovery_keys_threshold'))
        ):
            raise _deny()
        shares=tuple(_b64(x) for x in data['unseal_keys_b64'])
        if 'unseal_keys_hex' in data:
            alternate=data['unseal_keys_hex']
            if type(alternate) is not list or len(alternate)!=5:
                raise _deny()
            for value,encoded,ciphertext in zip(alternate,data['unseal_keys_b64'],shares,strict=True):
                if value not in (encoded,ciphertext.hex()):
                    raise _deny()
        ciphertexts=(*shares,_b64(data['root_token']))
        if len(set(ciphertexts))!=6 or len(target.recipient_fingerprints)!=6:
            raise _deny()
        for value,key in zip(ciphertexts,target.recipient_fingerprints,strict=True):
            custody.inspect_ciphertext(value,key)
        return ciphertexts
    except Exception:
        raise _deny() from None


def operation_marker(selected):
    """Unique public marker; never carries authority or credential material."""
    return sha256(public.canonical({'dispatch_sha256':sha256(selected.dispatch.raw).hexdigest(),
        'operation_ref':selected.operation_ref,'issued_at':selected.issued.isoformat(),
        'expires_at':selected.expires.isoformat()})).hexdigest()


def bound_init_plan(selected,*,read_public_digest,qualify_dispatch):
    command=admission.encrypted_init_plan(selected.dispatch,selected.target.readiness,
        read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)
    index=command.index('bao')
    return command[:index]+['KAORI_NATIVE_INIT_OPERATION='+operation_marker(selected)]+command[index:]


def init_attempt(selected,command):
    return public.canonical({'schema':'kaori.native_init_executor.pending.v1',
        'dispatch_sha256':sha256(selected.dispatch.raw).hexdigest(),'operation_ref':selected.operation_ref,
        'command_sha256':sha256(public.canonical(command)).hexdigest(),
        'issued_at':selected.issued.isoformat(),'expires_at':selected.expires.isoformat(),**public.FLAGS})


def execute_encrypted_init(state,selected,*,clock,qualify_before,qualify_target,qualify_dispatch,read_public_digest,qualify_completion,
                           capture,qualify_capture,run_captured):
    """Exactly one fixed native command and ciphertext custody; never retry."""
    try:
        if (
            type(selected) is not InitAdmission or type(selected.dispatch) is not admission.DispatchReceipt
            or type(selected.target) is not custody.CustodyTarget
            or selected.target.readiness.binding!=selected.dispatch.binding
            or state!=admission.PARENT/selected.dispatch.binding.project or state.resolve(strict=True)!=state
            or not re.fullmatch(r'[a-f0-9]{64}',selected.operation_ref)
            or type(selected.issued) is not datetime or selected.issued.utcoffset()!=timedelta(0)
            or selected.expires!=selected.issued+WINDOW
        ):
            raise _deny()
        dispatch,target=selected.dispatch,selected.target
        if (
            type(capture) is not CaptureLease or type(capture.target) is not custody.CustodyTarget
            or capture.target.readiness!=target.readiness or capture.target.recipient_fingerprints!=target.recipient_fingerprints
            or capture.operation_ref!=selected.operation_ref
            or not re.fullmatch(r'[a-f0-9]{64}',capture.independent_durability_receipt_sha256)
            or capture.target.directory==target.directory
            or capture.target.directory in target.directory.parents or target.directory in capture.target.directory.parents
            or (capture.target.directory_identity.device,capture.target.directory_identity.inode)==(
                target.directory_identity.device,target.directory_identity.inode)
            or not callable(run_captured) or qualify_capture()!=capture
        ):
            raise _deny()

        def before():
            if qualify_before()!=selected or qualify_dispatch()!=dispatch or qualify_target()!=target or qualify_capture()!=capture:
                raise _deny()
            now=clock()
            if type(now) is not datetime or now.utcoffset()!=timedelta(0) or not selected.issued<=now<selected.expires:
                raise _deny()

        before()
        custody._external_current(state,target)
        command=bound_init_plan(selected,read_public_digest=read_public_digest,
            qualify_dispatch=qualify_dispatch)
        attempt=init_attempt(selected,command)
        attempt_sha=sha256(attempt).hexdigest()
        with delivery._locked(state) as fd, custody._locked_external(state,target) as external:
            if os.listdir(external) or delivery._read(fd,admission.DISPATCH)!=dispatch.raw or {PENDING,COMPLETE,custody.PENDING,custody.COMPLETE}.intersection(os.listdir(fd)):
                raise _deny()
            before()
            with custody._locked_external(state,capture.target) as quarantine:
                if os.listdir(quarantine) or qualify_capture()!=capture:
                    raise _deny()
                delivery._create(quarantine,CAPTURE_PENDING,_capture_marker(capture,attempt))
            delivery._create(fd,PENDING,attempt)
            if bound_init_plan(selected,read_public_digest=read_public_digest,
                    qualify_dispatch=qualify_dispatch)!=command:
                raise _deny()
            before()
            custody._external_current(state,target,external)
            require_capture_ready(state,capture,attempt)
            if os.listdir(external) or delivery._read(fd,PENDING)!=attempt or delivery._read(fd,admission.DISPATCH)!=dispatch.raw:
                raise _deny()
            if not selected.issued<=clock()<selected.expires:
                raise _deny()
            # No direct subprocess stdout fallback: only the independently
            # qualified capture owner may dispatch, and must independently
            # recheck require_capture_ready at its own command boundary,
            # then escrow output before reporting, including uncertain outcomes.
            result=run_captured(command,attempt)
            if qualify_capture()!=capture:
                raise _deny()
            ciphertexts=_read_capture(state,capture,attempt,result)
            if result.returncode!=0:
                raise _deny()
            output_sha=result.output_sha256
            observed=qualify_completion(attempt_sha,output_sha)
            expected=quorum.SealObservation(dispatch.binding,True,0,'',None)
            if (
                type(observed) is not NativeInitCompletion or observed.attempt_sha256!=attempt_sha
                or observed.ciphertext_output_sha256!=output_sha or observed.observation!=expected
                or not re.fullmatch(r'[a-f0-9]{64}',observed.daemon_receipt_sha256)
                or delivery._read(fd,PENDING)!=attempt
            ):
                raise _deny()

        def after():
            # The launch approval's clock controls mutation, not preservation.
            # Once started, never discard valid ciphertext merely due to clock expiry.
            if qualify_completion(attempt_sha,output_sha)!=observed or qualify_dispatch()!=dispatch or qualify_target()!=target or qualify_capture()!=capture:
                raise _deny()
            if _read_capture(state,capture,attempt,result)!=ciphertexts:
                raise _deny()
            fd=os.open(state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                delivery._same_directory(state,fd)
                if delivery._read(fd,PENDING)!=attempt or delivery._read(fd,admission.DISPATCH)!=dispatch.raw:
                    raise _deny()
            finally:
                os.close(fd)
            return dispatch

        saved=custody.preserve_ciphertext(state,dispatch,target,ciphertexts,qualify_target=qualify_target,
            qualify_dispatch=after)
        with delivery._locked(state) as fd:
            after()
            recovered=delivery._read(fd,custody.COMPLETE)
            completed=public.canonical({'schema':'kaori.native_init_executor.complete.v1',
                'attempt_sha256':attempt_sha,'custody_complete_sha256':sha256(recovered).hexdigest(),
                'native_completion':asdict(observed),'quarantine_sha256':sha256(_capture_wire(result)).hexdigest(),**public.FLAGS})
            if delivery._read(fd,PENDING)!=attempt:
                raise _deny()
            delivery._create(fd,COMPLETE,completed)
            after()
            if delivery._read(fd,COMPLETE)!=completed or delivery._read(fd,custody.COMPLETE)!=recovered:
                raise _deny()
            os.unlink(PENDING,dir_fd=fd)
            os.fsync(fd)
        return saved
    except Exception:
        raise _deny() from None


@dataclass(frozen=True,slots=True)
class NativeUnsealCompletion:
    attempt_sha256: str
    observation: quorum.SealObservation
    daemon_receipt_sha256: str


def native_unseal_frame(material):
    """Pinned OpenBao PGP decrypt emits lowercase hex of the original 33-byte share.

    Reject all other representations, including raw or pre-encoded base64.
    Normalize only in the protected native command; no argv or persisted material.
    """
    if type(material) is not bytearray or re.fullmatch(rb"[0-9a-f]{66}",material) is None:
        raise _deny()
    decoded=bytearray(33)
    def nibble(value):
        return value-48 if value<=57 else value-87
    try:
        for index in range(33):
            decoded[index]=(nibble(material[index*2]) << 4) | nibble(material[index*2+1])
        return bytearray(public.canonical({'key':base64.b64encode(decoded).decode('ascii')}))
    finally:
        decoded[:]=b'\0'*len(decoded)


def bound_unseal_plan(scope,attempt_sha):
    if type(scope) is not quorum.UnsealScope or not re.fullmatch(r'[a-f0-9]{64}',attempt_sha):
        raise _deny()
    return ['docker','exec','-i',scope.binding.provider_container,'env',
                *sum((['-u',key] for key in ('BAO_TOKEN','VAULT_TOKEN','BAO_SKIP_VERIFY','VAULT_SKIP_VERIFY',
                    'BAO_CAPATH','VAULT_CAPATH','BAO_TLS_SERVER_NAME','VAULT_TLS_SERVER_NAME','BAO_ADDR','VAULT_ADDR',
                    'BAO_CACERT','VAULT_CACERT','BAO_NAMESPACE','VAULT_NAMESPACE','BAO_CLIENT_CERT','BAO_CLIENT_KEY',
                    'VAULT_CLIENT_CERT','VAULT_CLIENT_KEY','HTTPS_PROXY','HTTP_PROXY','ALL_PROXY',
                    'https_proxy','http_proxy','all_proxy')),[]),
                'NO_PROXY=secret-store','no_proxy=secret-store','BAO_MAX_RETRIES=0','VAULT_MAX_RETRIES=0',
                'BAO_ADDR=https://secret-store:8200','BAO_CACERT=/openbao/config/tls/ca.crt',
                'KAORI_NATIVE_UNSEAL_OPERATION='+attempt_sha,
                'bao','write','-format=json','sys/unseal','-']


def unseal_attempt(scope,offered,before):
    scope_sha=sha256(public.canonical(asdict(scope))).hexdigest()
    if (type(offered) is not quorum.ShareAdmission or offered.scope_sha256!=scope_sha
            or offered.delivery.slot not in scope.quorum
            or offered.expires!=offered.issued+WINDOW or offered.issued.utcoffset()!=timedelta(0)
            or not before.sealed or before.progress!=scope.quorum.index(offered.delivery.slot)):
        raise _deny()
    quorum._valid_observation(before,scope.binding)
    return public.canonical({'schema':'kaori.native_unseal.attempt.v1','scope_sha256':scope_sha,
        'slot':offered.delivery.slot,'delivery':asdict(offered.delivery),'issued_at':offered.issued.isoformat(),
        'expires_at':offered.expires.isoformat(),'before':asdict(before),**public.FLAGS})


def unseal_dispatch_wire(scope,offered,before,dispatched_at):
    attempt=unseal_attempt(scope,offered,before)
    digest=sha256(attempt).hexdigest()
    if (type(dispatched_at) is not datetime or dispatched_at.utcoffset()!=timedelta(0)
            or not offered.issued<=dispatched_at<offered.expires):
        raise _deny()
    return public.canonical({'schema':'kaori.native_unseal_command.dispatch.v2','attempt_sha256':digest,
        'command_sha256':sha256(public.canonical(bound_unseal_plan(scope,digest))).hexdigest(),
        'dispatched_at':dispatched_at.isoformat(),**public.FLAGS})


def read_unseal_dispatch(state,scope,offered,before):
    # Called under the native quorum's state lock by an independent reader.
    if state!=admission.PARENT/scope.binding.project or state.resolve(strict=True)!=state:
        raise _deny()
    fd=os.open(state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        delivery._same_directory(state,fd)
        attempt=unseal_attempt(scope,offered,before)
        if (delivery._read(fd,quorum.PENDING)!=attempt
                or sha256(delivery._read(fd,admission.DISPATCH)).hexdigest()!=scope.dispatch_sha256
                or sha256(delivery._read(fd,custody.COMPLETE)).hexdigest()!=scope.custody_complete_sha256
                or PENDING in os.listdir(fd)):
            raise _deny()
        raw=delivery._read(fd,f'fresh-native-unseal-command-{offered.delivery.slot}.dispatch')
        stamp=datetime.fromisoformat(json.loads(raw,object_pairs_hook=_unique)['dispatched_at'])
        if raw!=unseal_dispatch_wire(scope,offered,before,stamp):
            raise _deny()
        return raw,stamp
    finally:
        os.close(fd)


class NativeUnsealCommand:
    """Fixed provider-local unseal via protected JSON stdin; no token or argv key.

    Called under the quorum's exact canonical state lock. Qualifiers must be
    independently bound and must not recursively acquire that same lock.
    """
    def __init__(self,state,scope,*,clock,qualify_scope,qualify_share,qualify_init,observe,qualify_stopped,qualify_docker,qualify_daemon):
        if (
            type(scope) is not quorum.UnsealScope or state!=admission.PARENT/scope.binding.project
            or state.resolve(strict=True)!=state
        ):
            raise _deny()
        self.state,self.scope=state,scope
        self.clock,self.qualify_scope,self.qualify_share,self.qualify_init=clock,qualify_scope,qualify_share,qualify_init
        self.observe,self.qualify_stopped=observe,qualify_stopped
        self.qualify_docker,self.qualify_daemon=qualify_docker,qualify_daemon

    def __call__(self,slot,material):
        frame=None
        fd=None
        docker_fd=None
        try:
            from scripts.devcontainer import fresh_native_capture_owner as owner
            from scripts.devcontainer import fresh_native_daemon_observer as daemon
            docker=self.qualify_docker()
            daemon_identity=self.qualify_daemon()
            if (type(docker) is not owner.ExecutableIdentity or type(daemon_identity) is not daemon.DaemonIdentity
                    or daemon.observe_local_daemon(docker)!=daemon_identity):
                raise _deny()
            docker_fd=owner.open_pinned_docker(docker)

            if type(slot) is not int or slot not in self.scope.quorum or type(material) is not bytearray or re.fullmatch(rb"[0-9a-f]{66}",material) is None:
                raise _deny()
            offered=self.qualify_share(slot)
            scope_sha=sha256(public.canonical(asdict(self.scope))).hexdigest()
            if type(offered) is not quorum.ShareAdmission or offered.scope_sha256!=scope_sha or offered.delivery.slot!=slot:
                raise _deny()
            before=quorum._valid_observation(self.observe(),self.scope.binding)
            if not before.sealed or before.progress!=self.scope.quorum.index(slot):
                raise _deny()
            init=self.qualify_init()
            data=json.loads(init,object_pairs_hook=_unique)
            if (
                type(init) is not bytes or public.canonical(data)!=init
                or data.get('schema')!='kaori.native_init_executor.complete.v1'
                or data.get('custody_complete_sha256')!=self.scope.custody_complete_sha256
                or data.get('native_completion',{}).get('observation')!=asdict(quorum.SealObservation(self.scope.binding,True,0,'',None))
                or any(data.get(key) is not value for key,value in public.FLAGS.items())
            ):
                raise _deny()
            fd=os.open(self.state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            delivery._same_directory(self.state,fd)
            attempt=unseal_attempt(self.scope,offered,before)
            attempt_sha=sha256(attempt).hexdigest()
            name=f'fresh-native-unseal-command-{slot}.dispatch'
            command=bound_unseal_plan(self.scope,attempt_sha)
            marker=None

            def current(expected,claimed):
                if (
                    self.qualify_docker()!=docker or self.qualify_daemon()!=daemon_identity
                    or daemon.socket_identity()!=(daemon_identity.socket_device,daemon_identity.socket_inode,daemon_identity.socket_uid,daemon_identity.socket_gid)
                    or self.qualify_scope()!=self.scope or self.qualify_share(slot)!=offered or self.qualify_init()!=init
                    or quorum._valid_observation(self.observe(),self.scope.binding)!=expected
                ):
                    raise _deny()
                delivery._same_directory(self.state,fd)
                if (
                    PENDING in os.listdir(fd) or delivery._read(fd,COMPLETE)!=init
                    or sha256(delivery._read(fd,admission.DISPATCH)).hexdigest()!=self.scope.dispatch_sha256
                    or sha256(delivery._read(fd,custody.COMPLETE)).hexdigest()!=self.scope.custody_complete_sha256
                    or delivery._read(fd,quorum.PENDING)!=attempt
                    or (claimed and delivery._read(fd,name)!=marker) or (not claimed and name in os.listdir(fd))
                ):
                    raise _deny()
                now=self.clock()
                if type(now) is not datetime or now.utcoffset()!=timedelta(0) or not offered.issued<=now<offered.expires:
                    raise _deny()

            current(before,False)
            marker=unseal_dispatch_wire(self.scope,offered,before,self.clock())
            delivery._create(fd,name,marker)
            current(before,True)
            # Exact native representation qualified in a disposable provider fixture.
            frame=native_unseal_frame(material)

            current(before,True)
            provider=daemon._get_exact(daemon_identity,'/containers/'+self.scope.binding.provider_container+'/json')
            if (provider.get('Id'),provider.get('Image'),provider.get('State',{}).get('Running'))!=(
                    self.scope.binding.provider_container,self.scope.binding.provider_image,True):
                raise _deny()
            current(before,True)
            result=subprocess.run(command,executable=f'/proc/self/fd/{docker_fd}',pass_fds=(docker_fd,),
                env={'PATH':'/usr/bin:/bin','LC_ALL':'C','DOCKER_HOST':'unix://'+daemon.SOCKET,'DOCKER_CONFIG':'/dev/null'},
                input=frame,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                timeout=30,check=False,shell=False)
            frame[:]=b'\0'*len(frame)
            if result.returncode!=0:
                raise _deny()
            stopped=self.qualify_stopped(attempt_sha)
            if (
                type(stopped) is not NativeUnsealCompletion or stopped.attempt_sha256!=attempt_sha
                or not re.fullmatch(r'[a-f0-9]{64}',stopped.daemon_receipt_sha256)
            ):
                raise _deny()
            value=quorum._valid_observation(stopped.observation,self.scope.binding)
            current(value,True)
            if self.qualify_stopped(attempt_sha)!=stopped:
                raise _deny()
            current(value,True)
            return value
        except Exception:
            raise _deny() from None
        finally:
            if frame is not None:
                frame[:]=b'\0'*len(frame)
            if fd is not None:
                os.close(fd)
            if docker_fd is not None:
                os.close(docker_fd)
