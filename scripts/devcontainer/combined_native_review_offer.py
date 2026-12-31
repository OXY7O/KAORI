"""Redacted current owner review offer for the managed native source setup.

The host derives the offer from the independently requalified native intent;
the application approves only the exact public offer. Neither the offer nor
its approval is a signer, source pin, host grant or operation admission.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import PURPOSES, _hex, _scope, _utc

SCHEMA = 'kaori.automation.native_source_owner_review_offer.v1'
INTENT_SCHEMA = 'kaori.automation.combined_native_installation_intent.v1'
PURPOSE = 'approve-public-native-source-setup'
FILE = 'review.json'
RELATIVE = 'combined-independent-witness/owner-review-public'
READER = '/run/kaori/combined-native-owner-review'
WRITER = '/run/kaori/combined-native-owner-review-writer'
LIMIT = 4096
FLAGS = {'execution_authorized', 'mutation_authorized', 'full_preflight_verified'}
DEPLOYMENT_FIELDS = {
    'deployment_ref',
    'deployment_evidence_ref',
    'source_owner_id',
    'checker_id',
    'cluster_id',
    'expires_at',
}
FIELDS = {
    'schema',
    'purpose',
    'scope',
    'deployment_ref',
    'deployment_evidence_ref',
    'source_owner_id',
    'checker_id',
    'intent_fingerprint',
    'catalog_fingerprint',
    'registered',
    'unavailable',
    'issued_at',
    'expires_at',
    *FLAGS,
}


def _deny():
    return ValueError('Managed native source owner review unavailable or changed')


def _actors(value):
    return (
        all(type(value[k]) is int and 0 < value[k] <= 2147483647 for k in ('source_owner_id', 'checker_id'))
        and value['source_owner_id'] != value['checker_id']
    )


def qualify_deployment_context(data, *, scope, now):
    if (
        type(data) is not dict
        or set(data) != DEPLOYMENT_FIELDS
        or not _actors(data)
        or not all(_hex(data[k]) for k in ('deployment_ref', 'deployment_evidence_ref'))
        or data['cluster_id'] != scope['cluster']
        or type(now) is not datetime
        or now.utcoffset() != timedelta(0)
        or not now < _utc(data['expires_at'])
    ):
        raise _deny()
    return data


def parse_review_offer(raw, *, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
            raise _deny()
        value = json.loads(raw)
        if (
            type(value) is not dict
            or set(value) != FIELDS
            or canonical(value) != raw
            or value['schema'] != SCHEMA
            or value['purpose'] != PURPOSE
            or not _actors(value)
            or not all(
                _hex(value[k])
                for k in ('deployment_ref', 'deployment_evidence_ref', 'intent_fingerprint', 'catalog_fingerprint')
            )
            or any(value[k] is not False for k in FLAGS)
        ):
            raise _deny()
        _scope(value['scope'])
        registered, unavailable = value['registered'], value['unavailable']
        if (
            type(registered) is not list
            or type(unavailable) is not list
            or any(type(x) is not str or x not in PURPOSES for x in registered + unavailable)
            or registered != sorted(set(registered))
            or unavailable != sorted(set(unavailable))
            or set(registered) & set(unavailable)
            or set(registered) | set(unavailable) != PURPOSES
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
            or not _utc(value['issued_at'])
            <= now
            < _utc(value['expires_at'])
            <= _utc(value['issued_at']) + timedelta(hours=24)
        ):
            raise _deny()
        return value
    except Exception:
        raise _deny() from None


def build_review_offer(request, result, deployment, *, now):
    """The actual native phase result, not browser settings, supplies source counts."""
    try:
        from scripts.devcontainer.combined_native_setup_host_job import qualify_native_setup_result
        from scripts.devcontainer.combined_native_setup_launch import validate_native_setup_request

        validate_native_setup_request(request)
        if request['phase'] != 'prepare-package':
            raise _deny()
        result = qualify_native_setup_result(request, result)
        raw = bytes.fromhex(result['intent_wire'])
        intent = json.loads(raw)
        scope = request['scope']
        qualify_deployment_context(deployment, scope=scope, now=now)
        if (
            canonical(intent) != raw
            or sha256(raw).hexdigest() != result['intent_fingerprint']
            or intent['schema'] != INTENT_SCHEMA
            or intent['scope'] != scope
            or intent['source_catalog_fingerprint'] != request['catalog_fingerprint']
            or any(intent[k] is not False for k in ('execution_authorized', 'mutation_authorized'))
            or intent['issued_at'] != request['issued_at']
            or intent['expires_at'] != request['expires_at']
            or type(intent['sources']) is not dict
            or set(intent['sources']) != PURPOSES
        ):
            raise _deny()
        registered, unavailable = [], []
        for purpose, row in sorted(intent['sources'].items()):
            if row == {'state': 'unavailable'}:
                unavailable.append(purpose)
            elif (
                type(row) is dict
                and set(row) == {'state', 'public_key', 'provider_authority_ref', 'source_fingerprint'}
                and row['state'] == 'registered'
                and all(_hex(row[k]) for k in ('public_key', 'provider_authority_ref', 'source_fingerprint'))
            ):
                registered.append(purpose)
            else:
                raise _deny()
        if (len(registered), len(unavailable)) != (result['registered_count'], result['unavailable_count']):
            raise _deny()
        offer = canonical(
            dict(
                schema=SCHEMA,
                purpose=PURPOSE,
                scope=scope,
                deployment_ref=deployment['deployment_ref'],
                deployment_evidence_ref=deployment['deployment_evidence_ref'],
                source_owner_id=deployment['source_owner_id'],
                checker_id=deployment['checker_id'],
                intent_fingerprint=result['intent_fingerprint'],
                catalog_fingerprint=request['catalog_fingerprint'],
                registered=registered,
                unavailable=unavailable,
                issued_at=intent['issued_at'],
                expires_at=min(_utc(intent['expires_at']), _utc(deployment['expires_at'])).isoformat(),
                execution_authorized=False,
                mutation_authorized=False,
                full_preflight_verified=False,
            )
        )
        parse_review_offer(offer, now=now)
        return offer
    except Exception:
        raise _deny() from None
