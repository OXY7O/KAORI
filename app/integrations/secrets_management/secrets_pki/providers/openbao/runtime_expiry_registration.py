"""Operator-only canonical registration custody adapter (#5604).

Use a dedicated trusted application database transaction and the independent
private generation receipt. This is not a runtime endpoint or issuer.
"""

from __future__ import annotations

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import _registered
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import _REF, _printable
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import CurrentDelivery


def read_registration_delivery(
    *,
    cluster_id: str,
    provider_id: int,
    expected_ref: str,
    receipt_ref: str,
    accessor: str,
) -> CurrentDelivery:
    """Read exact encrypted committed row under operator-owned transaction.

    The caller owns the row lock through collection, commits no mutation and
    releases it afterward. Receipt reference and accessor must be independently
    admitted against the current generation. Native lookup proves accessor
    correspondence; neither a provider ID nor a timestamp alone proves it.
    """
    try:
        if (
            type(provider_id) is not int
            or provider_id <= 0
            or not _REF.fullmatch(expected_ref)
            or receipt_ref != expected_ref
            or not _printable(accessor)
        ):
            raise ValueError
        row = _registered(cluster_id, lock=True)
        if row is None:
            raise ValueError
        db.session.refresh(row)
        db.session.refresh(row.integration_instance)
        row = _registered(cluster_id, lock=True)
        if row is None or row.integration_instance_id != provider_id or not _printable(row.secret_id):
            raise ValueError
        return CurrentDelivery(expected_ref, row.secret_id, accessor)
    except Exception:
        raise ValueError('Canonical registration custody is unqualified.') from None
