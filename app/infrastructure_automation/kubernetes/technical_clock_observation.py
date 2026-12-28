"""Source-only bounded clock observation assessment (#4800).

Reference windows are separately authenticated by a future observer; a
host-supplied timestamp or NTP indication never establishes clock authority.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_ASSET = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
_MAX_EPOCH = 2**63 - 1


@dataclass(frozen=True, slots=True)
class TechnicalClockAssessment:
    status: str
    observed_hosts: int = 0
    full_preflight_verified: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _epoch(value: object) -> int:
    if type(value) is not int or not 0 < value <= _MAX_EPOCH:
        raise ValueError('unqualified clock observation')
    return value


def _clock_state(clock: object, window: object, limit: int) -> str:
    if (
        not isinstance(clock, dict)
        or set(clock) != {'state', 'synchronized', 'observed_epoch_ms'}
        or clock['state'] != 'observed'
        or type(clock['synchronized']) is not bool
        or not isinstance(window, tuple)
        or len(window) != 2
    ):
        raise ValueError('unqualified clock observation')
    start, end = _epoch(window[0]), _epoch(window[1])
    observed = _epoch(clock['observed_epoch_ms'])
    if end < start or end - start > limit:
        raise ValueError('unqualified reference window')
    if clock['synchronized'] is False:
        return 'blocked'
    # Any actual observation time inside the independent bracket must satisfy
    # policy. Do not use midpoint or a possibly optimistic minimum as proof.
    minimum = max(start - observed, observed - end, 0)
    maximum = max(abs(start - observed), abs(end - observed))
    if minimum > limit:
        return 'blocked'
    if maximum <= limit:
        return 'observed_within_bound'
    return 'unknown'


def assess_technical_clock(
    expected_assets: object,
    clocks: object,
    reference_windows: object,
    *,
    max_skew_ms: object,
) -> TechnicalClockAssessment:
    """Assess exact bounded observations only; never validates the observer."""
    if (
        not isinstance(expected_assets, tuple)
        or len(expected_assets) != 3
        or any(not isinstance(value, str) or _ASSET.fullmatch(value) is None for value in expected_assets)
        or len(set(expected_assets)) != 3
        or not isinstance(clocks, dict)
        or not isinstance(reference_windows, dict)
        or set(clocks) != set(expected_assets)
        or set(reference_windows) != set(expected_assets)
        or type(max_skew_ms) is not int
        or not 1 <= max_skew_ms <= 60_000
    ):
        return TechnicalClockAssessment('unknown')
    try:
        states = [_clock_state(clocks[asset], reference_windows[asset], max_skew_ms) for asset in expected_assets]
    except (ValueError, TypeError):
        return TechnicalClockAssessment('unknown')
    if 'blocked' in states:
        return TechnicalClockAssessment('blocked', 3)
    if 'unknown' in states:
        return TechnicalClockAssessment('unknown', 3)
    return TechnicalClockAssessment('observed_within_bound', 3)
