"""Translate expected Alertmanager queue submission failures, not feedback errors."""

import logging
from collections.abc import Callable
from typing import Any

from celery.exceptions import CeleryError
from kombu.exceptions import OperationalError as KombuOperationalError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.extensions.db import db

logger = logging.getLogger(__name__)


class AlertmanagerQueueUnconfirmed(RuntimeError):
    """The canonical queue call did not yield a reliable job snapshot."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__('Alertmanager queue submission could not be confirmed.')


def submit_alertmanager_job(
    enqueue: Callable[..., tuple[dict[str, Any], bool]], **kwargs: Any
) -> tuple[dict[str, Any], bool]:
    completed = False
    try:
        result = enqueue(**kwargs)
        completed = True
        return result
    except (CeleryError, KombuOperationalError, RedisError, SQLAlchemyError, OSError, RuntimeError, ValueError) as exc:
        # RuntimeError includes the canonical admission/lock rejection paths.
        # Snapshot resolution can also fail after dispatch accepted the job.
        reason = type(exc).__name__
        logger.warning('Alertmanager queue submission not confirmed (%s).', reason)
        raise AlertmanagerQueueUnconfirmed(reason) from None
    finally:
        if not completed:
            db.session.rollback()
