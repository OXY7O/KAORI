"""Public scope of one source-owner request for a fresh expired DNS review.

A refresh authorizes display preparation only. It is not a DNS declaration,
Checker decision, signing approval, native access or package activation.
"""

from __future__ import annotations

from datetime import timedelta

from scripts.devcontainer.native_dns_policy_input_offer import FLAGS
from scripts.devcontainer.portable_native_setup_display import _hex, _scope, _utc

SCHEMA = 'kaori.automation.native_dns_review_refresh_request.v1'
FIELDS = {
    'schema',
    'scope',
    'prior_offer_fingerprint',
    'registration_fingerprint',
    'catalog_fingerprint',
    'deployment_ref',
    'deployment_evidence_ref',
    'source_owner_id',
    'checker_id',
    'actor_access',
    'base_context_fingerprint',
    'requested_at',
    'expires_at',
    'public_review_preparation_authorized',
    *FLAGS,
}


def _deny():
    return ValueError('Protected fresh DNS review request unavailable or changed')


def qualify_refresh_request(value, *, scope, prior, old_fingerprint, now):
    try:
        _scope(scope)
        if (
            type(value) is not dict
            or set(value) != (FIELDS | {'request_fingerprint'})
            or value['schema'] != SCHEMA
            or value['scope'] != scope
            or prior['scope'] != scope
            or value['prior_offer_fingerprint'] != old_fingerprint
            or any(
                value[k] != prior[k]
                for k in (
                    'registration_fingerprint',
                    'catalog_fingerprint',
                    'deployment_ref',
                    'deployment_evidence_ref',
                    'source_owner_id',
                    'checker_id',
                )
            )
            or not all(
                _hex(value[k]) for k in ('request_fingerprint', 'prior_offer_fingerprint', 'base_context_fingerprint')
            )
            or not _utc(prior['expires_at']) <= _utc(value['requested_at']) <= now < _utc(value['expires_at'])
            or _utc(value['expires_at']) > _utc(value['requested_at']) + timedelta(minutes=15)
            or type(value['actor_access']) is not list
            or len(value['actor_access']) != 3
            or type(value['actor_access'][0]) is not int
            or value['actor_access'][0] <= 0
            or value['actor_access'][1] != 'database'
            or type(value['actor_access'][2]) is not bool
            or value['public_review_preparation_authorized'] is not True
            or any(value[k] is not False for k in FLAGS)
        ):
            raise _deny()
        return value
    except Exception:
        raise _deny() from None
