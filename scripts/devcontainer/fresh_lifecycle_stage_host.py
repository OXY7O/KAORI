"""Host-side exact public stage review and create-only signing orchestration."""
from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

from scripts.devcontainer import fresh_lifecycle_decision as decision
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public


def _deny():
    return ValueError('Fresh installer stage review unqualified; preserve target')


def read_stage(folder, *, project, source, image, session_nonce, stage, now):
    if stage not in decision.STAGES:
        raise _deny()
    with delivery._locked(folder) as fd:
        delivery._not_refused(fd, stage)
        if os.path.lexists(folder / (stage + '.approval.json')):
            raise _deny()
        raw = delivery._read(fd, stage + '.request.json')
    data = json.loads(raw)
    binding = public.Binding(**data['binding'])
    if (binding.project, binding.source, binding.image) != (project, source, image):
        raise _deny()
    return decision.read_request(raw, binding=binding, session_nonce=session_nonce,
                                 request_nonce=data['request_nonce'], stage=stage, now=now)


def respond_stage(folder: Path, *, claim_dir: Path, project, source, image, session_nonce, stage, pin,
                  clock, check, inspect, approve, sign):
    """Recheck exact source and live native evidence around the real owner click.

    The independent inspector must return the fingerprint of the exact native
    request, not a caller-provided success flag. Signing happens only after a
    durable exclusive host-custody claim; a partial claim must not be retried.
    """
    try:
        if folder == claim_dir or folder.resolve(strict=True) == claim_dir.resolve(strict=True):
            raise _deny()
        args = dict(project=project, source=source, image=image, session_nonce=session_nonce, stage=stage)
        request = read_stage(folder, **args, now=clock())
        claim = f'fresh-lifecycle-{session_nonce}-{stage}.pending'
        def current():
            check()
            if read_stage(folder, **args, now=clock()) != request:
                raise _deny()
        def readback():
            current()
            if inspect(request) != request.fingerprint:
                raise _deny()
            current()
        with delivery._locked(claim_dir) as fd:
            if claim in os.listdir(fd):
                raise _deny()
        readback()
        if approve(request) != request.fingerprint:
            raise _deny()
        readback()
        with delivery._locked(claim_dir) as fd:
            record=public.canonical({'schema':'kaori.native_fresh_lifecycle.host_signing_attempt.v1',
                                     'binding':asdict(request.binding),'stage':request.stage,
                                     'request_sha256':request.fingerprint,**public.FLAGS})
            delivery._create(fd,claim,record)
            readback()
            wire=sign(decision.approval_payload(request,clock()))
            decision.verify_approval(wire,pin,request=request,now=clock())
            readback()
            if delivery._read(fd,claim)!=record:
                raise _deny()
            delivery.publish_approval(folder,request,pin,wire,now=clock())
        return request.fingerprint
    except Exception:
        raise _deny() from None
