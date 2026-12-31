"""Fresh-only credential sequence; no authority to initialize or retire root.

A real installer controller must independently qualify each phase against
native state and use the protected transport. This state machine binds
one in-flight request to its round/index so pre- and post-retirement proofs
cannot be confused. No secrets are stored here.
"""
from __future__ import annotations

import secrets

from scripts.devcontainer.fresh_installer_native_input import STEPS as STEPS
from scripts.devcontainer.fresh_installer_native_input import Request, _wire


class CredentialSequence:
    def __init__(self, project, source, session_nonce):
        self.project=project
        self.source=source
        self.session_nonce=session_nonce
        self.index=0
        self.inflight=None

    @property
    def complete_all(self):
        return self.index==len(STEPS) and self.inflight is None

    def begin(self,phase):
        if self.inflight is not None or self.index>=len(STEPS) or STEPS[self.index][0]!=phase:
            raise ValueError('Fresh credential phase not current')
        _,kind,ordinal=STEPS[self.index]
        request=Request(self.project,self.source,self.session_nonce,secrets.token_hex(16),kind,ordinal,self.index+1)
        _wire(request)
        self.inflight=request
        return request

    def complete(self,request):
        if self.inflight is None or self.inflight!=request:
            raise ValueError('Fresh credential acknowledgement not current')
        self.index+=1
        self.inflight=None
