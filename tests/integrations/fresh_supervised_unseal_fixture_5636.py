"""Disposable continuation of real supervised initialization into three-share unseal.

Fresh random fixture only. Real GPG, independent forked custodian and
observer process keys, authenticated AF_UNIX, native pinned OCI command,
daemon and sealed progress. Synthetic lab authority, not stock installer.
"""
from __future__ import annotations

import base64
import json
import multiprocessing
import os
import secrets
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_encrypted_recipient as recipient
from scripts.devcontainer import fresh_external_decrypt as decrypt
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_daemon_observer as daemon
from scripts.devcontainer import fresh_native_protected_sink as sink
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_native_sink_transport as transport
from scripts.devcontainer import fresh_native_unseal_completion as completion
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from scripts.devcontainer import fresh_native_unseal_session as session

SLOTS=(2,4,5)


def _deny():
    return RuntimeError('Disposable supervised unseal fixture refused; preserve isolation')


def clock():
    return datetime.now(UTC)


def _recv(pipe,timeout=10):
    if not pipe.poll(timeout):
        raise _deny()
    return pipe.recv()


def _same_peer(value,expected):
    if value.pid!=expected.pid or value.uid!=expected.uid or owner.observe_process(value.pid)!=expected:
        raise _deny()
    return value


def _close(proc,pipe):
    pipe.close()
    proc.join(4)
    if proc.is_alive():
        proc.terminate()
        proc.join(3)
    if proc.is_alive():
        proc.kill()
        proc.join(3)
    if proc.is_alive():
        raise _deny()


def custodian(pipe,home,slot):
    key=Ed25519PrivateKey.generate()
    pipe.send((owner.observe_process(os.getpid()),key.public_key().public_bytes_raw().hex()))
    try:
        req,peer,binding,folder,raw,server=_recv(pipe,600)
        if (req.slot!=slot or req.key_home!=home or req!=peer.request
                or binding.client_pin!=key.public_key().public_bytes_raw().hex()):
            raise _deny()
        with transport.SinkClient(folder,binding,peer,clock=clock,qualify_binding=lambda:binding,
                qualify_transport_peer=lambda value:_same_peer(value,server),sign=key.sign) as client:
            decrypt.decrypt_to_sink(req,raw,clock=clock,qualify=lambda:req,deliver=client.deliver,
                qualify_delivery=client.qualify_delivery)
            observed=client.commit(transport.read_external_commit(req))
            pipe.send(('complete',observed['sealed'],observed['progress']))
            if _recv(pipe,90)!='finish':
                raise _deny()
    except BaseException as exc:
        pipe.send(('refused',type(exc).__name__))
    finally:
        pipe.close()


@contextmanager
def clients(binding,homes):
    mp=multiprocessing.get_context('fork')
    processes={}
    connections={}
    pins={}
    try:
        for slot in SLOTS:
            parent,child=mp.Pipe()
            proc=mp.Process(target=custodian,args=(child,homes[slot-1],slot),daemon=True)
            proc.start()
            child.close()
            processes[slot]=proc
            connections[slot]=parent
            pins[slot]=_recv(parent)
            if owner.observe_process(proc.pid)!=pins[slot][0]:
                raise _deny()
        authority=Ed25519PrivateKey.generate()
        principals=[]
        for role,slot in identity.ROLES:
            pin=pins[slot][1] if role=='custodian' and slot in SLOTS else Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex()
            principals.append(identity.Principal(role,slot,secrets.token_hex(32),pin,secrets.token_hex(32)))
        nonce=secrets.token_hex(16)
        issued=clock()
        payload=identity.roster_payload(binding.project,binding.source,nonce,tuple(principals),SLOTS,issued)
        wire=public.canonical({'payload':payload,'signature':authority.sign(public.canonical(payload)).hex()})
        def principal_current(principal):
            if principal not in principals:
                raise _deny()
            if principal.role=='custodian' and principal.slot in SLOTS and owner.observe_process(processes[principal.slot].pid)!=pins[principal.slot][0]:
                raise _deny()
            return principal
        roster=identity.verify_roster(wire,authority.public_key().public_bytes_raw(),project=binding.project,
            source=binding.source,session_nonce=nonce,now=issued,qualify_principal=principal_current)
        yield roster,connections,pins
    finally:
        for slot,proc in processes.items():
            _close(proc,connections[slot])


def _public_admission(state,scope,peer,source):
    """No recursion into the quorum lock: independent public sink/commit readback."""
    req=peer.request
    commit=source.read(req)
    digest=sink.verify_commit(req,commit)
    delivery_value=decrypt.DecryptDelivery(req.challenge_sha256,req.sink_ref,req.slot)
    marker=public.canonical({'schema':'kaori.native_sink.pending.v1','scope_sha256':peer.scope_sha256,
        'delivery':asdict(delivery_value),'ciphertext_sha256':req.ciphertext_sha256,
        'peer_receipt_sha256':peer.peer_receipt_sha256,**public.FLAGS})
    accepted=public.canonical({'schema':'kaori.native_sink.accepted.v1','pending_sha256':sha256(marker).hexdigest(),
        'external_committed_sha256':digest,**public.FLAGS})
    fd=os.open(state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        delivery._same_directory(state,fd)
        if (delivery._read(fd,sink.PENDING)!=marker or delivery._read(fd,sink.ACCEPTED)!=accepted
                or sha256(delivery._read(fd,custody.COMPLETE)).hexdigest()!=scope.custody_complete_sha256):
            raise _deny()
    finally:
        os.close(fd)
    if not req.issued<=clock()<req.expires:
        raise _deny()
    return quorum.ShareAdmission(peer.scope_sha256,delivery_value,req.issued,req.expires)


def observer_worker(pipe,state):
    key=Ed25519PrivateKey.generate()
    pipe.send((owner.observe_process(os.getpid()),key.public_key().public_bytes_raw().hex()))
    try:
        selected,offer,before,ended,binding,peer,wire=_recv(pipe,90)
        if selected.observer!=owner.observe_process(os.getpid()) or selected.pin!=key.public_key().public_bytes_raw().hex():
            raise _deny()
        source=transport.VerifiedCommitSource(binding,peer,clock=clock,qualify_binding=lambda:binding,
            qualify_commit=transport.read_external_commit)
        source.accept(wire)
        def daemon_current():
            if daemon.socket_identity()!=(selected.daemon.socket_device,selected.daemon.socket_inode,selected.daemon.socket_uid,selected.daemon.socket_gid):
                raise _deny()
            return selected.daemon
        def share(slot):
            if slot!=selected.slot:
                raise _deny()
            return _public_admission(state,selected.scope,peer,source)
        completion.publish(state,selected,offer,before,ended,sign=key.sign,clock=clock,
            qualify_observer=lambda:selected,qualify_scope=lambda:selected.scope,qualify_share=share,qualify_daemon=daemon_current)
        pipe.send('published')
        # Remain independently observable until native reader has accepted receipt.
        if _recv(pipe,90)!='finish':
            raise _deny()
    except BaseException as exc:
        pipe.send(('refused',type(exc).__name__))
    finally:
        pipe.close()


def run_quorum(folder,nonce,state,dispatch,target,saved,roster,connections,pins,homes,docker,daemon_identity,qualify_daemon):
    from tests.integrations.fresh_provider_wire_fixture_5636 import BAO, PG, qualify_supervised_resources
    from tests.integrations.fresh_supervised_provider_fixture_5636 import OPERATOR_IMAGE

    binding=dispatch.binding
    if ((binding.provider_image,binding.database_image,binding.operator_image)!=(BAO.rsplit("@",1)[1],PG,OPERATOR_IMAGE)
            or target.directory!=folder/'supervised-custody'
            or tuple(homes)!=tuple(folder/'holders'/str(slot) for slot in range(1,7))):
        raise _deny()
    def resources():
        return qualify_supervised_resources(folder,nonce,binding.provider_container,binding.database_container,
            binding.operator_container,OPERATOR_IMAGE,virgin=False)
    resources()
    scope=quorum.UnsealScope(binding,saved.dispatch_sha256,
        sha256((state/custody.COMPLETE).read_bytes()).hexdigest(),roster.fingerprint,roster.quorum,target.readiness)
    active={}
    server_identity=owner.observe_process(os.getpid())
    server_key=Ed25519PrivateKey.generate()
    def observe():
        return completion.read_seal(binding,docker,daemon_identity,qualify_daemon=qualify_daemon)
    def enrollment(slot):
        principal=roster.principals[slot+1]
        return recipient.RecipientEnrollment(principal,target.recipient_fingerprints[slot-1],
            target.readiness.share_recipient_sha256[slot-1],target.readiness.independent_escrow_receipt_sha256)
    def qualify_stopped(digest):
        item=active['observer']
        selected,pipe,offer,before,transport_binding,peer=item[:6]
        if digest!=sha256(executor.unseal_attempt(scope,offer,before)).hexdigest():
            raise _deny()
        if len(item)==6:
            ended=clock()
            item.append(ended)
            pipe.send((selected,offer,before,ended,transport_binding,peer,selected_session.source._source._wire))
            if _recv(pipe,60)!='published':
                raise _deny()
        return completion.read_completion(state,selected,offer,before,item[6],clock=clock,
            qualify_observer=lambda:selected,qualify_scope=lambda:scope,
            qualify_share=selected_session.protected.current_admission,qualify_daemon=qualify_daemon)
    # Before/after every slot the selected native provider is independently read.
    selected_session=session.SelectedUnsealSession(state,scope,clock=clock,qualify_scope=lambda:scope,
        qualify_roster=lambda:roster,qualify_recipient=enrollment,qualify_peer=lambda req:active['peer'] if req==active['peer'].request else None,
        qualify_init=lambda:(state/executor.COMPLETE).read_bytes(),observe=observe,qualify_stopped=qualify_stopped,
        qualify_docker=lambda:docker,qualify_daemon=qualify_daemon)
    mp=multiprocessing.get_context('fork')
    for slot in scope.quorum:
        resources()
        before=observe()
        envelope=json.loads((target.directory/f'custodian-{slot}.pgp.json').read_bytes())
        raw=base64.b64decode(envelope['ciphertext_base64'],validate=True)
        if sha256(raw).hexdigest()!=saved.ciphertext_sha256[slot-1]:
            raise _deny()
        claims=folder/f'cl{slot}'
        sockets=folder/f's{slot}'
        receipts=folder/f'r{slot}'
        for directory in (claims,sockets,receipts):
            directory.mkdir(mode=0o700)
        parent,child=mp.Pipe()
        proc=mp.Process(target=observer_worker,args=(child,state),daemon=True)
        proc.start()
        child.close()
        try:
            observer,pin=_recv(parent)
            if owner.observe_process(proc.pid)!=observer:
                raise _deny()
            receipt=custody.CustodyTarget(target.readiness,receipts,target.recipient_fingerprints,custody.observe_directory(receipts))
            selected=completion.UnsealObserver(scope,slot,server_identity,observer,docker,daemon_identity,
                pin,secrets.token_hex(32),target,receipt)
            issued=clock()
            req=decrypt.DecryptRequest(binding.project,binding.source,scope.readiness.session_nonce,slot,scope.quorum,
                secrets.token_hex(32),saved.ciphertext_sha256[slot-1],target.recipient_fingerprints[slot-1],
                target.recipient_fingerprints[slot-1],secrets.token_hex(32),homes[slot-1],custody.observe_directory(homes[slot-1]),
                claims,custody.observe_directory(claims),issued,issued+decrypt.WINDOW)
            scope_digest=sha256(public.canonical(asdict(scope))).hexdigest()
            peer=sink.SinkPeer(req,scope_digest,secrets.token_hex(32))
            transport_binding=transport.TransportBinding(scope_digest,peer.peer_receipt_sha256,req.session_nonce,slot,req.challenge_sha256,
                req.ciphertext_sha256,req.sink_ref,secrets.token_hex(16),server_key.public_key().public_bytes_raw().hex(),pins[slot][1],req.issued,req.expires)
            offer=quorum.ShareAdmission(scope_digest,decrypt.DecryptDelivery(req.challenge_sha256,req.sink_ref,slot),req.issued,req.expires)
            active['peer']=peer
            active['observer']=[selected,parent,offer,before,transport_binding,peer]
            with selected_session.open_slot(sockets,transport_binding,peer,qualify_binding=lambda:transport_binding,
                    qualify_transport_peer=lambda value:_same_peer(value,pins[slot][0]),sign=server_key.sign) as server:
                connections[slot].send((req,peer,transport_binding,sockets,raw,server_identity))
                server.serve()
                reply=_recv(connections[slot],10)
                if reply!=('complete',slot!=scope.quorum[-1],scope.quorum.index(slot)+1 if slot!=scope.quorum[-1] else 0):
                    raise _deny()
            parent.send('finish')
            connections[slot].send('finish')
            active.clear()
        finally:
            _close(proc,parent)
    cluster=selected_session.cluster()
    if cluster.cluster_id!=observe().cluster_id:
        raise _deny()
    print('DISPOSABLE_SUPERVISED_NATIVE_UNSEAL=PASS; three distinct custodian processes, exact signed daemon/seal quorum, lab authority only')
