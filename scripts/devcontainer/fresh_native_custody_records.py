"""Standard-library fresh-cohort completion boundary for historical custody readers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess

from scripts.devcontainer.portable_docker import ROOT
from scripts.devcontainer.portable_worker_custody_setup import (
    RELATIVE,
    RUNTIME_RELATIVE,
    TECHNICAL_RELATIVE,
    _read_private,
)
from scripts.devcontainer.technical_custody_public import qualify_public_handoff

PREPARATION_CLAIM = 'fresh-custody-preparation.json'
PROVISION_CLAIM = 'fresh-custody-provision.json'
NATIVE_PENDING = 'fresh-custody-native-pending.json'
NATIVE_LEASE = 'fresh-custody-native-lease.json'
PUBLICATION_PENDING = 'fresh-custody-publication.pending'
PUBLICATION_VERIFIED = 'fresh-custody-publication.verified'
GROUPS = (RELATIVE, RUNTIME_RELATIVE, TECHNICAL_RELATIVE)


def _deny():
    return ValueError('Fresh native custody cohort not completely published; preserve target')


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def preparation_record(binding):
    return _canonical(
        {
            'schema': 'kaori.native_fresh_custody.preparation.v1',
            'binding': binding,
            'execution_authorized': False,
            'mutation_authorized': False,
            'provider_registration_authorized': False,
        }
    )


def provision_claim(binding, fingerprint):
    if type(fingerprint) is not str or re.fullmatch(r'[a-f0-9]{64}', fingerprint) is None:
        raise _deny()
    return _canonical(
        {
            'schema': 'kaori.native_fresh_custody.provision_claim.v1',
            'binding': binding,
            'cohort_fingerprint': fingerprint,
            'execution_authorized': False,
            'mutation_authorized': False,
            'provider_registration_authorized': False,
        }
    )


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def publication_record(binding, cohort_fingerprint, intakes, handoffs):
    if type(intakes) is not tuple or type(handoffs) is not tuple or len(intakes) != 3 or len(handoffs) != 3:
        raise _deny()
    looks = []
    for i, (intake, proof) in enumerate(zip(intakes, handoffs, strict=True)):
        value = qualify_public_handoff(
            intake,
            proof,
            project=binding['project'],
            cluster=binding['cluster'],
            source=binding['source'],
            image=binding['image'],
            runtime=i == 1,
            technical=i == 2,
        )
        looks.append(value)
    if (
        len({root for item in looks for root in item.roots}) != 10
        or len({w for item in looks for w in item.workloads}) != 10
    ):
        raise _deny()
    expected = _digest(
        _canonical(
            {
                'schema': 'kaori.native_fresh_custody.cohort.v1',
                'binding': binding,
                'intakes': [{'sha256': item.intake_sha256, 'plan': item.plan_fingerprint} for item in looks],
                'execution_authorized': False,
                'mutation_authorized': False,
                'provider_registration_authorized': False,
            }
        )
    )
    if expected != cohort_fingerprint:
        raise _deny()
    return _canonical(
        {
            'schema': 'kaori.native_fresh_custody.publication.v1',
            'binding': binding,
            'cohort_fingerprint': cohort_fingerprint,
            'intake_sha256': [_digest(i) for i in intakes],
            'handoff_sha256': [_digest(p) for p in handoffs],
            'initial_root_retired': True,
            'native_proxy_registered': True,
            'recovery_verified': True,
            'execution_authorized': False,
            'mutation_authorized': False,
            'provider_registration_authorized': False,
        }
    )


def require_completed_fresh_custody(state, project, cluster, source, image):
    """Legacy histories unchanged; fresh partial cohorts cannot qualify prior custody."""
    try:
        if not os.path.lexists(state / PREPARATION_CLAIM):
            if any(
                os.path.lexists(state / name)
                for name in (PROVISION_CLAIM, NATIVE_PENDING, NATIVE_LEASE, PUBLICATION_PENDING, PUBLICATION_VERIFIED)
            ):
                raise _deny()
            return
        initial = _read_private(state / PREPARATION_CLAIM, 4096)
        binding = json.loads(initial)['binding']
        if (
            type(binding) is not dict
            or set(binding) != {'project', 'cluster', 'source', 'image'}
            or (binding['project'], binding['cluster'], binding['image']) != (project, cluster, image)
            or re.fullmatch(r'[a-f0-9]{40}', binding['source']) is None
            or initial != preparation_record(binding)
        ):
            raise _deny()
        if binding['source'] != source:
            subprocess.run(
                ['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', binding['source'], source],
                check=True,
                timeout=15,
            )
        verified = _read_private(state / PUBLICATION_VERIFIED, 4096)
        if _read_private(state / PUBLICATION_PENDING, 4096) != verified:
            raise _deny()
        intakes = tuple(_read_private(state / relative / 'intake.json', 16384) for relative in GROUPS)
        handoffs = tuple(_read_private(state / relative / 'output' / 'public-pins.json', 16384) for relative in GROUPS)
        fingerprint = json.loads(verified)['cohort_fingerprint']
        if (
            _read_private(state / PROVISION_CLAIM, 4096) != provision_claim(binding, fingerprint)
            or publication_record(binding, fingerprint, intakes, handoffs) != verified
        ):
            raise _deny()
        if (
            _read_private(state / PREPARATION_CLAIM, 4096) != initial
            or _read_private(state / PUBLICATION_VERIFIED, 4096) != verified
        ):
            raise _deny()
    except Exception:
        raise _deny() from None
