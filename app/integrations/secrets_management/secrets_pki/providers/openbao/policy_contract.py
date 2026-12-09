"""Shared exact OpenBao policy and AppRole qualification primitives.

No bootstrap execution, token issuance or retirement.
"""

from __future__ import annotations

from typing import Any


def _policy(*rules: tuple[str, tuple[str, ...]]) -> str:
    return (
        '\n\n'.join(
            f'path "{path}" {{\n  capabilities = [{", ".join(chr(34) + capability + chr(34) for capability in capabilities)}]\n}}'
            for path, capabilities in rules
        )
        + '\n'
    )


def _role(policy: str, *, report: bool) -> dict[str, Any]:
    return {
        'bind_secret_id': True,
        'secret_id_ttl': 86400,
        'secret_id_num_uses': 0,
        'token_policies': [policy],
        'token_no_default_policy': True,
        'token_type': 'batch' if report else 'service',
        'token_ttl': 300,
        'token_max_ttl': 300 if report else 900,
        'token_explicit_max_ttl': 0,
        'token_period': 0,
        'token_num_uses': 0,
    }


def _role_matches(data: dict[str, Any], desired: dict[str, Any]) -> bool:
    return (
        all(data.get(key) == value for key, value in desired.items())
        and all(
            data.get(key) in (None, [], '')
            for key in (
                'secret_id_bound_cidrs',
                'token_bound_cidrs',
            )
        )
        and data.get('local_secret_ids', False) is False
    )
