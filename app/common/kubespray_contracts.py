"""Shared immutable Kubespray source and review-admission contracts.

Infrastructure Automation owns the reviewed profile and its qualification
semantics. Git transport and connection presentation consume these same
pure values without importing the operational execution domain.
"""

from __future__ import annotations

from typing import Any, TypedDict

KUBESPRAY_COMMIT = '9751ea6f63244e433a7a6263d9ecf381e57bb8e9'
KUBESPRAY_RELEASE = 'v2.32.0'
REPOSITORY = 'OXY7O/kaori-operations'
# Independently reviewed non-executable profile, merged upstream in PR #6.
SOURCE_CANDIDATE_SHA = '63db48309cbb6d261c27cf54f60bfe885a21f770'
PROFILE_KEY = 'kubernetes_lifecycle'
ANSIBLE_CORE_VERSION = '2.19.15'
ANSIBLE_RUNNER_VERSION = '2.4.3'


class KubesprayReviewContext(TypedDict):
    kubespray_preflight: dict[str, Any]
    kubespray_execution_compatibility: dict[str, Any]
    kubespray_plan_currentness: dict[str, Any]


def committed_source_state(metadata: object) -> str:
    """Return checked, blocked or not_checked from exact committed source evidence."""
    metadata = metadata if isinstance(metadata, dict) else {}
    evidence = metadata.get('source_validation')
    evidence = evidence if isinstance(evidence, dict) else {}
    observed = str(evidence.get('status') or '').strip()
    matches_source = (
        evidence.get('repository') == metadata.get('source_repository') == REPOSITORY
        and evidence.get('revision') == metadata.get('source_sha') == SOURCE_CANDIDATE_SHA
        and evidence.get('profile_key') == metadata.get('profile_key') == PROFILE_KEY
        and evidence.get('checked_files') == 5
        and evidence.get('operation_authorized') is False
        and metadata.get('ansible_core_version') == ANSIBLE_CORE_VERSION
        and metadata.get('ansible_runner_version') == ANSIBLE_RUNNER_VERSION
        and metadata.get('kubespray_release') == KUBESPRAY_RELEASE
    )
    checked = observed == 'source_checked' and matches_source
    blocked = observed in {'blocked', 'rejected', 'failed'} or (observed == 'source_checked' and not checked)
    return 'checked' if checked else ('blocked' if blocked else 'not_checked')


def connection_resource(connection_id: int) -> str:
    return f'kubespray:connection:{connection_id}'


class KubesprayPlanNotQualified(ValueError):
    """No usable current source, target, worker evidence, or review plan exists."""
