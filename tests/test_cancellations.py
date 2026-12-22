"""Cancelled trips stay listed but are not counted as on time."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
from homeassistant.util import dt as dt_util
from openpublictransport.models import UnifiedDeparture

from custom_components.openpublictransport.sensor import MultiProviderSensor

pytestmark = pytest.mark.skipif(
    "cancelled" not in UnifiedDeparture.__dataclass_fields__,
    reason="needs a python-openpublictransport release with UnifiedDeparture.cancelled",
)


def _departure(cancelled: bool, destination: str) -> UnifiedDeparture:
    when: datetime = dt_util.now() + timedelta(minutes=5)
    return UnifiedDeparture(
        line="4",
        destination=destination,
        departure_time=when.strftime("%H:%M"),
        planned_time=when.strftime("%H:%M"),
        delay=0,
        platform="",
        transportation_type="tram",
        is_realtime=True,
        minutes_until_departure=5,
        departure_time_obj=when,
        cancelled=cancelled,
    )


def test_cancelled_trip_is_listed_but_not_on_time():
    coordinator = MagicMock()
    coordinator.provider = "vbn_otp"
    coordinator.departures_limit = 10
    coordinator.provider_instance.get_timezone.return_value = "Europe/Berlin"
    coordinator.provider_instance.parse_departure.side_effect = [
        _departure(True, "Arsten"),
        _departure(False, "Lilienthal"),
    ]
    entry = MagicMock()
    entry.data = {}
    entry.options = {}

    sensor = MultiProviderSensor(coordinator, entry, ["tram"])
    sensor._process_departure_data({"stopEvents": [{}, {}]})
    attributes = sensor.extra_state_attributes

    assert [d["cancelled"] for d in attributes["departures"]] == [True, False]
    assert attributes["on_time_count"] == 1
    assert attributes["delayed_count"] == 0
