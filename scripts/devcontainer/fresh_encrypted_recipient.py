"""Designated-recipient handoff for the protected installer wizard.

This gate releases only its own native ciphertext to an independently
authenticated browser/decrypt adapter. It performs no decryption, unseal,
provider operation or initial-root disclosure. Transport release is not
recipient decryption/completion evidence.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope


def _deny():
    return ValueError('Designated encrypted recipient handoff unqualified; preserve external custody')


@dataclass(frozen=True,slots=True)
class RecipientEnrollment:
    principal: identity.Principal
    encryption_fingerprint: str
    encryption_key_sha256: str
    escrow_receipt_sha256: str


@dataclass(frozen=True,slots=True)
class RecipientHandoff:
    challenge_sha256: str
    ciphertext_sha256: str


@dataclass(frozen=True,slots=True,repr=False)
class RecipientChallenge:
    slot: int
    enrollment: RecipientEnrollment
    origin: str
    browser_session_sha256: str
    prompt_nonce: str
    nonce: str
    issued: datetime
    raw: bytes

    @property
    def fingerprint(self):
        return sha256(self.raw).hexdigest()


def release_name(slot):
    if type(slot) is not int or not 1<=slot<=6:
        raise _deny()
    return f'fresh-encrypted-custody-recipient-{slot}.released.json'


def _envelope_name(slot):
    release_name(slot)
    return ('custodian-'+str(slot) if slot<6 else 'initial-root')+'.pgp.json'


class RecipientGate:
    def __init__(self,state,dispatch,target,saved,roster,*,clock,qualify_target,qualify_dispatch,qualify_enrollment):
        if (
            type(dispatch) is not admission.DispatchReceipt or type(target) is not custody.CustodyTarget
            or type(saved) is not custody.CustodyReceipt or type(roster) is not identity.QualifiedRoster
            or state!=admission.PARENT/dispatch.binding.project or state.resolve(strict=True)!=state
            or target.readiness.binding!=dispatch.binding
            or (roster.project,roster.source,roster.session_nonce,roster.fingerprint)!=(
                dispatch.binding.project,dispatch.binding.source,target.readiness.session_nonce,target.readiness.roster_sha256)
            or saved.dispatch_sha256!=sha256(dispatch.raw).hexdigest()
            or type(saved.ciphertext_sha256) is not tuple or len(saved.ciphertext_sha256)!=6
            or len(set(saved.ciphertext_sha256))!=6
            or any(not re.fullmatch(r'[a-f0-9]{64}',value) for value in saved.ciphertext_sha256)
            or not all(callable(value) for value in (clock,qualify_target,qualify_dispatch,qualify_enrollment))
        ):
            raise _deny()
        data=json.loads(dispatch.raw)
        if (public.canonical(data)!=dispatch.raw
                or data.get('schema')!='kaori.native_fresh_preinit.dispatch.v1'
                or data.get('request_sha256')!=dispatch.request_sha256
                or data.get('escrow_readiness_sha256')!=sha256(public.canonical(asdict(target.readiness))).hexdigest()
                or data.get('initialization_mode')!='native-encrypted-output'
                or data.get('provider_initialization_authorized') is not True
                or any(data.get(key) is not value for key,value in public.FLAGS.items())):
            raise _deny()
        self.state,self.dispatch,self.target,self.saved,self.roster=state,dispatch,target,saved,roster
        self.clock,self.qualify_target,self.qualify_dispatch,self.qualify_enrollment=clock,qualify_target,qualify_dispatch,qualify_enrollment
        self._challenge=None
        self._last_release=None
        self._handoff=None
        self._failed=False
        self._lock=threading.RLock()

    def _now(self):
        now=self.clock()
        if self._failed or type(now) is not datetime or now.utcoffset()!=timedelta(0) or not self.roster.issued<=now<self.roster.issued+identity.ROSTER_WINDOW:
            raise _deny()
        return now

    def _enrollment(self,slot):
        release_name(slot)
        principal=self.roster.principals[slot+1] if slot<6 else self.roster.principals[0]
        digests=(*self.target.readiness.share_recipient_sha256,self.target.readiness.root_recipient_sha256)
        expected=RecipientEnrollment(principal,self.target.recipient_fingerprints[slot-1],
            digests[slot-1],self.target.readiness.independent_escrow_receipt_sha256)
        if (
            self.qualify_target()!=self.target or self.qualify_dispatch()!=self.dispatch
            or self.roster.qualify_principal(principal)!=principal or self.qualify_enrollment(slot)!=expected
        ):
            raise _deny()
        self._now()
        return expected

    def _records(self,fd):
        if delivery._read(fd,admission.DISPATCH)!=self.dispatch.raw:
            raise _deny()
        marker=public.canonical({
            'schema':'kaori.native_encrypted_custody.pending.v1','dispatch_sha256':self.saved.dispatch_sha256,
            'recipient_fingerprints':self.target.recipient_fingerprints,'ciphertext_sha256':self.saved.ciphertext_sha256,
            'external_identity':asdict(self.target.directory_identity),
            'external_path_sha256':sha256(os.fsencode(self.target.directory)).hexdigest(),**public.FLAGS,
        })
        complete=public.canonical({'schema':'kaori.native_encrypted_custody.complete.v1',
            'pending_sha256':sha256(marker).hexdigest(),'dispatch_sha256':self.saved.dispatch_sha256,
            'ciphertext_sha256':self.saved.ciphertext_sha256,**public.FLAGS})
        if delivery._read(fd,custody.PENDING)!=marker or delivery._read(fd,custody.COMPLETE)!=complete:
            raise _deny()
        return sha256(complete).hexdigest()

    def custody_completion(self):
        with self._lock:
            self._now()
            if self.qualify_target()!=self.target or self.qualify_dispatch()!=self.dispatch:
                raise _deny()
            with delivery._locked(self.state) as fd:
                value=self._records(fd)
            custody._external_current(self.state,self.target)
            self._now()
            return value

    def begin(self,slot,*,origin,browser_session_sha256,prompt_nonce):
        with self._lock:
            now=self._now()
            if (
                self._challenge is not None or self._handoff is not None or not re.fullmatch(r'https://127\.0\.0\.1:[1-9][0-9]{3,4}',origin)
                or not 1024<=int(origin.rsplit(':',1)[1])<=65535
                or not re.fullmatch(r'[a-f0-9]{64}',browser_session_sha256)
                or not re.fullmatch(r'[a-f0-9]{32}',prompt_nonce)
            ):
                raise _deny()
            enrollment=self._enrollment(slot)
            with delivery._locked(self.state) as fd:
                complete=self._records(fd)
                if release_name(slot) in os.listdir(fd):
                    raise _deny()
            nonce=secrets.token_hex(16)
            raw=public.canonical({'schema':'kaori.native_encrypted_recipient.challenge.v1',
                'action':'decrypt-own-envelope','dispatch_sha256':self.saved.dispatch_sha256,
                'completion_sha256':complete,'roster_sha256':self.roster.fingerprint,
                'slot':slot,'enrollment':asdict(enrollment),'ciphertext_sha256':self.saved.ciphertext_sha256[slot-1],
                'origin':origin,'browser_session_sha256':browser_session_sha256,'prompt_nonce':prompt_nonce,
                'nonce':nonce,'issued_at':now.isoformat(),'expires_at':(now+identity.PROOF_WINDOW).isoformat(),**public.FLAGS})
            challenge=RecipientChallenge(slot,enrollment,origin,browser_session_sha256,prompt_nonce,nonce,now,raw)
            self._challenge=challenge
            return challenge

    def _current(self,challenge):
        now=self._now()
        if (
            self._challenge!=challenge or not challenge.issued<=now<challenge.issued+identity.PROOF_WINDOW
            or self._enrollment(challenge.slot)!=challenge.enrollment
            or not challenge.issued<=self._now()<challenge.issued+identity.PROOF_WINDOW
        ):
            raise _deny()
        return now

    def _proof_payload(self,challenge,issued):
        return {'schema':'kaori.native_encrypted_recipient.proof.v1','action':'decrypt-own-envelope',
            'challenge_sha256':challenge.fingerprint,'browser_session_sha256':challenge.browser_session_sha256,
            'principal':asdict(challenge.enrollment.principal),'issued_at':issued.isoformat(),**public.FLAGS}

    def proof_payload(self,challenge):
        with self._lock:
            return self._proof_payload(challenge,self._current(challenge))

    def release(self,challenge,wire,*,origin,browser_session_sha256,prompt_nonce):
        with self._lock:
            try:
                now=self._current(challenge)
                if (origin,browser_session_sha256,prompt_nonce)!=(challenge.origin,challenge.browser_session_sha256,challenge.prompt_nonce):
                    raise _deny()
                value=_verify_envelope(wire,bytes.fromhex(challenge.enrollment.principal.key_pin))
                issued=_time(value['issued_at'])
                if not challenge.issued<=issued<=now or value!=self._proof_payload(challenge,issued):
                    raise _deny()
                name=release_name(challenge.slot)
                with delivery._locked(self.state) as protected, custody._locked_external(self.state,self.target) as external:
                    complete=self._records(protected)
                    if name in os.listdir(protected) or set(os.listdir(external))!={_envelope_name(n) for n in range(1,7)}:
                        raise _deny()
                    self._current(challenge)
                    encrypted_wire=delivery._read(external,_envelope_name(challenge.slot))
                    envelope=json.loads(encrypted_wire)
                    raw=base64.b64decode(envelope['ciphertext_base64'],validate=True)
                    digest=self.saved.ciphertext_sha256[challenge.slot-1]
                    expected=public.canonical({'schema':'kaori.native_encrypted_custody.recipient.v1',
                        'dispatch_sha256':self.saved.dispatch_sha256,
                        'recipient_fingerprint':challenge.enrollment.encryption_fingerprint,
                        'ciphertext_sha256':digest,'ciphertext_base64':base64.b64encode(raw).decode('ascii')})
                    if encrypted_wire!=expected or sha256(raw).hexdigest()!=digest:
                        raise _deny()
                    custody.inspect_ciphertext(raw,challenge.enrollment.encryption_fingerprint)
                    self._current(challenge)
                    if self._records(protected)!=complete or delivery._read(external,_envelope_name(challenge.slot))!=encrypted_wire:
                        raise _deny()
                    custody._external_current(self.state,self.target,external)
                    marker=public.canonical({'schema':'kaori.native_encrypted_recipient.release.v1',
                        'completion_sha256':complete,'challenge_sha256':challenge.fingerprint,
                        'assertion_sha256':sha256(wire).hexdigest(),'ciphertext_sha256':digest,'slot':challenge.slot,
                        'decryption_verified':False,**public.FLAGS})
                    delivery._create(protected,name,marker)
                    self._current(challenge)
                    if self._records(protected)!=complete or delivery._read(protected,name)!=marker or delivery._read(external,_envelope_name(challenge.slot))!=encrypted_wire:
                        raise _deny()
                    custody._external_current(self.state,self.target,external)
                self._current(challenge)
                self._challenge=None
                self._last_release=(challenge,marker,sha256(encrypted_wire).hexdigest())
                return raw
            except Exception:
                raise _deny() from None


    def abort(self):
        with self._lock:
            self._failed=True
            self._challenge=None
            self._handoff=None

    def _handoff_current(self,challenge):
        now=self._now()
        if (
            self._last_release is None or self._last_release[0]!=challenge
            or not challenge.issued<=now<challenge.issued+identity.PROOF_WINDOW
            or self._enrollment(challenge.slot)!=challenge.enrollment
            or not challenge.issued<=self._now()<challenge.issued+identity.PROOF_WINDOW
        ):
            raise _deny()
        with delivery._locked(self.state) as protected, custody._locked_external(self.state,self.target) as external:
            self._records(protected)
            if (
                delivery._read(protected,release_name(challenge.slot))!=self._last_release[1]
                or set(os.listdir(external))!={_envelope_name(n) for n in range(1,7)}
                or sha256(delivery._read(external,_envelope_name(challenge.slot))).hexdigest()!=self._last_release[2]
            ):
                raise _deny()
            custody._external_current(self.state,self.target,external)
        # The filesystem locks/readbacks above can block until after expiry.
        self._handoff_identity_current(challenge)

    def _handoff_identity_current(self,challenge):
        if self._enrollment(challenge.slot)!=challenge.enrollment or not challenge.issued<=self._now()<challenge.issued+identity.PROOF_WINDOW:
            raise _deny()

    def _handoff_browser_current(self,challenge,require_browser_current):
        self._handoff_identity_current(challenge)
        require_browser_current(challenge)
        # No additional I/O between the browser and final short-lived clock.
        if not challenge.issued<=self._now()<challenge.issued+identity.PROOF_WINDOW:
            raise _deny()

    def handoff(self,challenge,wire,*,origin,browser_session_sha256,prompt_nonce,deliver,qualify_handoff,require_browser_current):
        with self._lock:
            raw=self.release(challenge,wire,origin=origin,browser_session_sha256=browser_session_sha256,
                prompt_nonce=prompt_nonce)
            try:
                self._handoff_current(challenge)
                expected=RecipientHandoff(challenge.fingerprint,self.saved.ciphertext_sha256[challenge.slot-1])
                self._handoff_browser_current(challenge,require_browser_current)
                if deliver(challenge,raw)!=expected or qualify_handoff(challenge)!=expected:
                    raise _deny()
                self._handoff_current(challenge)
                self._handoff_browser_current(challenge,require_browser_current)
                self._handoff=(challenge,expected,qualify_handoff,require_browser_current)
                return expected
            except Exception:
                self.abort()
                raise _deny() from None

    def require_handoff_current(self,challenge,expected,*,finish=False):
        with self._lock:
            if self._handoff is None or self._handoff[:2]!=(challenge,expected):
                raise _deny()
            self._handoff_current(challenge)
            if self._handoff[2](challenge)!=expected:
                raise _deny()
            self._handoff_current(challenge)
            self._handoff_browser_current(challenge,self._handoff[3])
            if finish:
                self._handoff=None
            return expected
