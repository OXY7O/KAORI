"""Exact public, separately approved full-native artifact preparation admission.

A setup package and the old partial plan confer no admission. The protected
artifact owner independently qualifies the local candidate. Two distinct
committed App decisions authorize only preparing readonly full attachments.
No request, ACK, host access, worker execution, Apply or official admission.
"""

import json
from datetime import timedelta
from hashlib import sha256

from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan, decode_combined_plan
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_full_base_context import qualify_full_base
from scripts.devcontainer.portable_native_setup_display import FLAGS, PURPOSES, STATUS, _hex, _scope, _utc

SCHEMA = 'kaori.automation.native_full_artifact_offer.v1'
PURPOSE = 'prepare-full-native-artifacts-only'
FILE = 'full-artifact-review.json'
LIMIT = 4096
_FIELDS = {
    'schema',
    'purpose',
    'scope',
    'deployment_ref',
    'deployment_evidence_ref',
    'source_owner_id',
    'checker_id',
    'plan_wire',
    'plan_fingerprint',
    'setup_fingerprint',
    'intent_fingerprint',
    'package_fingerprint',
    'policy_generation',
    'base_context_fingerprint',
    'inventory_source_revision',
    'issued_at',
    'expires_at',
    *FLAGS,
}


def _deny():
    return ValueError('Full native artifact preparation admission unavailable or changed')


def qualify_setup(raw, *, now):
    if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
        raise _deny()
    value = json.loads(raw)
    if (
        type(value) is not dict
        or set(value) != STATUS
        or canonical(value) != raw
        or value['schema'] != 'kaori.automation.combined_native_setup_status.v1'
        or value['registered'] != sorted(PURPOSES)
        or value['unavailable'] != []
        or any(value[k] is not False for k in FLAGS)
        or not all(
            _hex(value[k])
            for k in (
                'intent_fingerprint',
                'package_fingerprint',
                'installation_fingerprint',
                'registry_fingerprint',
                'policy_generation',
            )
        )
        or not _utc(value['issued_at'])
        <= now
        < _utc(value['expires_at'])
        <= _utc(value['issued_at']) + timedelta(hours=24)
    ):
        raise _deny()
    _scope(value['scope'])
    return value


def parse_offer(raw, *, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
            raise _deny()
        data = json.loads(raw)
        if (
            type(data) is not dict
            or set(data) != _FIELDS
            or canonical(data) != raw
            or data['schema'] != SCHEMA
            or data['purpose'] != PURPOSE
            or any(data[k] is not False for k in FLAGS)
            or any(type(data[k]) is not int or not 0 < data[k] <= 2147483647 for k in ('source_owner_id', 'checker_id'))
            or data['source_owner_id'] == data['checker_id']
            or not all(
                _hex(data[k])
                for k in (
                    'deployment_ref',
                    'deployment_evidence_ref',
                    'plan_fingerprint',
                    'setup_fingerprint',
                    'intent_fingerprint',
                    'package_fingerprint',
                    'policy_generation',
                    'base_context_fingerprint',
                )
            )
            or not _hex(data['inventory_source_revision'], 40)
            or not _utc(data['issued_at'])
            <= now
            < _utc(data['expires_at'])
            <= _utc(data['issued_at']) + timedelta(minutes=15)
        ):
            raise _deny()
        scope = data['scope']
        _scope(scope)
        wire = bytes.fromhex(data['plan_wire'])
        plan = decode_combined_plan(wire)
        if (
            wire.hex() != data['plan_wire']
            or plan.fingerprint != data['plan_fingerprint']
            or (plan.artifact.project, plan.artifact.connection_id, plan.artifact.source)
            != (scope['project'], scope['connection_id'], scope['source'])
        ):
            raise _deny()
        return data
    except Exception:
        raise _deny() from None


def build_offer(*, plan, setup_wire, base, issued_at, expires_at, now):
    try:
        status = qualify_setup(setup_wire, now=now)
        scope = status['scope']
        deployment = base['base']['deployment']
        current = qualify_full_base(base, scope=scope, deployment=deployment, now=now)
        if (
            type(plan) is not CombinedDeploymentPlan
            or decode_combined_plan(plan.encode()) != plan
            or not _utc(status['issued_at'])
            <= issued_at
            <= now
            < expires_at
            <= min(_utc(status['expires_at']), _utc(current['base']['expires_at']), issued_at + timedelta(minutes=15))
        ):
            raise _deny()
        raw = canonical(
            dict(
                schema=SCHEMA,
                purpose=PURPOSE,
                scope=scope,
                **{
                    k: deployment[k]
                    for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
                },
                plan_wire=plan.encode().hex(),
                plan_fingerprint=plan.fingerprint,
                setup_fingerprint=sha256(setup_wire).hexdigest(),
                **{k: status[k] for k in ('intent_fingerprint', 'package_fingerprint', 'policy_generation')},
                base_context_fingerprint=current['base']['fingerprint'],
                inventory_source_revision=current['inventory_source_revision'],
                issued_at=issued_at.isoformat(),
                expires_at=expires_at.isoformat(),
                **{f: False for f in FLAGS},
            )
        )
        parse_offer(raw, now=now)
        return raw
    except Exception:
        raise _deny() from None


def approval_statement(data, *, offer_fingerprint, owner_decision, checker_decision):
    if (
        not all(_hex(v) for v in (offer_fingerprint, owner_decision, checker_decision))
        or owner_decision == checker_decision
        or offer_fingerprint != sha256(canonical(data)).hexdigest()
    ):
        raise _deny()
    return dict(
        schema='kaori.automation.native_full_artifact_dual_approval.v1',
        purpose=PURPOSE,
        scope=data['scope'],
        offer_fingerprint=offer_fingerprint,
        plan_fingerprint=data['plan_fingerprint'],
        setup_fingerprint=data['setup_fingerprint'],
        owner_decision=owner_decision,
        checker_decision=checker_decision,
        source_owner_id=data['source_owner_id'],
        checker_id=data['checker_id'],
        expires_at=data['expires_at'],
        full_attachment_preparation_authorized=True,
        **{f: False for f in FLAGS},
    )


def qualify_approval(raw, approval, *, now):
    data = parse_offer(raw, now=now)
    if type(approval) is not dict or canonical(approval) != canonical(
        approval_statement(
            data,
            offer_fingerprint=sha256(raw).hexdigest(),
            owner_decision=approval.get('owner_decision'),
            checker_decision=approval.get('checker_decision'),
        )
    ):
        raise _deny()
    return approval


def bind_admitted_full_plan(raw, *, read_offer, read_artifacts, read_setup, read_base, read_approval, clock):
    """Independent artifact and committed approval reads, never a caller echo."""
    try:
        initial = parse_offer(raw, now=clock())
        plan = decode_combined_plan(bytes.fromhex(initial['plan_wire']))
        reference = sha256(raw).hexdigest()

        def current():
            now = clock()
            checked = parse_offer(raw, now=now)
            if checked != initial or read_offer() != raw:
                raise _deny()
            actual = read_artifacts()
            if actual != plan:
                raise _deny()
            status = read_setup()
            base = read_base()
            if (
                build_offer(
                    plan=actual,
                    setup_wire=status,
                    base=base,
                    issued_at=_utc(initial['issued_at']),
                    expires_at=_utc(initial['expires_at']),
                    now=clock(),
                )
                != raw
            ):
                raise _deny()
            approval = qualify_approval(raw, read_approval(reference), now=clock())
            if (
                read_offer() != raw
                or read_setup() != status
                or build_offer(
                    plan=actual,
                    setup_wire=status,
                    base=read_base(),
                    issued_at=_utc(initial['issued_at']),
                    expires_at=_utc(initial['expires_at']),
                    now=clock(),
                )
                != raw
                or qualify_approval(raw, read_approval(reference), now=clock()) != approval
                or read_offer() != raw
                or read_artifacts() != actual
                or parse_offer(raw, now=clock()) != initial
            ):
                raise _deny()
            return plan.encode()

        current()
        return current
    except Exception:
        raise _deny() from None
