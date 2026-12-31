"""Read installed setup status before time-limited host access is prepared.

This is display-only. The source and exact Development connection/EE are
independently read by the existing permission-checked review route. It
neither qualifies a target, claims current provider evidence, changes a
request, nor exposes any identifier or evidence file to the browser.
"""

from datetime import datetime, timedelta

from app.infrastructure_automation import remote_combined_setup_status as status
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
)


def qualify_pre_access_setup_status(raw, *, source, connection_id, ee_digest, now):
    """Display a previously selected installation without claiming host readiness."""
    try:
        record = status.parse_setup_status(raw)
        scope = record['scope']
        if (
            type(source) is not CombinedTechnicalSourceReview
            or source.revision != TECHNICAL_CANDIDATE_SHA
            or source.fingerprint != combined_technical_source_fingerprint()
            or source.fingerprint != scope['source_review_fingerprint']
            or source.execution_authorized is not False
            or source.mutation_authorized is not False
            or type(connection_id) is not int
            or connection_id != scope['connection_id']
            or ee_digest != scope['ee_digest']
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
            or not status._utc(record['issued_at']) <= now < status._utc(record['expires_at'])
        ):
            return status.pre_access_setup_guidance()
        remaining = tuple(label for p, label in status.PURPOSE_LABELS.items() if p in record['unavailable'])
        count = len(record['registered'])
        return status.NativeSetupPosture(
            'pre_access_recorded',
            'Setup Incomplete' if remaining else 'Setup Recorded',
            'attention' if remaining else 'info',
            (
                'Finish the remaining independent sources before renewing access evidence for Full Preflight.'
                if remaining
                else 'All source registrations are recorded. Renew host access evidence before Full Preflight.'
            ),
            count,
            remaining,
        )
    except Exception:
        return status.pre_access_setup_guidance()


def read_pre_access_setup_status(*, source, connection_id, ee_digest, now):
    """Read only the canonical read-only mounted record; absence is not evidence."""
    try:
        raw = status.read_current_setup_record()
        return qualify_pre_access_setup_status(
            raw, source=source, connection_id=connection_id, ee_digest=ee_digest, now=now
        )
    except Exception:
        return status.pre_access_setup_guidance()
