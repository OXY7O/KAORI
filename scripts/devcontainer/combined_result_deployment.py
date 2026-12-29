"""Dependency-light, operation-scoped public Development deployment receipt.

The host installer can construct this immutable value without importing the
application or obtaining any native private authority.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256

from scripts.devcontainer.result_live_launcher import LiveResultDeployment, decode

_SCHEMA = 'kaori.automation.live_combined_result_deployment.v1'
_OPERATION = 'automation_kubespray_combined_technical_preflight'


def _deny():
    return ValueError('Protected combined result deployment refused')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedDeploymentPlan:
    artifact: LiveResultDeployment

    def encode(self):
        if type(self.artifact) is not LiveResultDeployment:
            raise _deny()
        return json.dumps(
            {
                'schema': _SCHEMA,
                'operation': _OPERATION,
                'artifact': json.loads(self.artifact.encode()),
                'execution_authorized': False,
                'mutation_authorized': False,
            },
            sort_keys=True,
            separators=(',', ':'),
            ensure_ascii=True,
        ).encode('ascii')

    @property
    def fingerprint(self):
        return sha256(self.encode()).hexdigest()


def decode_combined_plan(raw):
    try:
        if type(raw) is not bytes or not 0 < len(raw) < 4096:
            raise _deny()
        row = json.loads(raw)
        if (
            type(row) is not dict
            or set(row) != {'schema', 'operation', 'artifact', 'execution_authorized', 'mutation_authorized'}
            or row['schema'] != _SCHEMA
            or row['operation'] != _OPERATION
            or row['execution_authorized'] is not False
            or row['mutation_authorized'] is not False
        ):
            raise _deny()
        candidate = CombinedDeploymentPlan(
            decode(
                json.dumps(row['artifact'], sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
            )
        )
        if candidate.encode() != raw:
            raise _deny()
        return candidate
    except (TypeError, ValueError, KeyError, UnicodeError, AttributeError):
        raise _deny() from None
