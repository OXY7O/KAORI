"""Public designated-custodian identity gate for fresh protected setup.

This contract deliberately does not enroll identities itself. The controller
must independently qualify each existing external identity enrollment/receipt
and use its actual authenticator. It never treats an ordinal acknowledgement,
browser possession or KAORI username as independent custodian authentication.
No credential material crosses these public signed statements.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope

ROLES=(('owner',0),('recovery-operator',0),*(('custodian',n) for n in range(1,6)))
ROSTER_WINDOW=timedelta(hours=1)
PROOF_WINDOW=timedelta(seconds=90)


def _deny():
    return ValueError('Designated installer identity unqualified; no protected input disclosed')


@dataclass(frozen=True,slots=True)
class Principal:
    role: str
    slot: int
    subject_ref: str
    key_pin: str
    enrollment_sha256: str


@dataclass(frozen=True,slots=True,repr=False)
class QualifiedRoster:
    project: str
    source: str
    session_nonce: str
    principals: tuple[Principal,...]
    quorum: tuple[int,...]
    issued: datetime
    fingerprint: str
    qualify_principal: object


@dataclass(frozen=True,slots=True,repr=False)
class Challenge:
    request: native.Request
    principal: Principal
    origin: str
    browser_session_sha256: str
    prompt_nonce: str
    nonce: str
    issued: datetime
    raw: bytes

    @property
    def fingerprint(self):
        return sha256(self.raw).hexdigest()


def roster_payload(project,source,session_nonce,principals,quorum,issued):
    try:
        if (
            not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}',project)
            or not re.fullmatch(r'[a-f0-9]{40}',source) or not re.fullmatch(r'[a-f0-9]{32}',session_nonce)
            or type(principals) is not tuple or len(principals)!=len(ROLES)
            or any(type(value) is not Principal for value in principals)
            or tuple((p.role,p.slot) for p in principals)!=ROLES
            or any(type(p.slot) is not int for p in principals)
            or any(not re.fullmatch(r'[a-f0-9]{64}',value)
                   for p in principals for value in (p.subject_ref,p.key_pin,p.enrollment_sha256))
            or any(len({getattr(p,field) for p in principals})!=len(principals)
                   for field in ('subject_ref','key_pin','enrollment_sha256'))
            or type(quorum) is not tuple or len(quorum)!=3 or len(set(quorum))!=3
            or any(type(value) is not int or not 1<=value<=5 for value in quorum)
            or type(issued) is not datetime or issued.utcoffset()!=timedelta(0)
        ):
            raise _deny()
        return {
            'schema':'kaori.fresh_custodian.roster.v1','project':project,'source':source,
            'session_nonce':session_nonce,'principals':[asdict(p) for p in principals],
            'quorum':list(quorum),'issued_at':issued.isoformat(),
            'expires_at':(issued+ROSTER_WINDOW).isoformat(),**public.FLAGS,
        }
    except Exception:
        raise _deny() from None


def verify_roster(wire,pin,*,project,source,session_nonce,now,qualify_principal):
    try:
        value=_verify_envelope(wire,pin)
        issued=_time(value['issued_at'])
        principals=tuple(Principal(**p) for p in value['principals'])
        quorum=tuple(value['quorum'])
        if (
            type(now) is not datetime or now.utcoffset()!=timedelta(0)
            or not issued<=now<issued+ROSTER_WINDOW
            or roster_payload(project,source,session_nonce,principals,quorum,issued)!=value
            or not callable(qualify_principal)
        ):
            raise _deny()
        for principal in principals:
            observed=qualify_principal(principal)
            if type(observed) is not Principal or observed!=principal:
                raise _deny()
        return QualifiedRoster(project,source,session_nonce,principals,quorum,issued,sha256(wire).hexdigest(),qualify_principal)
    except Exception:
        raise _deny() from None


class CustodianGate:
    def __init__(self,roster):
        if type(roster) is not QualifiedRoster:
            raise _deny()
        self._roster=roster
        self._inflight=None
        self._seen=set()
        self._authorized=None
        self._active=None
        self._failed=False

    def _principal(self,request):
        roster=self._roster
        if (request.project,request.source,request.session_nonce)!=(roster.project,roster.source,roster.session_nonce):
            raise _deny()
        native._wire(request)
        if request.sequence==0:
            raise _deny()
        if request.kind=='admin-password':
            return roster.principals[0]
        if request.kind in {'recovery-password','recovery-proof-password'}:
            return roster.principals[1]
        slot=request.ordinal if request.kind=='custodian-delivery' else roster.quorum[request.ordinal-1]
        return roster.principals[slot+1]

    def _current(self,now):
        if (type(now) is not datetime or now.utcoffset()!=timedelta(0)
                or not self._roster.issued<=now<self._roster.issued+ROSTER_WINDOW):
            raise _deny()

    def begin(self,request,*,origin,browser_session_sha256,prompt_nonce,now):
        self._current(now)
        principal=self._principal(request)
        if (
            self._failed or self._inflight is not None or self._authorized is not None or self._active is not None or request.request_nonce in self._seen
            or not re.fullmatch(r'https://127\.0\.0\.1:[1-9][0-9]{3,4}',origin)
            or not 1024<=int(origin.rsplit(':',1)[1])<=65535
            or not re.fullmatch(r'[a-f0-9]{64}',browser_session_sha256)
            or not re.fullmatch(r'[a-f0-9]{32}',prompt_nonce)
            or self._roster.qualify_principal(principal)!=principal
        ):
            raise _deny()
        nonce=secrets.token_hex(16)
        raw=public.canonical({
            'schema':'kaori.fresh_custodian.challenge.v1','roster_sha256':self._roster.fingerprint,
            'request_sha256':sha256(native._wire(request)).hexdigest(),'principal':asdict(principal),
            'origin':origin,'browser_session_sha256':browser_session_sha256,'prompt_nonce':prompt_nonce,
            'nonce':nonce,'issued_at':now.isoformat(),'expires_at':(now+PROOF_WINDOW).isoformat(),**public.FLAGS,
        })
        challenge=Challenge(request,principal,origin,browser_session_sha256,prompt_nonce,nonce,now,raw)
        self._inflight=challenge
        return challenge

    def proof_payload(self,challenge,now):
        self._current(now)
        if (
            self._failed or self._inflight!=challenge or not challenge.issued<=now<challenge.issued+PROOF_WINDOW
            or self._principal(challenge.request)!=challenge.principal
        ):
            raise _deny()
        return {
            'schema':'kaori.fresh_custodian.proof.v1','challenge_sha256':challenge.fingerprint,
            'browser_session_sha256':challenge.browser_session_sha256,
            'principal':asdict(challenge.principal),'decision':'authorize-protected-input',
            'issued_at':now.isoformat(),**public.FLAGS,
        }

    def authorize(self,challenge,wire,*,now):
        try:
            self.proof_payload(challenge,now)
            value=_verify_envelope(wire,bytes.fromhex(challenge.principal.key_pin))
            issued=_time(value['issued_at'])
            if (
                not challenge.issued<=issued<=now or self.proof_payload(challenge,issued)!=value
                or self._roster.qualify_principal(challenge.principal)!=challenge.principal
            ):
                raise _deny()
            self._seen.add(challenge.request.request_nonce)
            self._inflight=None
            self._authorized=challenge
            return challenge.fingerprint
        except Exception:
            raise _deny() from None

    def consume_authorization(self,request,*,origin,browser_session_sha256,prompt_nonce,now):
        self._current(now)
        value=self._authorized
        if (
            self._failed or value is None or value.request!=request or value.origin!=origin
            or value.browser_session_sha256!=browser_session_sha256 or value.prompt_nonce!=prompt_nonce
            or not value.issued<=now<value.issued+PROOF_WINDOW
            or self._roster.qualify_principal(value.principal)!=value.principal
        ):
            raise _deny()
        self._authorized=None
        self._active=value
        return value.fingerprint

    def require_prompt_current(self,request,*,origin,browser_session_sha256,prompt_nonce,clock):
        value=self._active
        now=clock()
        self._current(now)
        if (
            self._failed or value is None or value.request!=request or value.origin!=origin
            or value.browser_session_sha256!=browser_session_sha256 or value.prompt_nonce!=prompt_nonce
            or not value.issued<=now<value.issued+PROOF_WINDOW
        ):
            raise _deny()
        observed=self._roster.qualify_principal(value.principal)
        now=clock()
        self._current(now)
        if type(observed) is not Principal or observed!=value.principal or not value.issued<=now<value.issued+PROOF_WINDOW:
            raise _deny()
        return value.fingerprint

    def finish_prompt(self,request,*,origin,browser_session_sha256,prompt_nonce,clock):
        self.require_prompt_current(request,origin=origin,browser_session_sha256=browser_session_sha256,
                                    prompt_nonce=prompt_nonce,clock=clock)
        self._active=None

    def abort(self):
        self._failed=True
        self._active=self._authorized=self._inflight=None
