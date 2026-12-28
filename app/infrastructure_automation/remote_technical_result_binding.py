"""Separate exact candidate technical observation attempt binding.

A facts v1 key or operation cannot become technical-result authority. An
internal future transaction owner must independently derive all references;
this binding is only cryptographic correlation, not one-time consumption.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    TECHNICAL_OPERATION,
    UPSTREAM_COMMIT,
    technical_source_fingerprint,
    technical_source_policy_blobs,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.platform_operations.jobs.fingerprint import payload_fingerprint

TECHNICAL_RESULT_OPERATION = 'automation_kubespray_technical_observations'
_HEX = re.compile(r'[a-f0-9]{64}')
_EE = re.compile(r'sha256:[a-f0-9]{64}')


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Technical result binding is unavailable or unqualified')


def technical_targets_fingerprint(targets: tuple[RemoteFactsTarget, ...]) -> str:
    expected = _qualified_targets(targets)
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.technical_targets.v1',
                'members': [
                    {'alias': alias, 'asset_id': expected[alias].asset_id, 'role': expected[alias].role}
                    for alias in sorted(expected)
                ],
            }
        )
    ).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalResultBinding:
    job_public_id: str
    actor_id: int
    connection_id: int
    attempt_nonce: str
    source_review_fingerprint: str
    worker_review_fingerprint: str
    target_review_fingerprint: str
    runtime_evidence_fingerprint: str
    attempt_authority_fingerprint: str
    host_registry_fingerprint: str
    host_access_fingerprint: str
    inventory_store_binding: str
    ee_digest: str
    targets_fingerprint: str

    def parameters(self) -> dict[str, object]:
        references = {
            'attempt_nonce': self.attempt_nonce,
            'source_review_fingerprint': self.source_review_fingerprint,
            'worker_review_fingerprint': self.worker_review_fingerprint,
            'target_review_fingerprint': self.target_review_fingerprint,
            'runtime_evidence_fingerprint': self.runtime_evidence_fingerprint,
            'attempt_authority_fingerprint': self.attempt_authority_fingerprint,
            'host_registry_fingerprint': self.host_registry_fingerprint,
            'host_access_fingerprint': self.host_access_fingerprint,
            'inventory_store_binding': self.inventory_store_binding,
            'targets_fingerprint': self.targets_fingerprint,
        }
        if (
            type(self.actor_id) is not int
            or self.actor_id <= 0
            or type(self.connection_id) is not int
            or self.connection_id <= 0
            or any(type(value) is not str or _HEX.fullmatch(value) is None for value in references.values())
            or self.source_review_fingerprint != technical_source_fingerprint()
            or type(self.ee_digest) is not str
            or _EE.fullmatch(self.ee_digest) is None
        ):
            raise _deny()
        profile, policy = technical_source_policy_blobs()
        return {
            'schema_version': 1,
            'operation': TECHNICAL_RESULT_OPERATION,
            'source_operation': TECHNICAL_OPERATION,
            'environment': 'development',
            'scope': 'self_managed_existing_linux_hosts',
            'actor_id': self.actor_id,
            'connection_id': self.connection_id,
            'source_revision': TECHNICAL_CANDIDATE_SHA,
            'upstream_kubespray_commit': UPSTREAM_COMMIT,
            'technical_profile_blob': profile,
            'technical_policy_blob': policy,
            'execution_environment_digest': self.ee_digest,
            **references,
            'execution_authorized': False,
            'mutation_authorized': False,
        }

    def statement(self) -> dict[str, object]:
        try:
            if type(self.job_public_id) is not str or str(UUID(self.job_public_id)) != self.job_public_id:
                raise _deny()
            parameters = self.parameters()
            return {
                'job_public_id': self.job_public_id,
                'parameter_fingerprint': payload_fingerprint(parameters),
                **parameters,
            }
        except (TypeError, ValueError) as exc:
            raise _deny() from exc
