"""Exact reviewed, disabled combined technical source candidate (#4800).

Independent of the historical facts v1 source pin. Preparing a source-only
snapshot does not select a worker, register an operation, or confer authority.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_preflight_source import _ALLOWED_ORIGINS, _read_pinned_blob
from app.infrastructure_automation.source import AutomationPilotDenied, _git

TECHNICAL_CANDIDATE_SHA = '2acdce2bafd68ea8a63e806fa21909251a412aa8'
UPSTREAM_COMMIT = '9751ea6f63244e433a7a6263d9ecf381e57bb8e9'
TECHNICAL_OPERATION = 'linux.remote_preflight.technical.v4'
TECHNICAL_GROUP = 'kaori_technical_pilot'
TECHNICAL_MANIFEST = 'automation/technical_preflight_combined_candidate.json'
TECHNICAL_PLAYBOOK = 'ansible/playbooks/linux_technical_preflight_combined.yml'
TECHNICAL_PROFILE = 'kubernetes/self-managed/profiles/kubespray-v2.32.0-technical-v2.json'
TECHNICAL_POLICY = 'kubernetes/self-managed/profiles/kubespray-v2.32.0-technical-policy-v1.json'
_MODULES = (
    'ansible/playbooks/library/kaori_technical_observations.py',
    'ansible/playbooks/library/kaori_technical_prerequisites.py',
)
_EXPECTED_BLOBS = {
    TECHNICAL_MANIFEST: 'de8bd877bf132baa9c1062904e8cc6de730cce04',
    TECHNICAL_PLAYBOOK: '2f7430d766bff84aad56c9568b366366555dcaff',
    TECHNICAL_PROFILE: '6c1aa66a39803a6fb6a0a3a79b75e6df3b7ed519',
    TECHNICAL_POLICY: '551a5411014411b32b9d605e2518c6c8b46cc66a',
    _MODULES[0]: 'e5859b34a89172aa5f554cf84714c914c571f00c',
    _MODULES[1]: '8199cee01ce52d4b6bbebb9b8460db3c144edeeb',
    'ansible/ansible.cfg': '8373b2c91bc416cfd46c10069d12780d78e48f91',
    'execution-environments/requirements.txt': '1765812c981fc4bca9acd782a4f6584c7ce0e8bb',
}


@dataclass(frozen=True, slots=True)
class CombinedTechnicalSourceReview:
    revision: str
    fingerprint: str
    policy_blob: str
    profile_blob: str
    execution_authorized: bool = False
    mutation_authorized: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class CombinedTechnicalSourceSnapshot:
    root: Path
    review: CombinedTechnicalSourceReview
    execution_authorized: bool = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Technical preflight source review is unavailable or unqualified')


def _expected_manifest() -> dict[str, object]:
    return {
        'schema_version': 1,
        'kind': 'remote_technical_preflight_combined_source_candidate',
        'operation': TECHNICAL_OPERATION,
        'playbook': TECHNICAL_PLAYBOOK,
        'modules': list(_MODULES),
        'mode': 'read_only',
        'become': False,
        'execution_enabled': False,
        'mutation_authorized': False,
        'inventory': 'canonical_kaori_worker_generated',
        'limit': TECHNICAL_GROUP,
        'technical_profile': TECHNICAL_PROFILE,
        'technical_policy': TECHNICAL_POLICY,
        'target': {
            'environment': 'nonproduction',
            'allocation': 'existing_linux_hosts',
            'control_plane_count': 1,
            'worker_count': 2,
        },
        'observations_contract': 'linux.remote_preflight.technical_observations.v1',
        'prerequisites_contract': 'linux.remote_preflight.technical_prerequisites.v1',
        'coverage': 'same_attempt_facts_and_local_passive_observations_only',
        'facts_contract': 'linux.remote_preflight.facts.v1',
        'technical_policy_blob': _EXPECTED_BLOBS[TECHNICAL_POLICY],
        'technical_profile_blob': _EXPECTED_BLOBS[TECHNICAL_PROFILE],
    }


def combined_technical_source_fingerprint() -> str:
    """Correlation of the reviewed, fixed source material; not an attestation."""
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_technical_source_review.v1',
                'operation': TECHNICAL_OPERATION,
                'revision': TECHNICAL_CANDIDATE_SHA,
                'blobs': _EXPECTED_BLOBS,
            }
        )
    ).hexdigest()


def combined_technical_source_policy_blobs() -> tuple[str, str]:
    return _EXPECTED_BLOBS[TECHNICAL_PROFILE], _EXPECTED_BLOBS[TECHNICAL_POLICY]


def _disabled_policy(value: object, *, is_policy: bool) -> bool:
    return (
        isinstance(value, dict)
        and value.get('execution_enabled') is False
        and value.get('mutation_authorized') is False
        and isinstance(value.get('upstream'), dict)
        and value['upstream'].get('commit') == UPSTREAM_COMMIT
        and (
            not is_policy
            or (
                value.get('full_preflight_verified') is False
                and isinstance(value.get('scope'), dict)
                and value['scope'].get('mode') == 'passive_local_observations_only'
            )
        )
    )


def _review_bytes(source_path: str) -> tuple[CombinedTechnicalSourceReview, dict[str, bytes]]:
    try:
        root = Path(source_path).resolve(strict=True)
        if (
            not root.is_dir()
            or _git(root, 'rev-parse', '--show-toplevel') != str(root)
            or _git(root, 'remote', 'get-url', 'origin') not in _ALLOWED_ORIGINS
            or _git(root, 'rev-parse', 'HEAD') != TECHNICAL_CANDIDATE_SHA
            or _git(root, 'status', '--porcelain', '--untracked-files=all')
        ):
            raise _deny()
        contents = {name: _read_pinned_blob(root, name, pin) for name, pin in _EXPECTED_BLOBS.items()}
        manifest = json.loads(contents[TECHNICAL_MANIFEST])
        if (
            canonical_statement(manifest) != canonical_statement(_expected_manifest())
            or not _disabled_policy(json.loads(contents[TECHNICAL_PROFILE]), is_policy=False)
            or not _disabled_policy(json.loads(contents[TECHNICAL_POLICY]), is_policy=True)
        ):
            raise _deny()
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        raise _deny() from exc
    return CombinedTechnicalSourceReview(
        TECHNICAL_CANDIDATE_SHA,
        combined_technical_source_fingerprint(),
        _EXPECTED_BLOBS[TECHNICAL_POLICY],
        _EXPECTED_BLOBS[TECHNICAL_PROFILE],
    ), contents


def review_combined_technical_source_candidate(source_path: str) -> CombinedTechnicalSourceReview:
    return _review_bytes(source_path)[0]


@contextmanager
def prepare_combined_technical_source_candidate(source_path: str) -> Iterator[CombinedTechnicalSourceSnapshot]:
    review, contents = _review_bytes(source_path)
    with TemporaryDirectory(prefix='kaori-combined-technical-source-') as directory:
        root = Path(directory)
        try:
            root.chmod(0o700)
            for filename, content in contents.items():
                path = root / filename
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                for parent in path.parents:
                    if parent == root:
                        break
                    parent.chmod(0o700)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(content)
                if _read_pinned_blob(root, filename, _EXPECTED_BLOBS[filename]) != content:
                    raise _deny()
        except (OSError, ValueError, TypeError, RuntimeError):
            raise _deny() from None
        yield CombinedTechnicalSourceSnapshot(root, review)
