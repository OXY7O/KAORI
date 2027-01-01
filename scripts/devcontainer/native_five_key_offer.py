"""Public pre-key review, distinct from the later source catalog/package offer."""

import json
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer.combined_native_review_offer import qualify_deployment_context
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _hex, _scope, _utc

SCHEMA = 'kaori.automation.native_five_key_review_offer.v1'
PURPOSE = 'approve-native-five-key-bootstrap'
LEGACY_SCHEMA = 'kaori.automation.native_five_key_review_offer.v2'
LEGACY_PURPOSE = 'approve-existing-development-native-five-key-bootstrap'
LEGACY_MODE = 'one-time-existing-development-local-operator'
FILE = 'key-review.json'
LIMIT = 4096
KEYS = (
    'network_authority',
    'dns_resolution',
    'independent_clock_reference',
    'network_path_policy',
    'privileged_identity',
)
FLAGS = ('provider_registration_authorized', 'execution_authorized', 'mutation_authorized', 'full_preflight_verified')
FIELDS = {
    'schema',
    'purpose',
    'scope',
    'deployment_ref',
    'deployment_evidence_ref',
    'source_owner_id',
    'checker_id',
    'intent_fingerprint',
    'independent_owner_ref',
    'network_source_fingerprint',
    'keys',
    'issued_at',
    'expires_at',
    *FLAGS,
}


def _deny():
    return ValueError('Native five-key review unavailable or changed')


def independent_owner_ref(scope, deployment):
    """Exact existing deployment checker identity, not an invented new user."""
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.independent_network_owner_selection.v1',
                scope=scope,
                deployment_ref=deployment['deployment_ref'],
                deployment_evidence_ref=deployment['deployment_evidence_ref'],
                checker_id=deployment['checker_id'],
            )
        )
    ).hexdigest()


def qualify_legacy_binding(value):
    if (
        type(value) is not dict
        or set(value) != {'mode', 'operator_subject_ref', 'permit_ref', 'subject_approval_ref'}
        or value['mode'] != LEGACY_MODE
        or not all(_hex(value[k]) for k in ('operator_subject_ref', 'permit_ref', 'subject_approval_ref'))
    ):
        raise _deny()
    return json.loads(canonical(value))


def parse_key_offer(raw, *, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
            raise _deny()
        value = json.loads(raw)
        if type(value) is not dict:
            raise _deny()
        is_legacy = value.get('schema') == LEGACY_SCHEMA
        if is_legacy:
            qualify_legacy_binding(value.get('legacy_custody_binding'))
        if (
            set(value) != (FIELDS | {'legacy_custody_binding'} if is_legacy else FIELDS)
            or canonical(value) != raw
            or value['schema'] != (LEGACY_SCHEMA if is_legacy else SCHEMA)
            or value['purpose'] != (LEGACY_PURPOSE if is_legacy else PURPOSE)
            or value['keys'] != list(KEYS)
            or any(value[f] is not False for f in FLAGS)
            or any(
                type(value[a]) is not int or not 0 < value[a] <= 2147483647 for a in ('source_owner_id', 'checker_id')
            )
            or value['source_owner_id'] == value['checker_id']
            or not all(
                _hex(value[k])
                for k in (
                    'deployment_ref',
                    'deployment_evidence_ref',
                    'intent_fingerprint',
                    'independent_owner_ref',
                    'network_source_fingerprint',
                )
            )
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
            or not _utc(value['issued_at'])
            <= now
            < _utc(value['expires_at'])
            <= _utc(value['issued_at']) + timedelta(minutes=15)
        ):
            raise _deny()
        _scope(value['scope'])
        if independent_owner_ref(value['scope'], value) != value['independent_owner_ref']:
            raise _deny()
        return value
    except Exception:
        raise _deny() from None


def build_key_offer_from_intent_wire(raw, deployment, *, now, legacy_binding=None):
    """Stock operator may validate the exact protected public intent without App imports."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 16384:
            raise _deny()
        intent = json.loads(raw)
        fields = {
            'schema',
            'authority_plan_fingerprint',
            'scope',
            'independent_owner_ref',
            'network_source_fingerprint',
            'assets',
            'bindings',
            'source_fingerprints',
            'keys',
            'issued_at',
            'expires_at',
            *FLAGS,
        }
        if (
            type(intent) is not dict
            or set(intent) != fields
            or canonical(intent) != raw
            or intent['schema'] != 'kaori.automation.native_five_key_intent.v1'
            or intent['keys'] != list(KEYS)
            or not all(
                _hex(intent[k])
                for k in ('authority_plan_fingerprint', 'independent_owner_ref', 'network_source_fingerprint')
            )
            or any(intent[k] is not False for k in FLAGS)
            or type(intent['assets']) is not list
            or len(intent['assets']) != 3
            or intent['assets'] != sorted(set(intent['assets']))
            or type(intent['source_fingerprints']) is not dict
            or set(intent['source_fingerprints']) != set(KEYS[1:])
            or not all(_hex(v) for v in intent['source_fingerprints'].values())
            or type(intent['bindings']) is not list
            or len(intent['bindings']) != 10
            or not _utc(intent['issued_at'])
            <= now
            < _utc(intent['expires_at'])
            <= _utc(intent['issued_at']) + timedelta(minutes=15)
        ):
            raise _deny()
        scope = intent['scope']
        _scope(scope)
        qualify_deployment_context(deployment, scope=scope, now=now)
        if intent['independent_owner_ref'] != independent_owner_ref(scope, deployment):
            raise _deny()
        expected = {
            (p, a)
            for p in KEYS[1:]
            for a in (['reference'] if p == 'independent_clock_reference' else intent['assets'])
        }
        observed = set()
        for row in intent['bindings']:
            if (
                type(row) is not dict
                or set(row) != {'purpose', 'asset', 'binding'}
                or (row['purpose'], row['asset']) not in expected
                or (row['purpose'], row['asset']) in observed
            ):
                raise _deny()
            b = row['binding']
            if type(b) is not dict or b.get('asset_id') != row['asset'] or b.get('purpose') != row['purpose']:
                raise _deny()
            observed.add((row['purpose'], row['asset']))
        if observed != expected:
            raise _deny()
        public = canonical(
            dict(
                schema=LEGACY_SCHEMA if legacy_binding is not None else SCHEMA,
                purpose=LEGACY_PURPOSE if legacy_binding is not None else PURPOSE,
                **(
                    {'legacy_custody_binding': qualify_legacy_binding(legacy_binding)}
                    if legacy_binding is not None
                    else {}
                ),
                scope=scope,
                deployment_ref=deployment['deployment_ref'],
                deployment_evidence_ref=deployment['deployment_evidence_ref'],
                source_owner_id=deployment['source_owner_id'],
                checker_id=deployment['checker_id'],
                intent_fingerprint=sha256(raw).hexdigest(),
                independent_owner_ref=intent['independent_owner_ref'],
                network_source_fingerprint=intent['network_source_fingerprint'],
                keys=list(KEYS),
                issued_at=intent['issued_at'],
                expires_at=min(_utc(intent['expires_at']), _utc(deployment['expires_at'])).isoformat(),
                **{flag: False for flag in FLAGS},
            )
        )
        parse_key_offer(public, now=now)
        return public
    except Exception:
        raise _deny() from None


def build_key_offer(intent, deployment, *, now, legacy_binding=None):
    from scripts.devcontainer.native_five_key_review import public_intent_wire

    return build_key_offer_from_intent_wire(
        public_intent_wire(intent), deployment, now=now, legacy_binding=legacy_binding
    )
