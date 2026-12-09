"""Bounded orchestration of one authorized source-repository collection attempt.

This is an inert worker-callable service, NOT a second scheduler or Celery
task. The SC-03 authoritative worker and canonical JobExecution dispatcher
must be separately admitted before calling this in production.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.integrations.source_control.source_control.providers.github.default_branch import (
    collect_default_branch_revision,
)
from app.integrations.source_control.source_control.providers.github.reference_commit import (
    publish_default_branch_revision,
)
from app.integrations.source_control.source_control.providers.github.repository_commit import (
    RepositoryGenerationError,
    publish_generation,
    record_generation_failure,
    reserve_generation,
)
from app.integrations.source_control.source_control.providers.github.repository_discovery import (
    collect_installation_repositories,
)
from app.integrations.source_control.source_control.providers.github.transport import GitHubProviderError
from app.models.source_control import (
    SourceInstallation,
    SourceRepository,
    SourceRepositoryGrant,
)

REVISION_BATCH_SIZE = 20


@dataclass(frozen=True, slots=True)
class CollectionOutcome:
    installation_id: int
    generation: int
    status: str
    observed_count: int | None
    committed_revisions: int = 0
    revision_failures: int = 0
    unchecked_revisions: int = 0


def _revision_batch_offset(eligible_count: int, generation: int) -> int:
    """Rotate deterministic, bounded windows using the durable installation generation."""
    windows = max(1, (eligible_count + REVISION_BATCH_SIZE - 1) // REVISION_BATCH_SIZE)
    return ((generation - 1) % windows) * REVISION_BATCH_SIZE


def _revision_targets(session: Session, *, installation_id: int, generation: int) -> tuple[int, list[int]]:
    """Select only current authorized default branches, never a provider-wide list."""
    authorized = (
        select(SourceRepository.id)
        .join(SourceRepositoryGrant, SourceRepositoryGrant.repository_id == SourceRepository.id)
        .where(
            SourceRepositoryGrant.installation_id == installation_id,
            SourceRepositoryGrant.access_status == 'granted',
            SourceRepositoryGrant.valid_until.is_(None),
            SourceRepository.default_branch.is_not(None),
            SourceRepository.default_branch != '',
        )
    )
    eligible_count = int(session.scalar(select(func.count()).select_from(authorized.subquery())) or 0)
    offset = _revision_batch_offset(eligible_count, generation)
    target_ids = list(
        session.scalars(authorized.order_by(SourceRepository.id).offset(offset).limit(REVISION_BATCH_SIZE))
    )
    return eligible_count, target_ids


@contextmanager
def _rollback_unfinished_transaction(session: Session) -> Iterator[None]:
    completed = False
    try:
        yield
        completed = True
    finally:
        if not completed:
            session.rollback()


def synchronize_installation(session: Session, installation: SourceInstallation) -> CollectionOutcome:
    """Reserve -> authorized exhaustive collection -> fenced committed publish.

    Safe failure preserves prior committed records/counts. No retry loop,
    task dispatch, new queue, webhook-derived repository mutation or
    unauthorized provider fallback is introduced here.
    """
    with _rollback_unfinished_transaction(session):
        generation = reserve_generation(session, installation)
    settled = False
    try:
        evidence = collect_installation_repositories(installation)
        count = publish_generation(session, installation, generation, evidence)
    except Exception:
        # Preserve ordinary failure recording, but never attempt it after a
        # failed rollback. Only the still-owned pending generation is eligible.
        settled = True
        session.rollback()
        with _rollback_unfinished_transaction(session):
            record_generation_failure(session, installation, generation)
        raise
    else:
        settled = True
    finally:
        if not settled:
            # Cancellation alone does not establish that provider evidence is
            # degraded. Discard pending ORM work without replaying the scan.
            session.rollback()
    # Each branch observation is independently authoritative and best-effort.
    # Exact SHA collection never backdates or revokes an exhaustive repository
    # grant scan. Bound calls to avoid external API storms on large tenants.
    # Rotate the bounded window across successive durable generations instead of
    # repeatedly checking the lowest IDs. Failed checks do not pin the window.
    eligible_count, target_ids = _revision_targets(
        session, installation_id=generation.installation_id, generation=generation.generation
    )
    committed_revisions = 0
    revision_failures = 0
    for repository_id in target_ids[:REVISION_BATCH_SIZE]:
        try:
            branch = collect_default_branch_revision(
                session,
                installation=installation,
                repository_id=repository_id,
            )
            publish_default_branch_revision(
                session,
                installation=installation,
                evidence=branch,
            )
            committed_revisions += 1
        except (GitHubProviderError, RepositoryGenerationError):
            session.rollback()
            revision_failures += 1
    return CollectionOutcome(
        installation_id=generation.installation_id,
        generation=generation.generation,
        status='committed',
        observed_count=count,
        committed_revisions=committed_revisions,
        revision_failures=revision_failures,
        unchecked_revisions=max(eligible_count - len(target_ids), 0),
    )
