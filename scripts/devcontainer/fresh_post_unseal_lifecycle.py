"""Selected post-unseal native lifecycle, authorized through protected root sink.

Uses the encrypted prefix, existing protected credential consumer, and
independently qualified native provision/retirement callbacks. This is not
the stock launcher; actual command/readback adapters must be admitted.
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from hashlib import sha256

from scripts.devcontainer import fresh_installer_consumer as consumer
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_root_sink as root

PHASES=('startup-schema','administrator','recovery-enrollment','pre-retirement-proof','root-retirement','post-retirement-proof')
PENDING='fresh-post-unseal.pending.json'


def _deny():
    return ValueError('Post-unseal selected lifecycle unqualified; preserve target without retry')


@dataclass(frozen=True,slots=True)
class StageReceipt:
    cluster_id: str
    phase: str
    receipt_sha256: str


def completion(scope,receipts):
    if (
        type(receipts) is not tuple or len(receipts)!=len(PHASES)
        or any(type(value) is not StageReceipt or (value.cluster_id,value.phase)!=(scope.cluster_id,phase)
               or not re.fullmatch(r'[a-f0-9]{64}',value.receipt_sha256)
               for phase,value in zip(PHASES,receipts,strict=True))
        or len({value.receipt_sha256 for value in receipts})!=len(PHASES)
    ):
        raise _deny()
    return root.RootCompletion(scope.cluster_id,*(value.receipt_sha256 for value in receipts))


def perform_root_lifecycle(protected,scope,material,*,build_consumer,provision_schema,retire_root,qualify_stage):
    """Fixed six phases; root is wiped immediately after separate retirement proof."""
    receipts=[]
    records={}
    try:
        if type(protected) is not root.ProtectedRootSink or protected.scope!=scope or type(material) is not bytearray or not material:
            raise _deny()
        prefix=protected.prefix()
        state=protected.state
        def current():
            if protected.prefix()!=prefix or any(qualify_stage(value.phase)!=value for value in receipts):
                raise _deny()

        def records_current(fd,pending=None):
            names=set(os.listdir(fd))
            if {name for name in names if name.startswith('fresh-post-unseal-') and name.endswith('.verified')}!=set(records):
                raise _deny()
            if any(delivery._read(fd,name)!=raw for name,raw in records.items()):
                raise _deny()
            if (pending is None and PENDING in names) or (pending is not None and delivery._read(fd,PENDING)!=pending):
                raise _deny()

        def step(phase,operation):
            if PHASES[len(receipts)]!=phase:
                raise _deny()
            current()
            attempt=public.canonical({'schema':'kaori.post_unseal.attempt.v1',
                'scope_sha256':protected.scope_sha256,'phase':phase,**public.FLAGS})
            with delivery._locked(state) as fd:
                records_current(fd)
                delivery._create(fd,PENDING,attempt)
            current()
            with delivery._locked(state) as fd:
                records_current(fd,pending=attempt)
            result=operation()
            value=qualify_stage(phase)
            if (
                type(value) is not StageReceipt or (value.cluster_id,value.phase)!=(scope.cluster_id,phase)
                or not re.fullmatch(r'[a-f0-9]{64}',value.receipt_sha256)
                or value.receipt_sha256 in {x.receipt_sha256 for x in receipts}
                or (result is not None and result!=value)
            ):
                raise _deny()
            current()
            if qualify_stage(phase)!=value:
                raise _deny()
            name=f'fresh-post-unseal-{phase}.verified'
            raw=public.canonical({'schema':'kaori.post_unseal.verified.v1',
                'attempt_sha256':sha256(attempt).hexdigest(),'receipt':asdict(value),**public.FLAGS})
            with delivery._locked(state) as fd:
                records_current(fd,pending=attempt)
                delivery._create(fd,name,raw)
                records[name]=raw
                records_current(fd,pending=attempt)
            current()
            if qualify_stage(phase)!=value:
                raise _deny()
            with delivery._locked(state) as fd:
                records_current(fd,pending=attempt)
                os.unlink(PENDING,dir_fd=fd)
                os.fsync(fd)
            receipts.append(value)

        step('startup-schema',lambda:provision_schema(scope,material))
        channel=build_consumer(prefix)
        if (
            type(channel) is not consumer.NativeCredentialConsumer or channel._encrypted_prefix!=prefix
            or channel._state!=state or channel._cluster!=scope.cluster_id or channel._sequence.index!=5
        ):
            raise _deny()
        step('administrator',channel.administrator)
        step('recovery-enrollment',lambda:channel.enroll_recovery(material))
        step('pre-retirement-proof',lambda:channel.prove_recovery('pre-retirement-proof'))
        step('root-retirement',lambda:retire_root(scope,material))
        material[:]=b'\0'*len(material)
        step('post-retirement-proof',lambda:channel.prove_recovery('post-retirement-proof'))
        if not channel.complete_all:
            raise _deny()
        current()
        return completion(scope,tuple(receipts))
    except Exception:
        raise _deny() from None
    finally:
        if type(material) is bytearray:
            material[:]=b'\0'*len(material)
