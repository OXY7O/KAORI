"""Automation-owned read-only projection for the Ansible Integration workspace."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.infrastructure_automation.kubernetes.committed_preflight import committed_kubespray_preflight
from app.infrastructure_automation.kubernetes.execution_compatibility import assess_kubespray_execution_compatibility
from app.infrastructure_automation.kubernetes.plan_currentness import committed_kubespray_plan_currentness

if TYPE_CHECKING:
    from app.integrations.orchestration.configuration_automation.providers.ansible.preflight import (
        KubesprayReviewContext,
    )
    from app.models.integration import IntegrationInstance


def build_ansible_review_context(connection: IntegrationInstance) -> KubesprayReviewContext:
    preflight = committed_kubespray_preflight(connection)
    return {
        'kubespray_preflight': preflight.presentation(),
        'kubespray_execution_compatibility': assess_kubespray_execution_compatibility(
            connection, preflight
        ).presentation(),
        'kubespray_plan_currentness': committed_kubespray_plan_currentness(
            connection, preflight=preflight
        ).presentation(),
    }
