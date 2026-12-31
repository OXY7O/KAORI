"""Selected sequential custodian session; native supervisor owns the entire quorum.

No runtime activation or authority enrollment. Exact selected roster/peer
qualifiers are supplied by the admitted controller. Stable sink, quorum
and signed commit router span all three distinct slots.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_encrypted_recipient as recipient
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_protected_sink as sink
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_native_sink_transport as transport
from scripts.devcontainer import fresh_native_unseal_quorum as quorum


def _deny():
    return ValueError('Selected native unseal session not qualified; preserve target without retry')


class SelectedUnsealSession:
    def __init__(self,state,scope,*,clock,qualify_scope,qualify_roster,qualify_recipient,
                 qualify_peer,qualify_init,observe,qualify_stopped,qualify_docker,qualify_daemon):
        self.state,self.scope,self.clock=state,scope,clock
        self.qualify_scope,self.qualify_roster,self.qualify_recipient,self.qualify_peer=(
            qualify_scope,qualify_roster,qualify_recipient,qualify_peer)
        self._active=None
        self._completed=[]
        self._failed=False
        self._current()
        self.source=transport.SelectedCommitSource(scope)
        self.protected=sink.ProtectedUnsealSink(state,scope,clock=clock,qualify_peer=self._peer,
            qualify_commit=self.source.read)
        self.command=executor.NativeUnsealCommand(state,scope,clock=clock,qualify_scope=self._current,
            qualify_share=self.protected.current_admission,qualify_init=qualify_init,observe=observe,
            qualify_stopped=qualify_stopped,qualify_docker=qualify_docker,qualify_daemon=qualify_daemon)
        self.controller=quorum.NativeUnsealQuorum(state,scope,qualify_scope=self._current,
            qualify_share=self.protected.current_admission,observe=observe,submit=self.command,clock=clock)

    def _current(self):
        r=self.qualify_roster()
        s=self.scope
        now=self.clock()
        if (self._failed or type(s) is not quorum.UnsealScope or self.qualify_scope()!=s
                or type(r) is not identity.QualifiedRoster
                or (r.project,r.source,r.session_nonce,r.quorum,r.fingerprint)!=(
                    s.binding.project,s.binding.source,s.readiness.session_nonce,s.quorum,s.roster_sha256)
                or type(now) is not datetime or now.utcoffset()!=timedelta(0)
                or not r.issued<=now<r.issued+identity.ROSTER_WINDOW):
            raise _deny()
        return s

    def _peer(self,req):
        self._current()
        if self._active is None:
            raise _deny()
        bound,peer=self._active
        roster=self.qualify_roster()
        principal=roster.principals[req.slot+1]
        enrolled=self.qualify_recipient(req.slot)
        if (req!=peer.request or type(enrolled) is not recipient.RecipientEnrollment
                or enrolled.principal!=principal or (principal.role,principal.slot)!=('custodian',req.slot)
                or roster.qualify_principal(principal)!=principal
                or enrolled.encryption_fingerprint!=req.encryption_fingerprint
                or enrolled.encryption_key_sha256!=self.scope.readiness.share_recipient_sha256[req.slot-1]
                or enrolled.escrow_receipt_sha256!=self.scope.readiness.independent_escrow_receipt_sha256
                or bound.client_pin!=principal.key_pin or self.qualify_peer(req)!=peer):
            raise _deny()
        return peer

    @contextmanager
    def open_slot(self,directory,binding,peer,*,qualify_binding,qualify_transport_peer,sign):
        try:
            self._current()
            if (self._active is not None or len(self._completed)>=3
                    or type(peer) is not sink.SinkPeer or peer.request.slot!=self.scope.quorum[len(self._completed)]
                    or binding.purpose!='unseal-share'):
                raise _deny()
            self._active=(binding,peer)
            self._peer(peer.request)
            source=transport.VerifiedCommitSource(binding,peer,clock=self.clock,
                qualify_binding=qualify_binding,qualify_commit=transport.read_external_commit)
            self.source.select(source)
            with transport.SinkServer(directory,binding,peer,self.protected,self.controller,source,
                    clock=self.clock,qualify_binding=qualify_binding,qualify_transport_peer=qualify_transport_peer,
                    sign=sign,selected_source=self.source) as server:
                yield server
            slot=peer.request.slot
            self._peer(peer.request)
            self.source.finish(source)
            # Exact durable receipts are the gate, not the transport response.
            with delivery._locked(self.state) as fd:
                names=set(os.listdir(fd))
                if {sink.PENDING,sink.ACCEPTED,quorum.PENDING}.intersection(names):
                    raise _deny()
                native_name=f'fresh-native-unseal-{slot}.verified'
                sink_name=sink.verified_name(slot)
                native=delivery._read(fd,native_name)
                receipt=delivery._read(fd,sink_name)
                if (self.controller._completed.get(native_name)!=native
                        or self.protected._completed.get(sink_name)!=receipt):
                    raise _deny()
            self._completed.append((slot,sha256(native).hexdigest(),sha256(receipt).hexdigest()))
            self._active=None
        except BaseException:
            self._failed=True
            self.source.abort()
            self.protected.abort()
            raise

    def cluster(self):
        self._current()
        if self._active is not None or tuple(row[0] for row in self._completed)!=self.scope.quorum:
            raise _deny()
        value=self.protected.cluster(self.controller)
        self._current()
        return value
