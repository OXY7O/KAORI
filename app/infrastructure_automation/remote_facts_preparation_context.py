"""Private exact transaction-bound view for one inert facts preparation savepoint."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Unpack

from sqlalchemy.orm import Session, SessionTransaction

from app.extensions.db import db
from app.infrastructure_automation.remote_preflight_source import RemoteSourceReview
from app.infrastructure_automation.remote_runtime_admission import RemoteRuntimeAdmissionEvidence, _Scope
from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimePreparation


@dataclass(frozen=True, slots=True, repr=False)
class _BoundFactsPreparation:
    """Only the trusted preparation owner constructs this within its savepoint.

    It never establishes a fresh authority independently: callers stage only
    inert rows and the owner repeats the complete canonical read before the
    enclosing savepoint can release. A separate committed transaction cannot
    use this view.
    """

    session: Session
    root: SessionTransaction
    savepoint: SessionTransaction
    scope: tuple[tuple[str, object], ...]
    source_path: str
    evidence: RemoteRuntimeAdmissionEvidence
    preparation: RemoteRuntimePreparation
    source: RemoteSourceReview

    def _current(self, scope: _Scope) -> bool:
        try:
            session = db.session()
            if (
                session is not self.session
                or session.get_transaction() is not self.root
                or not self.root.is_active
                or not self.savepoint.is_active
                or tuple(sorted(scope.items())) != self.scope
                or session.new
                or session.dirty
                or session.deleted
                or self.evidence.preparation_fingerprint != self.preparation.fingerprint
                or not datetime.now(UTC) < self.evidence.expires_at <= self.preparation.expires_at
                or self.evidence.execution_authorized
                or self.evidence.mutation_authorized
                or self.evidence.runtime_activation_authorized
                or self.source.execution_authorized
            ):
                return False
            nested = session.get_nested_transaction()
            while nested is not None:
                if nested is self.savepoint:
                    return True
                nested = nested.parent
            return False
        except Exception:
            return False

    @classmethod
    def _from_locked(
        cls,
        scope: _Scope,
        source_path: str,
        evidence: RemoteRuntimeAdmissionEvidence,
        preparation: RemoteRuntimePreparation,
        source: RemoteSourceReview,
    ) -> _BoundFactsPreparation:
        session = db.session()
        root, savepoint = session.get_transaction(), session.get_nested_transaction()
        if root is None or savepoint is None:
            raise ValueError('Exact preparation savepoint required')
        value = cls(session, root, savepoint, tuple(sorted(scope.items())), source_path, evidence, preparation, source)
        if not value._current(scope):
            raise ValueError('Exact preparation scope required')
        return value

    def read_admission(self, **scope: Unpack[_Scope]) -> RemoteRuntimeAdmissionEvidence | None:
        return self.evidence if self._current(scope) else None

    def read_preparation(self, **scope: Unpack[_Scope]) -> RemoteRuntimePreparation | None:
        return self.preparation if self._current(scope) else None

    def read_source(self, source_path: str, **scope: Unpack[_Scope]) -> RemoteSourceReview | None:
        return self.source if source_path == self.source_path and self._current(scope) else None
