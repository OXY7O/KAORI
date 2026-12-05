"""Registered provider-origin case read adapters.

Registration is implementation coverage, not provider admission,
authorization, runtime readiness or lifecycle activation.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from flask.typing import ResponseReturnValue

from app.access.scope_policy import ScopeAdmission, evaluate_exact_vault_instance_case_scope
from app.intelligence.alert_intelligence.vault_case_workspace import (
    read_scoped_vault_cases,
    vault_case_details_response,
)


@dataclass(frozen=True, slots=True)
class ProviderCaseAdapter:
    label: str
    permission: str
    authorize: Callable[..., ScopeAdmission]
    read: Callable[..., dict[str, Any]]
    detail: Callable[..., ResponseReturnValue]


_ADAPTERS = {
    'secrets_pki': {
        'vault': ProviderCaseAdapter(
            'HashiCorp Vault',
            'secrets_pki.view',
            evaluate_exact_vault_instance_case_scope,
            read_scoped_vault_cases,
            vault_case_details_response,
        ),
    },
}


def is_provider_case_domain(domain: str) -> bool:
    return domain in _ADAPTERS


def registered_provider_case_adapters() -> frozenset[tuple[str, str]]:
    """Implementation registry only; does not establish source/runtime qualification."""
    return frozenset((domain, provider) for domain, adapters in _ADAPTERS.items() for provider in adapters)
