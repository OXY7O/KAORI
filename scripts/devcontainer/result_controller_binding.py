"""Read-only dependency-qualified controller deployment binding.

The caller must already own canonical lifecycle locks and exact source. This
entrypoint emits only a sanitized readiness outcome; it cannot deploy, issue
grant, sign, contact hosts, create worker or activate remote preflight.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer.worker_attachment_install import CompletedCustody, qualify_completed_handoff
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger, prepare_ledger_binding
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, parse_appointment
from scripts.devcontainer.worker_result_transaction_transport import OwnerTransportBinding


def _deny() -> ValueError:
    return ValueError('Protected result controller binding refused')


def qualify_appointment(bound: BoundLedger, completed: CompletedCustody) -> PrincipalAppointment:
    p = parse_appointment(bound.appointment)
    data = json.loads(bound.intake)
    refs = []
    for purpose in ('review', 'measurement'):
        key = serialization.load_pem_public_key(data[purpose + '_public_key'].encode('ascii'))
        if not isinstance(key, rsa.RSAPublicKey):
            raise _deny()
        refs.append(
            sha256(
                key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            ).hexdigest()
        )
    if (
        (p.project, p.cluster, p.connection_id) != (bound.project, bound.cluster, bound.connection_id)
        or (p.review_identity_ref, p.measurement_identity_ref) != tuple(refs)
        or (p.review_root, p.runtime_root) != (completed.review_root, completed.measurement_root)
    ):
        raise _deny()
    return p


@dataclass(frozen=True, slots=True, repr=False)
class ResultControllerBinding:
    appointment: PrincipalAppointment
    transport: OwnerTransportBinding
    current: Callable[[], bool]
    close: Callable[[], bool] = lambda: True


def prepare_result_controller_binding(project: str, connection_id: int) -> ResultControllerBinding:
    bound = prepare_ledger_binding(project, connection_id, persistent_scope=True)
    try:
        return _qualify_binding(project, bound)
    except BaseException:
        bound.close()
        raise


def _qualify_binding(project: str, bound: BoundLedger) -> ResultControllerBinding:
    completed = qualify_completed_handoff(
        bound.intake,
        bound.handoff,
        project=project,
        cluster=bound.cluster,
        source=bound.native_source,
        image=bound.image,
    )
    p = qualify_appointment(bound, completed)
    transport = OwnerTransportBinding(
        bound.project,
        bound.cluster,
        bound.source,
        bound.native_source,
        bound.image,
        bound.checkout,
        bound.connection_id,
        bound.db_version,
        dict(bound.review_scope),
    )

    def current() -> bool:
        try:
            bound.require_current()
            # Immutable public byte snapshots are re-read byte-for-byte by
            # require_current. No role, broker or DB credential is returned.
            return transport.review_scope == bound.review_scope
        except Exception:
            return False

    if not current():
        raise _deny()
    return ResultControllerBinding(p, transport, current, bound.close)


def main() -> None:
    if len(sys.argv) != 3 or not sys.argv[2].isascii() or not sys.argv[2].isdigit():
        raise _deny()
    result = prepare_result_controller_binding(sys.argv[1], int(sys.argv[2]))
    try:
        if not result.current():
            raise _deny()
    finally:
        if not result.close():
            raise _deny()
    print(
        'RESULT_CONTROLLER_BINDING=PASS; exact public appointment, verified custody, locks, source and Debug scope; no authority change'
    )


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected result controller binding refused; preserve target.') from None
