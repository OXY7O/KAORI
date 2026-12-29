"""Bounded, same-account inventory preview continuity; no request or provider operation."""

from __future__ import annotations

import ipaddress
import os
import re
from datetime import UTC, datetime
from typing import Any

from flask import session
from sqlalchemy.exc import SQLAlchemyError

from app.access.authentication.session import parse_authenticated_user_identifier
from app.common.secret_provider_contracts import SecretProviderError
from app.extensions.db import db
from app.infrastructure_automation.host_enrollment import get_enrollment_connection
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.inventory_publication_audit import inventory_maker_confirmation_context
from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
from app.infrastructure_automation.security_review import (
    AutomationSecurityReviewDenied,
    begin_security_review_transaction,
    local_security_review_enabled,
)
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance
from app.models.user import User
from app.platform_operations.jobs.fingerprint import payload_fingerprint

DRAFT_KEY = 'kaori_inventory_maker_preview'
PURPOSE = 'inventory_snapshot_review'
_TTL = 600
_FIELDS = {'actor_id', 'generation', 'connection_id', 'pod_cidr', 'service_cidr', 'snapshot', 'ref', 'expires_at'}


def inventory_review_intent(
    connection: IntegrationInstance, pod_cidr: str, service_cidr: str
) -> LocalInventoryStoreIntent:
    """Only the independent local internal OpenBao configuration selects the scope."""
    selected = os.getenv('KAORI_LOCAL_INVENTORY_PROVIDER_ID', '')
    mount = os.getenv('KAORI_LOCAL_INVENTORY_KV_MOUNT', '')
    if re.fullmatch(r'[1-9][0-9]{0,8}', selected) is None or mount != 'kaori-automation':
        raise InventoryPublicationReviewDenied('A locally approved inventory scope is required.')
    provider_id = int(selected)
    row = (
        db.session.query(OpenBaoInstance.cluster_id, OpenBaoInstance.endpoint, OpenBaoInstance.ownership)
        .filter_by(integration_instance_id=provider_id)
        .one_or_none()
    )
    if (
        row is None
        or row.ownership != 'internal'
        or row.endpoint != 'https://secret-store:8200'
        or not isinstance(row.cluster_id, str)
    ):
        raise InventoryPublicationReviewDenied('An exact internal OpenBao cluster is required.')
    return LocalInventoryStoreIntent(connection.id, provider_id, row.cluster_id, mount, pod_cidr, service_cidr)


def _now() -> int:
    return int(datetime.now(UTC).timestamp())


def _cidr(value: object) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 18:
        return False
    try:
        parsed = ipaddress.IPv4Network(value, strict=True)
    except ValueError:
        return False
    return str(parsed) == value


def _fingerprint(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _valid_draft(value: object) -> bool:
    return (
        type(value) is dict
        and set(value) == _FIELDS
        and all(
            type(value[key]) is int and value[key] > 0
            for key in ('actor_id', 'generation', 'connection_id', 'expires_at')
        )
        and value['connection_id'] < 10**9
        and _now() < value['expires_at'] <= _now() + _TTL
        and _cidr(value['pod_cidr'])
        and _cidr(value['service_cidr'])
        and _fingerprint(value['snapshot'])
        and _fingerprint(value['ref'])
    )


def _session_binding() -> tuple[int, int | None] | None:
    try:
        return parse_authenticated_user_identifier(session.get('_user_id'))
    except (TypeError, ValueError):
        return None


def _read_context(
    connection_id: int, actor: User, pod_cidr: str, service_cidr: str, snapshot: str
) -> dict[str, Any] | None:
    unit = db.session()
    if unit.new or unit.dirty or unit.deleted:
        return None
    if (
        not local_security_review_enabled()
        or not actor.is_authenticated
        or not actor.is_active
        or actor.auth_source != 'database'
        or type(connection_id) is not int
        or not 0 < connection_id < 10**9
        or not all(actor.has_permission(p) for p in ('integrations.manage', 'inventory.view'))
        or not _cidr(pod_cidr)
        or not _cidr(service_cidr)
        or not _fingerprint(snapshot)
    ):
        return None
    actor_id, generation = int(actor.id), actor.auth_session_version
    if _session_binding() != (actor_id, generation):
        return None
    db.session.rollback()
    try:
        begin_security_review_transaction()
        connection = get_enrollment_connection(connection_id)
        if connection is None or not is_source_only_inventory_preparation(connection):
            return None
        intent = inventory_review_intent(connection, pod_cidr, service_cidr)
        qualified = inventory_maker_confirmation_context(
            intent, actor_id=actor_id, generation=generation, expected_snapshot=snapshot
        )
        return {
            'actor_id': actor_id,
            'generation': generation,
            'connection_id': connection_id,
            'pod_cidr': pod_cidr,
            'service_cidr': service_cidr,
            'snapshot': snapshot,
            'ref': payload_fingerprint(
                {
                    'schema': 'kaori.inventory_maker_confirmation.v1',
                    **qualified,
                    'pod_cidr': pod_cidr,
                    'service_cidr': service_cidr,
                }
            ),
            'preview': qualified['preview'],
        }
    except (
        AutomationSecurityReviewDenied,
        InventoryPublicationReviewDenied,
        SecretProviderError,
        SQLAlchemyError,
        TypeError,
        ValueError,
    ):
        return None
    finally:
        db.session.rollback()


def stage_preview(connection_id: int, actor: User, pod_cidr: str, service_cidr: str, snapshot: str) -> str | None:
    qualified = _read_context(connection_id, actor, pod_cidr, service_cidr, snapshot)
    if qualified is None:
        return None
    draft = {key: value for key, value in qualified.items() if key != 'preview'}
    draft['expires_at'] = _now() + _TTL
    session[DRAFT_KEY] = draft
    return draft['ref']


def _current_draft(connection_id: int, ref: str, actor: User) -> tuple[dict, dict] | None:
    draft = session.get(DRAFT_KEY)
    if not _valid_draft(draft) or draft['connection_id'] != connection_id or draft['ref'] != ref:
        return None
    if _session_binding() != (draft['actor_id'], draft['generation']):
        return None
    qualified = _read_context(connection_id, actor, draft['pod_cidr'], draft['service_cidr'], draft['snapshot'])
    if (
        qualified is None
        or qualified['ref'] != ref
        or qualified['actor_id'] != draft['actor_id']
        or qualified['generation'] != draft['generation']
    ):
        return None
    return draft, qualified


def confirmation_matches(connection_id: int, ref: str, actor: User) -> bool:
    return _current_draft(connection_id, ref, actor) is not None


def capture_for_rotation(plan: object, actor_id: int) -> dict | None:
    """Capture only the already requalified matching confirmation draft before session.clear()."""
    draft = session.get(DRAFT_KEY)
    if (
        type(plan) is not dict
        or plan.get('purpose') != PURPOSE
        or not _valid_draft(draft)
        or plan.get('connection_id') != draft['connection_id']
        or plan.get('fingerprint') != draft['ref']
        or actor_id != draft['actor_id']
        or _session_binding() != (actor_id, draft['generation'])
    ):
        return None
    return dict(draft)


def restore_after_rotation(draft: object, actor_id: int, generation: int) -> None:
    if (
        _valid_draft(draft)
        and draft['actor_id'] == actor_id
        and type(generation) is int
        and generation > draft['generation']
        and _session_binding() == (actor_id, generation)
    ):
        session[DRAFT_KEY] = {**draft, 'generation': generation}


def preview_for_return(connection_id: int, ref: str, actor: User, *, fresh: bool) -> dict[str, Any]:
    current = _current_draft(connection_id, ref, actor)
    if current is None:
        return {'error': 'The configuration or review access changed. Check the current configuration again.'}
    draft, qualified = current
    return {
        'pod_cidr': draft['pod_cidr'],
        'service_cidr': draft['service_cidr'],
        'preview': qualified['preview'],
        'review_snapshot': draft['snapshot'],
        'review_sign_in_required': not fresh,
        'review_confirm_ref': ref if not fresh else None,
    }
