"""Disposable real-provider selected-init supervisor fixture.

This fixture is entered only by the isolated provider fixture's explicit
supervised execution mode. It creates synthetic lab enrollment receipts
and independent process keys, not actual KAORI security authority.
No arbitrary provider endpoint or target selection is exposed.
"""
from __future__ import annotations

import multiprocessing
import os
import re
import secrets
import subprocess
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_daemon_observer as daemon
from scripts.devcontainer import fresh_native_init_completion as completion
from scripts.devcontainer import fresh_native_init_control as control
from scripts.devcontainer import fresh_native_init_supervisor as supervisor
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_preinit_decision as preinit

OPERATOR_IMAGE='sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc'


def _deny():
    return RuntimeError('Disposable supervised provider fixture refused; preserve no live target')


def clock():
    return datetime.now(UTC)


def prepare_only():
    from tests.integrations.fresh_provider_wire_fixture_5636 import image_ready, run
    image_ready()
    raw,_=run(['docker','image','inspect',OPERATOR_IMAGE,'--format','{{.Id}} {{.Os}}/{{.Architecture}}'])
    if raw.decode().strip()!=OPERATOR_IMAGE+' linux/amd64':
        raise _deny()
    daemon.observe_local_daemon(owner.observe_docker())
    return True


def _ready_pipe(pipe,timeout=10):
    if not pipe.poll(timeout):
        raise _deny()
    return pipe.recv()


def run_lab(*,folder,nonce,provider,provider_image,database,database_image,operator,operator_image,
            fingerprints,recipient_dir,ca,unseal_homes=None):
    """Internal fixture-only operation on independently verified random resources."""
    from tests.integrations.fresh_provider_wire_fixture_5636 import BAO, PG, qualify_supervised_resources, run
    if (
        not re.fullmatch(r'[a-f0-9]{32}',nonce) or folder.parent!=Path('/dev/shm')
        or not folder.name.startswith('kaori-wire-fixture-'+nonce+'-')
        or operator_image!=OPERATOR_IMAGE or provider_image!=BAO.rsplit("@",1)[1] or database_image!=PG
        or len(set((provider,database,operator)))!=3
        or any(re.fullmatch(r"[a-f0-9]{64}",item) is None for item in (provider,database,operator))
        or recipient_dir!=folder/"bao-input/installer-custody" or ca!=folder/"tls/ca.crt"
    ):
        raise _deny()
    # Real virgin readback from the fixture, not a user-supplied provider.
    def qualify_virgin():
        return qualify_supervised_resources(folder,nonce,provider,database,operator,operator_image)
    qualify_virgin()
    source=subprocess.check_output(['git','rev-parse','HEAD']).decode().strip()
    identity=sha256(nonce.encode()).hexdigest()
    binding=preinit.PreInitBinding('kaori-dev-fresh-vscode-'+identity[:16],identity,source,
        operator,operator_image,provider,provider_image,database,database_image,sha256(ca.read_bytes()).hexdigest())
    if not preinit._valid(binding):
        raise _deny()
    if unseal_homes is not None:
        from tests.integrations import fresh_supervised_unseal_fixture_5636 as unseal_lab
        if tuple(unseal_homes)!=tuple(folder/'holders'/str(slot) for slot in range(1,7)):
            raise _deny()
        with unseal_lab.clients(binding,unseal_homes) as lab:
            return _run_lab(folder,nonce,provider,fingerprints,recipient_dir,binding,qualify_virgin,run,
                lab=lab,homes=unseal_homes)
    return _run_lab(folder,nonce,provider,fingerprints,recipient_dir,binding,qualify_virgin,run)


def _run_lab(folder,nonce,provider,fingerprints,recipient_dir,binding,qualify_virgin,run,*,lab=None,homes=None):
    paths=admission.RECIPIENT_PATHS
    digests={}
    for path in paths:
        # Native mount public bytes independently read back here; no key
        # or token appears in the public receipt or CLI output.
        expected=sha256((recipient_dir/Path(path).name).read_bytes()).hexdigest()
        raw,_=run(['docker','exec',provider,'sha256sum',path])
        if raw.decode().split()[0]!=expected:
            raise _deny()
        digests[path]=expected
    readiness=admission.EscrowReadiness(binding,lab[0].session_nonce if lab is not None else secrets.token_hex(16),
        lab[0].fingerprint if lab is not None else sha256(b'fixture-only-roster'+nonce.encode()).hexdigest(),
        sha256(b'fixture-only-escrow'+nonce.encode()).hexdigest(),tuple(digests[p] for p in paths[:5]),digests[paths[5]])
    # Synthetic explicit lab authorization only. This receipt must never
    # be imported, interpreted or reused as a real installer admission.
    request_sha=sha256(b'fixture-only-request'+nonce.encode()).hexdigest()
    raw=public.canonical({'schema':'kaori.native_fresh_preinit.dispatch.v1','request_sha256':request_sha,
        'consumption_sha256':sha256(b'fixture-only-consumption'+nonce.encode()).hexdigest(),
        'escrow_readiness_sha256':sha256(public.canonical(asdict(readiness))).hexdigest(),
        'initialization_mode':'native-encrypted-output','provider_initialization_authorized':True,**public.FLAGS})
    dispatch=admission.DispatchReceipt(binding,request_sha,raw)
    docker=owner.observe_docker()
    daemon_identity=daemon.observe_local_daemon(docker)
    old_parent=admission.PARENT
    workers=[]
    connections=[]
    with tempfile.TemporaryDirectory(prefix='kaori-supervised-fixture-state-') as work:
        try:
            admission.PARENT=Path(work)
            state=admission.PARENT/binding.project
            state.mkdir(mode=0o700)
            fd=os.open(state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
                delivery._create(fd,admission.DISPATCH,dispatch.raw)
            finally:
                os.close(fd)
            def external(name):
                path=folder/name
                path.mkdir(mode=0o700)
                return custody.CustodyTarget(readiness,path,tuple(fingerprints),custody.observe_directory(path))
            target=external('supervised-custody')
            capture=executor.CaptureLease(external('supervised-quarantine'),secrets.token_hex(32),
                sha256(b'fixture-only-capture-lease'+nonce.encode()).hexdigest())
            claim=external('supervised-owner-claim')
            receipt=external('supervised-observer-receipt')
            owner_control_target=external('octl')
            observer_control_target=external('vctl')
            dispatcher=owner.observe_process(os.getpid())
            mp=multiprocessing.get_context('fork')
            def read_digest(path):
                if path not in digests:
                    raise _deny()
                return sha256((recipient_dir/Path(path).name).read_bytes()).hexdigest()
            def qualify_daemon():
                if daemon.socket_identity()!=(daemon_identity.socket_device,daemon_identity.socket_inode,daemon_identity.socket_uid,daemon_identity.socket_gid):
                    raise _deny()
                return daemon_identity
            def qualify_dispatch():
                return dispatch
            def worker(role,pipe):
                key=Ed25519PrivateKey.generate()
                pipe.send((owner.observe_process(os.getpid()),key.public_key().public_bytes_raw().hex()))
                try:
                    selected,scope,command,attempt,control_binding,captured,ended=pipe.recv()
                    def qualify_selected():
                        qualify_virgin()
                        return selected
                    def qualify_capture():
                        custody._external_current(state,capture.target)
                        return capture
                    def qualify_owner():
                        return scope.capture_owner
                    def qualify_observer():
                        return scope
                    # Use identical selected worker guard and actual control
                    # transport; explicit readiness signal is not authority.
                    supervisor.verify_control(state,selected,capture,scope,control_binding,role,attempt,captured=captured)
                    with control.ControlServer(state,control_binding,clock=clock,qualify=lambda:control_binding,sign=key.sign) as server:
                        pipe.send('ready')
                        if role=='capture-owner':
                            server.serve(lambda:owner.execute_capture_owner(state,selected,capture,attempt,scope.capture_owner,
                                clock=clock,qualify_owner=qualify_owner,qualify_selected=qualify_selected,
                                qualify_capture=qualify_capture,qualify_dispatch=qualify_dispatch,read_public_digest=read_digest))
                        else:
                            def read_daemon():
                                return daemon.readback(state,selected,command,attempt,daemon_identity,ended,
                                    capture_owner=scope.capture_owner,qualify_owner=qualify_owner,qualify_daemon=qualify_daemon,
                                    qualify_attempt=lambda:attempt,qualify_dispatch=qualify_dispatch,read_public_digest=read_digest)
                            def read_seal():
                                return completion.read_seal_status(selected,command,daemon_identity,docker=docker,
                                    qualify_daemon=qualify_daemon,qualify_dispatch=qualify_dispatch,read_public_digest=read_digest)
                            server.serve(lambda:completion.publish_completion(state,selected,capture,captured,command,attempt,scope,
                                sign=key.sign,clock=clock,qualify_observer=qualify_observer,qualify_owner=qualify_owner,
                                qualify_capture=qualify_capture,qualify_daemon=qualify_daemon,qualify_attempt=lambda:attempt,
                                qualify_dispatch=qualify_dispatch,read_public_digest=read_digest,read_daemon=read_daemon,read_seal=read_seal))
                    pipe.send('returned')
                except BaseException:
                    pipe.send('refused')
                finally:
                    pipe.close()

            for role in ('capture-owner','completion-observer'):
                parent,child=mp.Pipe()
                proc=mp.Process(target=worker,args=(role,child),daemon=True)
                proc.start()
                child.close()
                workers.append(proc)
                connections.append(parent)
            (owner_identity,owner_pin),(observer_identity,observer_pin)=tuple(_ready_pipe(pipe) for pipe in connections)
            dispatcher_key=Ed25519PrivateKey.generate()
            client_pin=dispatcher_key.public_key().public_bytes_raw().hex()
            if (owner.observe_process(workers[0].pid)!=owner_identity or owner.observe_process(workers[1].pid)!=observer_identity
                    or len({owner_pin,observer_pin,client_pin})!=3):
                raise _deny()
            issued=clock()
            selected=executor.InitAdmission(dispatch,target,capture.operation_ref,issued,issued+executor.WINDOW)
            command=executor.bound_init_plan(selected,read_public_digest=read_digest,qualify_dispatch=qualify_dispatch)
            attempt=executor.init_attempt(selected,command)
            capture_owner=owner.CaptureOwner(selected.operation_ref,sha256(attempt).hexdigest(),sha256(public.canonical(command)).hexdigest(),
                capture,claim,owner_identity,dispatcher,docker,sha256(b'fixture-only-owner'+nonce.encode()).hexdigest(),
                sha256(b'fixture-only-daemon'+nonce.encode()).hexdigest())
            scope=completion.CompletionObserver(capture_owner,daemon_identity,observer_identity,observer_pin,
                sha256(b'fixture-only-observer'+nonce.encode()).hexdigest(),receipt)
            owner_control=control.ControlBinding('capture-owner',selected.operation_ref,sha256(attempt).hexdigest(),
                supervisor.owner_scope_digest(capture_owner),secrets.token_hex(16),owner_control_target,dispatcher,owner_identity,
                client_pin,owner_pin,capture_owner.independent_owner_receipt_sha256,issued,issued+timedelta(seconds=30))
            connections[0].send((selected,scope,command,attempt,owner_control,None,None))
            if _ready_pipe(connections[0])!='ready':
                raise _deny()
            observer_bindings=[]
            ended_values=[]
            def observer_for(result):
                ended=clock()
                ended_values.append(ended)
                control_binding=control.ControlBinding('completion-observer',selected.operation_ref,sha256(attempt).hexdigest(),
                    supervisor.observer_scope_digest(scope,result),secrets.token_hex(16),observer_control_target,dispatcher,observer_identity,
                    client_pin,observer_pin,scope.enrollment_sha256,ended,ended+timedelta(seconds=30))
                observer_bindings.append(control_binding)
                connections[1].send((selected,scope,command,attempt,control_binding,result,ended))
                if _ready_pipe(connections[1])!='ready':
                    raise _deny()
                return control_binding
            def read_daemon():
                return daemon.readback(state,selected,command,attempt,daemon_identity,ended_values[0],
                    capture_owner=capture_owner,qualify_owner=lambda:capture_owner,qualify_daemon=qualify_daemon,
                    qualify_attempt=lambda:attempt,qualify_dispatch=qualify_dispatch,read_public_digest=read_digest)
            def read_seal():
                return completion.read_seal_status(selected,command,daemon_identity,docker=docker,
                    qualify_daemon=qualify_daemon,qualify_dispatch=qualify_dispatch,read_public_digest=read_digest)
            def before():
                qualify_virgin()
                return selected
            result=supervisor.run_selected_control_init(state,selected,capture,scope,owner_control=owner_control,
                observer_control_for=observer_for,qualify_owner_control=lambda:owner_control,
                qualify_observer_control=lambda:observer_bindings[0],sign_owner_request=dispatcher_key.sign,
                sign_observer_request=dispatcher_key.sign,clock=clock,qualify_before=before,qualify_target=lambda:target,
                qualify_dispatch=qualify_dispatch,qualify_capture=lambda:capture,qualify_owner=lambda:capture_owner,
                qualify_observer=lambda:scope,qualify_daemon=qualify_daemon,read_public_digest=read_digest,
                read_daemon=read_daemon,read_seal=read_seal,deadline=time.monotonic()+180)
            if len(result.ciphertext_sha256)!=6 or not (state/executor.COMPLETE).is_file():
                raise _deny()
            if any(_ready_pipe(pipe)!='returned' for pipe in connections):
                raise _deny()
            print('DISPOSABLE_SUPERVISED_NATIVE_INIT=PASS; exact six encrypted packets, daemon and signed seal completion; lab authority only')
            if lab is not None:
                from tests.integrations import fresh_supervised_unseal_fixture_5636 as unseal_lab
                unseal_lab.run_quorum(folder,nonce,state,dispatch,target,result,*lab,homes,docker,daemon_identity,qualify_daemon)
        finally:
            lingering=False
            for proc in workers:
                proc.join(5)
                if proc.is_alive():
                    proc.terminate()
                    proc.join(3)
                if proc.is_alive():
                    proc.kill()
                    proc.join(3)
                lingering=lingering or proc.is_alive()
            for pipe in connections:
                pipe.close()
            admission.PARENT=old_parent
            if lingering:
                raise _deny()
