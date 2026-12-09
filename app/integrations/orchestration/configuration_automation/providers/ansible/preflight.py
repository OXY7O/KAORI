"""Ansible consumer port for Infrastructure Automation-owned review and reservations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from flask import current_app, has_app_context

from app.common.kubespray_contracts import KubesprayPlanNotQualified, KubesprayReviewContext

if TYPE_CHECKING:
    from app.models.integration import IntegrationInstance
    from app.models.job import JobExecution

AUTOMATION_REVIEW_EXTENSION = 'kaori_ansible_automation_review'


class PlanReviewDispatch(Protocol):
    def __call__(self, connection: IntegrationInstance, *, user_id: int) -> tuple[JobExecution, bool]: ...


@dataclass(frozen=True, slots=True)
class AnsibleAutomationPort:
    review_context: Callable[[IntegrationInstance], KubesprayReviewContext]
    dispatch_plan_review: PlanReviewDispatch
    has_active_target_claim: Callable[[str], bool]


class AutomationReviewUnavailable(RuntimeError):
    """Missing or invalid application-scoped operational admission wiring."""


def require_automation_port() -> AnsibleAutomationPort:
    provider = current_app.extensions.get(AUTOMATION_REVIEW_EXTENSION) if has_app_context() else None
    if not isinstance(provider, AnsibleAutomationPort) or not all(
        callable(callback)
        for callback in (provider.review_context, provider.dispatch_plan_review, provider.has_active_target_claim)
    ):
        raise AutomationReviewUnavailable('Infrastructure Automation review admission is unavailable.')
    return provider


def committed_automation_review_context(connection: IntegrationInstance) -> KubesprayReviewContext:
    return require_automation_port().review_context(connection)


def dispatch_kubespray_plan_review(connection: IntegrationInstance, *, user_id: int) -> tuple[JobExecution, bool]:
    try:
        provider = require_automation_port()
    except AutomationReviewUnavailable:
        raise KubesprayPlanNotQualified('Infrastructure Automation review admission is unavailable.') from None
    return provider.dispatch_plan_review(connection, user_id=user_id)
