"""Tests for the polling rules that keep provider load low (issue #123)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from openpublictransport import ApiConnectionError, ApiError

from custom_components.openpublictransport.const import PROVIDER_KVV, PROVIDER_VRR
from custom_components.openpublictransport.polling import (
    MAX_BACKOFF_SECONDS,
    backoff_interval,
    effective_scan_interval,
    peak_factor,
)
from custom_components.openpublictransport.sensor import PublicTransportDataUpdateCoordinator
from custom_components.openpublictransport.trip_sensor import TripDataUpdateCoordinator

BERLIN = timezone(timedelta(hours=1))


def _at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 18, hour, minute, tzinfo=BERLIN)


def test_vrr_minimum_interval():
    assert effective_scan_interval(PROVIDER_VRR, 10) == 60
    assert effective_scan_interval(PROVIDER_VRR, 120) == 120
    assert effective_scan_interval(PROVIDER_KVV, 10) == 10


@pytest.mark.parametrize(
    ("hour", "factor"),
    [(6, 1), (7, 2), (8, 2), (9, 1), (14, 1), (15, 2), (17, 2), (18, 1)],
)
def test_vrr_peak_hours(hour, factor):
    assert peak_factor(PROVIDER_VRR, _at(hour, 30)) == factor


def test_no_peak_hours_for_other_providers():
    assert peak_factor(PROVIDER_KVV, _at(8)) == 1


def test_backoff_doubles_up_to_the_cap():
    assert backoff_interval(60, 0) == 60
    assert backoff_interval(60, 1) == 120
    assert backoff_interval(60, 2) == 240
    assert backoff_interval(60, 3) == 480
    assert backoff_interval(60, 4) == MAX_BACKOFF_SECONDS
    assert backoff_interval(60, 50) == MAX_BACKOFF_SECONDS
    # An interval configured above the cap is never shortened.
    assert backoff_interval(1800, 3) == 1800


def _departure_coordinator(hass, provider=PROVIDER_VRR, scan_interval=10):
    return PublicTransportDataUpdateCoordinator(
        hass,
        provider=provider,
        place_dm="Essen",
        name_dm="Hauptbahnhof",
        station_id="20009289",
        departures_limit=10,
        scan_interval=scan_interval,
    )


async def test_departure_coordinator_enforces_vrr_minimum(hass: HomeAssistant):
    coordinator = _departure_coordinator(hass)
    assert coordinator.update_interval == timedelta(seconds=60)
    assert _departure_coordinator(hass, PROVIDER_KVV).update_interval == timedelta(seconds=10)


async def test_departure_coordinator_slows_down_in_vrr_peak(hass: HomeAssistant):
    coordinator = _departure_coordinator(hass)
    with patch("custom_components.openpublictransport.sensor.dt_util.now", return_value=_at(8)):
        coordinator._adjust_polling_interval(has_departures=True)
    assert coordinator.update_interval == timedelta(seconds=120)
    with patch("custom_components.openpublictransport.sensor.dt_util.now", return_value=_at(12)):
        coordinator._adjust_polling_interval(has_departures=True)
    assert coordinator.update_interval == timedelta(seconds=60)


@pytest.mark.parametrize("error", [ApiError("kvv", 503), ApiConnectionError("down"), RuntimeError("boom")])
async def test_departure_coordinator_backs_off_and_recovers(hass: HomeAssistant, error):
    coordinator = _departure_coordinator(hass, PROVIDER_KVV, scan_interval=60)
    with patch.object(coordinator, "_fetch_departures", AsyncMock(side_effect=error)):
        for expected in (120, 240, 480, MAX_BACKOFF_SECONDS, MAX_BACKOFF_SECONDS):
            with pytest.raises(UpdateFailed):
                await coordinator._async_update_data()
            assert coordinator.update_interval == timedelta(seconds=expected)

    with (
        patch.object(coordinator, "_fetch_departures", AsyncMock(return_value={"stopEvents": [{}]})),
        patch("custom_components.openpublictransport.sensor.dt_util.now", return_value=_at(12)),
    ):
        await coordinator._async_update_data()
    assert coordinator.update_interval == timedelta(seconds=60)
    assert coordinator._failure_count == 0


async def test_departure_coordinator_backs_off_on_empty_payload(hass: HomeAssistant):
    coordinator = _departure_coordinator(hass, PROVIDER_KVV, scan_interval=60)
    with patch.object(coordinator, "_fetch_departures", AsyncMock(return_value=None)):
        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()
    assert coordinator.update_interval == timedelta(seconds=120)


def _trip_coordinator(hass, provider=PROVIDER_VRR, scan_interval=10):
    return TripDataUpdateCoordinator(
        hass,
        provider=provider,
        origin="Essen Hbf",
        origin_city="Essen",
        destination="Bochum Hbf",
        destination_city="Bochum",
        scan_interval=scan_interval,
    )


async def test_trip_coordinator_enforces_minimum_and_backs_off(hass: HomeAssistant):
    coordinator = _trip_coordinator(hass)
    assert coordinator.update_interval == timedelta(seconds=60)

    with patch(
        "custom_components.openpublictransport.trip_sensor.async_plan_trip",
        AsyncMock(side_effect=ApiError("vrr", 500)),
    ):
        for expected in (120, 240):
            with pytest.raises(UpdateFailed):
                await coordinator._async_update_data()
            assert coordinator.update_interval == timedelta(seconds=expected)

    with (
        patch("custom_components.openpublictransport.trip_sensor.async_plan_trip", AsyncMock(return_value=[])),
        patch("custom_components.openpublictransport.trip_sensor.dt_util.now", return_value=_at(16)),
    ):
        await coordinator._async_update_data()
    # Success in VRR's afternoon peak: base interval, doubled.
    assert coordinator.update_interval == timedelta(seconds=120)
    assert coordinator._failure_count == 0


async def test_trip_coordinator_options_respect_minimum(hass: HomeAssistant):
    coordinator = _trip_coordinator(hass, scan_interval=120)
    coordinator.set_base_scan_interval(15)
    assert coordinator.update_interval == timedelta(seconds=60)
    kvv = _trip_coordinator(hass, PROVIDER_KVV, scan_interval=120)
    kvv.set_base_scan_interval(15)
    assert kvv.update_interval == timedelta(seconds=15)
