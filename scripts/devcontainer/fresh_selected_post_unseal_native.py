"""Guarded native root-bearing phases for the selected encrypted installer.

This is a continuation adapter, not a stock launcher or an enrollment
mechanism. The native caller retains both canonical lifecycle locks. Every
phase needs the exact accepted root prefix and ordered committed evidence.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_installer_consumer as consumer
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_root_sink as root
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from scripts.devcontainer import fresh_post_unseal_lifecycle as lifecycle
from scripts.devcontainer import fresh_preinit_decision as preinit

ROOT=Path(__file__).resolve().parents[2]
ROOT_PHASES=('startup-schema','root-retirement')


def _deny():
    return ValueError('Selected native post-unseal phase unqualified; preserve target and independent custody')


def _digest(value):
    return sha256(value).hexdigest()


def _sha(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}',value) is not None


def _json(raw):
    value=json.loads(raw)
    if type(value) is not dict or public.canonical(value)!=raw:
        raise _deny()
    return value


def read_scope(raw):
    try:
        if type(raw) is not bytes or not 0<len(raw)<=8192:
            raise _deny()
        fields=_json(raw)
        unseal=fields['unseal']
        binding=preinit.PreInitBinding(**unseal['binding'])
        ready=unseal['readiness']
        readiness=admission.EscrowReadiness(**(ready|{'binding':preinit.PreInitBinding(**ready['binding']),
            'share_recipient_sha256':tuple(ready['share_recipient_sha256'])}))
        selected=quorum.UnsealScope(**(unseal|{'binding':binding,'readiness':readiness,'quorum':tuple(unseal['quorum'])}))
        scope=root.RootScope(**(fields|{'unseal':selected,'owner':identity.Principal(**fields['owner']),
            'sink_receipt_sha256':tuple(fields['sink_receipt_sha256'])}))
        root._valid(scope)
        if not preinit._valid(binding) or readiness.binding!=binding or public.canonical(asdict(scope))!=raw:
            raise _deny()
        return scope
    except Exception:
        raise _deny() from None


@dataclass(frozen=True,slots=True)
class PhaseBinding:
    cluster_id: str
    phase: str
    scope_sha256: str
    attempt_sha256: str
    root_pending_sha256: str
    root_accepted_sha256: str


def _attempt(digest,phase):
    return public.canonical({'schema':'kaori.post_unseal.attempt.v1','scope_sha256':digest,'phase':phase,**public.FLAGS})


def qualify_phase(state,scope,phase):
    """Public guard only; re-read exact root and sequential stage receipts."""
    try:
        root._valid(scope)
        if phase not in ROOT_PHASES or state!=admission.PARENT/scope.unseal.binding.project or state.resolve(strict=True)!=state:
            raise _deny()
        digest=_digest(public.canonical(asdict(scope)))
        with delivery._locked(state) as fd:
            names=set(os.listdir(fd))
            if root.REFUSED in names or root.COMPLETE in names or delivery._read(fd,root.LAUNCH)!=root.launcher_wire(scope):
                raise _deny()
            root.verify_bootstrap_records(fd,scope)
            pending=delivery._read(fd,root.PENDING)
            accepted=delivery._read(fd,root.ACCEPTED)
            parent=_json(pending)
            result=_json(accepted)
            value=parent.get('delivery',{})
            if (parent!= {'schema':'kaori.native_root.pending.v1','scope_sha256':digest,'delivery':value,
                    'owner_enrollment_sha256':scope.owner.enrollment_sha256,'peer_receipt_sha256':parent.get('peer_receipt_sha256'),**public.FLAGS}
                    or set(value)!={'challenge_sha256','sink_ref','slot'} or value.get('slot')!=6
                    or not all(_sha(v) for v in (value.get('challenge_sha256'),value.get('sink_ref'),parent.get('peer_receipt_sha256')))
                    or result!={'schema':'kaori.native_root.accepted.v1','pending_sha256':_digest(pending),
                        'external_committed_sha256':result.get('external_committed_sha256'),**public.FLAGS}
                    or not _sha(result.get('external_committed_sha256'))):
                raise _deny()
            attempt=_attempt(digest,phase)
            if delivery._read(fd,lifecycle.PENDING)!=attempt:
                raise _deny()
            expected=lifecycle.PHASES[:lifecycle.PHASES.index(phase)]
            if {name for name in names if name.startswith('fresh-post-unseal-') and name.endswith('.verified')}!={
                    f'fresh-post-unseal-{previous}.verified' for previous in expected}:
                raise _deny()
            seen=set()
            for previous in expected:
                raw=delivery._read(fd,f'fresh-post-unseal-{previous}.verified')
                row=_json(raw)
                evidence=row.get('receipt',{})
                if (row!={'schema':'kaori.post_unseal.verified.v1','attempt_sha256':_digest(_attempt(digest,previous)),
                        'receipt':evidence,**public.FLAGS}
                        or set(evidence)!={'cluster_id','phase','receipt_sha256'}
                        or (evidence.get('cluster_id'),evidence.get('phase'))!=(scope.cluster_id,previous)
                        or not _sha(evidence.get('receipt_sha256')) or evidence['receipt_sha256'] in seen):
                    raise _deny()
                seen.add(evidence['receipt_sha256'])
            if phase=='startup-schema':
                if {consumer.SESSION,consumer.PENDING,consumer.CLUSTER_BINDING}.intersection(names):
                    raise _deny()
            else:
                from scripts.devcontainer import fresh_credential_announcement as mailbox
                prefix=mailbox.EncryptedPrefix(scope.unseal.binding.project,scope.unseal.binding.source,
                    scope.unseal.readiness.session_nonce,scope.cluster_id,digest,scope.unseal.custody_complete_sha256,
                    scope.quorum_complete_sha256,_digest(pending),_digest(accepted))
                record=delivery._read(fd,consumer.SESSION)
                expected_session=public.canonical({'schema':'kaori.fresh_consumer.session.v1',
                    'project':prefix.project,'source':prefix.source,
                    'preinit_binding_sha256':_digest(public.canonical(asdict(scope.unseal.binding))),
                    'session_nonce':prefix.session_nonce,'encrypted_prefix_sha256':_digest(mailbox.prefix_wire(prefix)),**public.FLAGS})
                if record!=expected_session or consumer.PENDING in names:
                    raise _deny()
                cluster=delivery._read(fd,consumer.CLUSTER_BINDING)
                if cluster!=public.canonical({'schema':'kaori.fresh_consumer.cluster_binding.v1',
                    'session_sha256':_digest(record),'cluster':scope.cluster_id,
                    'provider_container':scope.unseal.binding.provider_container,
                    'provider_image':scope.unseal.binding.provider_image,**public.FLAGS}):
                    raise _deny()
                phases=('initial-custody','administrator','recovery-enrollment','pre-retirement-proof')
                if {name for name in names if name.startswith('fresh-credential-consumer-') and name.endswith('.verified')}!={
                        f'fresh-credential-consumer-{p}.verified' for p in phases}:
                    raise _deny()
                initial=public.canonical({'schema':'kaori.fresh_consumer.encrypted_custody.v2',
                    'encrypted_prefix_sha256':_digest(mailbox.prefix_wire(prefix)),
                    'plaintext_share_delivery':False,**public.FLAGS})
                if delivery._read(fd,'fresh-credential-consumer-initial-custody.verified')!=initial:
                    raise _deny()
                for previous,first in zip(phases[1:],(6,7,8),strict=True):
                    attempt_previous=public.canonical({'schema':'kaori.fresh_consumer.attempt.v1',
                        'session_sha256':_digest(record),'phase':previous,'first_sequence':first,
                        'cluster_binding_sha256':_digest(cluster),**public.FLAGS})
                    verified=public.canonical({'schema':'kaori.fresh_consumer.completion.v1',
                        'attempt_sha256':_digest(attempt_previous),'phase':previous,**public.FLAGS})
                    if delivery._read(fd,f'fresh-credential-consumer-{previous}.verified')!=verified:
                        raise _deny()
            return PhaseBinding(scope.cluster_id,phase,digest,_digest(attempt),_digest(pending),_digest(accepted))
    except Exception:
        raise _deny() from None


class SelectedRootCommand:
    """Fixed root-only command using the canonical shell phase and inherited locks.

    External independent completion readback remains mandatory. A successful
    child exit or printed status alone cannot advance the selected lifecycle.
    """
    def __init__(self,protected,*,qualify_stopped):
        if type(protected) is not root.ProtectedRootSink or not callable(qualify_stopped):
            raise _deny()
        self.protected=protected
        self.qualify_stopped=qualify_stopped

    def run(self,scope,material,phase):
        frame=None
        try:
            if (scope!=self.protected.scope or phase not in ROOT_PHASES
                    or type(material) is not bytearray or re.fullmatch(rb'[!-~]{1,1024}',material) is None):
                raise _deny()
            prefix=self.protected.prefix()
            state=self.protected.state
            guard=qualify_phase(state,scope,phase)
            wire=public.canonical(asdict(scope)).hex()
            command=['bash',str(ROOT/'scripts/devcontainer/lifecycle.sh'),'native-selected-post-unseal-step',
                scope.unseal.binding.project,phase,scope.cluster_id,wire]
            frame=bytearray(material)
            frame.extend(b'\n')
            if self.protected.prefix()!=prefix or qualify_phase(state,scope,phase)!=guard:
                raise _deny()
            result=subprocess.run(command,input=frame,pass_fds=(7,8,9),stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,check=False,shell=False,timeout=180)
            if result.returncode!=0:
                raise _deny()
            observed=self.qualify_stopped(guard)
            if (type(observed) is not lifecycle.StageReceipt or (observed.cluster_id,observed.phase)!=(scope.cluster_id,phase)
                    or not _sha(observed.receipt_sha256) or self.qualify_stopped(guard)!=observed
                    or self.protected.prefix()!=prefix or qualify_phase(state,scope,phase)!=guard):
                raise _deny()
            return observed
        except Exception:
            raise _deny() from None
        finally:
            if frame is not None:
                frame[:]=b'\0'*len(frame)

    def provision_schema(self,scope,material):
        return self.run(scope,material,'startup-schema')

    def retire_root(self,scope,material):
        return self.run(scope,material,'root-retirement')



def perform_selected_root_lifecycle(protected,scope,material,*,build_consumer,qualify_stage,qualify_stopped):
    """Compose the existing six-phase protected lifecycle with the fixed native adapter."""
    command=SelectedRootCommand(protected,qualify_stopped=qualify_stopped)
    return lifecycle.perform_root_lifecycle(protected,scope,material,build_consumer=build_consumer,
        provision_schema=command.provision_schema,retire_root=command.retire_root,qualify_stage=qualify_stage)


def qualify_runtime(state,scope,phase):
    """Reuse canonical native identity checks, allowing only the prepared workspace."""
    from scripts.devcontainer import fresh_lifecycle_stage_native as stage
    from scripts.devcontainer import fresh_preinit_native as native
    from scripts.devcontainer.portable_worker_custody_setup import _read_private

    binding=scope.unseal.binding
    project=binding.project
    native._locks(state,project,independent=False)
    if (os.geteuid()!=1000 or os.getenv('KAORI_PORTABLE_PROJECT')!=project
            or stage._run('git','rev-parse','HEAD')!=binding.source
            or stage._run('git','status','--porcelain','--untracked-files=all')
            or _read_private(state/'prepared-source',128)!=(binding.source+'\n').encode('ascii')
            or _read_private(state/'install-mode',32)!=b'native\n'
            or _read_private(state.parent/'.portable-bindings'/project,65).decode('ascii').removesuffix('\n')!=binding.identity):
        raise _deny()
    stage._file(state/'native-preinit',0)
    operator='kaori-portable-operator-'+project.rsplit('-',1)[1]
    if (stage._run('docker','inspect','--type','container','--format','{{.Id}}|{{.Image}}|{{.State.Running}}',operator)
            !=binding.operator_container+'|'+binding.operator_image+'|true'
            or binding.operator_container[:12]!=socket.gethostname()
            or stage._run('docker','image','inspect','--format','{{index .Config.Labels "org.opencontainers.image.revision"}}',binding.operator_image)!=binding.source):
        raise _deny()
    if (native._service(project,'secret-store')!=(binding.provider_container,binding.provider_image)
            or native._service(project,'db')!=(binding.database_container,binding.database_image)):
        raise _deny()
    native._pinned_provider(binding.provider_image)
    ca=native._public_ca(state,binding.provider_container)
    if ca!=binding.provider_ca_sha256:
        raise _deny()
    native._provider_config(project,binding.provider_container,binding.provider_image,ca)
    services=stage._run('docker','ps','--filter','label=com.docker.compose.project='+project,
        '--format','{{.Label "com.docker.compose.service"}}').splitlines()
    ready=state/'native-schema-ready'
    selected={'db','redis','secret-store'}
    if os.path.lexists(ready):
        if _read_private(ready,128)!=(binding.source+' '+scope.cluster_id+'\n').encode('ascii'):
            raise _deny()
        selected.add('workspace')
    elif phase!='startup-schema':
        raise _deny()
    if len(services)!=len(set(services)) or set(services)!=selected:
        raise _deny()
    redis=stage._cid(project,'redis')
    if 'workspace' not in selected:
        native._network(project,binding.provider_container,binding.database_container,redis)
    else:
        workspace=stage._cid(project,'workspace')
        netraw=stage._run('docker','network','inspect','--format','{{.Id}}|{{json .Labels}}|{{json .Containers}}',project+'_default')
        netid,labels,containers=netraw.split('|',2)
        if (re.fullmatch(r'[a-f0-9]{64}',netid) is None or json.loads(labels).get('com.docker.compose.project')!=project
                or set(json.loads(containers))!={workspace,redis,binding.database_container,binding.provider_container}):
            raise _deny()
        for identifier,alias in ((workspace,'workspace'),(redis,'redis'),(binding.database_container,'db'),(binding.provider_container,'secret-store')):
            networks=json.loads(stage._run('docker','inspect','--format','{{json .NetworkSettings.Networks}}',identifier))
            name=project+'_default'
            if (set(networks)!={name} or networks[name]['NetworkID']!=netid
                    or set(networks[name]['Aliases']) & selected!={alias}):
                raise _deny()
    status,rc=native._provider_status(binding.provider_container)
    observation=quorum.seal_observation(binding,status,rc)
    if observation.sealed or observation.cluster_id!=scope.cluster_id:
        raise _deny()
    native._locks(state,project,independent=False)
    return observation


def main():

    try:
        if len(sys.argv)!=6 or sys.argv[1]!='guard' or len(sys.argv[5])>16384:
            raise _deny()
        project,phase,cluster=sys.argv[2:5]
        scope=read_scope(bytes.fromhex(sys.argv[5]))
        if ((scope.unseal.binding.project,scope.cluster_id)!=(project,cluster)
                or os.getenv('KAORI_PORTABLE_PROJECT')!=project):
            raise _deny()
        state=admission.PARENT/project
        qualify_phase(state,scope,phase)
        qualify_runtime(state,scope,phase)
        qualify_phase(state,scope,phase)
        print('SELECTED_NATIVE_POST_UNSEAL_GUARD=PASS')
    except Exception:
        raise SystemExit('SELECTED_NATIVE_POST_UNSEAL_GUARD=REFUSED') from None


if __name__=='__main__':
    main()
