"""Polling rules that keep the load on the providers' servers low.

- Some providers set a minimum interval: VRR asked for no more requests than
  needed (issue #123), so it is polled at most once a minute.
- Some providers have peak hours in which they ask for fewer requests. VRR
  names 7-9 and 15-18 local time; the interval doubles there.
- After a failed request every provider waits longer: twice the interval, then
  four times, and so on, up to 15 minutes. A success returns to the normal
  interval.
"""

from __future__ import annotations

from datetime import datetime

from .const import PROVIDER_VRR

# Shortest interval (seconds) a provider is polled at, whatever is configured.
MIN_SCAN_INTERVAL_BY_PROVIDER: dict[str, int] = {
    PROVIDER_VRR: 60,
}

# Peak hours as [start, end) local hours, per provider.
PEAK_HOURS_BY_PROVIDER: dict[str, tuple[tuple[int, int], ...]] = {
    PROVIDER_VRR: ((7, 9), (15, 18)),
}
PEAK_FACTOR = 2

# Longest wait after repeated failures.
MAX_BACKOFF_SECONDS = 900


def effective_scan_interval(provider: str, configured: int) -> int:
    """Return the configured interval, raised to the provider's minimum."""
    minimum = MIN_SCAN_INTERVAL_BY_PROVIDER.get(provider, 0)
    return max(int(configured), minimum)


def peak_factor(provider: str, now: datetime) -> int:
    """Return PEAK_FACTOR while the provider is in its peak hours, else 1."""
    for start, end in PEAK_HOURS_BY_PROVIDER.get(provider, ()):
        if start <= now.hour < end:
            return PEAK_FACTOR
    return 1


def backoff_interval(base: int, failures: int) -> int:
    """Return the wait after `failures` failed requests in a row.

    One failure waits twice the base interval, two four times, and so on, but
    never longer than MAX_BACKOFF_SECONDS (and never shorter than the base,
    for intervals configured above that cap).
    """
    if failures <= 0:
        return base
    return max(base, min(base * 2**failures, MAX_BACKOFF_SECONDS))
