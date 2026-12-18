"""Dynamic trips (issue #119): destination from an entity, polling only while active."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openpublictransport.const import (
    CONF_SCAN_INTERVAL,
    CONF_TRIP_ACTIVE_ENTITY,
    CONF_TRIP_DESTINATION_ENTITY,
    DOMAIN,
)
from custom_components.openpublictransport.filters import trip_dynamic_discriminator, trip_dynamic_label
from custom_components.openpublictransport.trip_sensor import (
    CONF_IS_TRIP,
    CONF_TRIP_DESTINATION,
    CONF_TRIP_DESTINATION_CITY,
    CONF_TRIP_ORIGIN,
    CONF_TRIP_ORIGIN_CITY,
    CONF_TRIP_PROVIDER,
    TripDataUpdateCoordinator,
    TripSensor,
)

PLAN = "custom_components.openpublictransport.trip_sensor.async_plan_trip"
GET_PROVIDER = "custom_components.openpublictransport.trip_sensor.get_provider"
JOURNEYS = [{"departure": "10:00", "arrival": "10:30", "duration_minutes": 30}]


def _coordinator(hass, destination_entity=None, active_entity=None):
    return TripDataUpdateCoordinator(
        hass,
        provider="vrr",
        origin="Düsseldorf Hbf",
        origin_city="Düsseldorf",
        destination="Köln Hbf",
        destination_city="Köln",
        scan_interval=120,
        dest_id="de:05315:11201",
        destination_entity=destination_entity,
        active_entity=active_entity,
    )


def _provider(*results):
    provider = MagicMock()
    provider.search_stops = AsyncMock(side_effect=list(results))
    return provider


async def test_static_trip_is_unchanged(hass: HomeAssistant):
    coordinator = _coordinator(hass)
    with patch(PLAN, new_callable=AsyncMock, return_value=JOURNEYS) as plan, patch(GET_PROVIDER) as get_provider:
        assert await coordinator._async_update_data() == JOURNEYS
    get_provider.assert_not_called()
    assert plan.call_args.args[4:6] == ("Köln Hbf", "Köln")
    assert plan.call_args.kwargs["dest_id"] == "de:05315:11201"
    assert coordinator.paused is False


async def test_destination_entity_replaces_destination(hass: HomeAssistant):
    hass.states.async_set("input_text.ziel", "Essen Hbf")
    coordinator = _coordinator(hass, destination_entity="input_text.ziel")
    provider = _provider([{"id": "de:05113:9289", "name": "Essen Hbf", "place": "Essen"}])
    with patch(PLAN, new_callable=AsyncMock, return_value=JOURNEYS) as plan, patch(GET_PROVIDER, return_value=provider):
        await coordinator._async_update_data()
        # Same text again: no second search.
        await coordinator._async_update_data()

    provider.search_stops.assert_awaited_once_with("Essen Hbf")
    assert plan.call_args.args[4:6] == ("Essen Hbf", "Essen")
    assert plan.call_args.kwargs["dest_id"] == "de:05113:9289"
    assert coordinator.active_destination == ("Essen Hbf", "Essen", "de:05113:9289")


@pytest.mark.parametrize("state", ["", "unknown", "unavailable"])
async def test_empty_destination_entity_falls_back(hass: HomeAssistant, state):
    hass.states.async_set("input_text.ziel", state)
    coordinator = _coordinator(hass, destination_entity="input_text.ziel")
    with patch(PLAN, new_callable=AsyncMock, return_value=JOURNEYS) as plan, patch(GET_PROVIDER) as get_provider:
        await coordinator._async_update_data()
    get_provider.assert_not_called()
    assert plan.call_args.kwargs["dest_id"] == "de:05315:11201"


async def test_unknown_destination_fails_the_update(hass: HomeAssistant):
    hass.states.async_set("input_text.ziel", "Nirgendwo")
    coordinator = _coordinator(hass, destination_entity="input_text.ziel")
    with patch(PLAN, new_callable=AsyncMock) as plan, patch(GET_PROVIDER, return_value=_provider([])):
        with pytest.raises(UpdateFailed, match="no stop found for 'Nirgendwo'"):
            await coordinator._async_update_data()
    plan.assert_not_called()


async def test_inactive_trip_makes_no_request(hass: HomeAssistant):
    hass.states.async_set("input_boolean.pendeln", "off")
    coordinator = _coordinator(hass, active_entity="input_boolean.pendeln")
    coordinator.data = JOURNEYS
    with patch(PLAN, new_callable=AsyncMock) as plan:
        assert await coordinator._async_update_data() == JOURNEYS
    plan.assert_not_called()
    assert coordinator.paused is True

    hass.states.async_set("input_boolean.pendeln", "on")
    with patch(PLAN, new_callable=AsyncMock, return_value=[]) as plan:
        assert await coordinator._async_update_data() == []
    plan.assert_awaited_once()
    assert coordinator.paused is False


async def test_missing_active_entity_keeps_polling(hass: HomeAssistant):
    coordinator = _coordinator(hass, active_entity="input_boolean.gibt_es_nicht")
    assert coordinator.is_active() is True


async def test_entity_change_triggers_refresh(hass: HomeAssistant):
    hass.states.async_set("input_select.ziel", "Essen Hbf")
    hass.states.async_set("input_boolean.pendeln", "on")
    coordinator = _coordinator(hass, destination_entity="input_select.ziel", active_entity="input_boolean.pendeln")
    coordinator.async_request_refresh = AsyncMock()
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="dyn",
        data={
            CONF_TRIP_PROVIDER: "vrr",
            CONF_TRIP_ORIGIN: "Düsseldorf Hbf",
            CONF_TRIP_ORIGIN_CITY: "Düsseldorf",
            CONF_TRIP_DESTINATION: "Köln Hbf",
            CONF_TRIP_DESTINATION_CITY: "Köln",
            CONF_IS_TRIP: True,
            CONF_SCAN_INTERVAL: 120,
            CONF_TRIP_DESTINATION_ENTITY: "input_select.ziel",
            CONF_TRIP_ACTIVE_ENTITY: "input_boolean.pendeln",
        },
    )
    sensor = TripSensor(coordinator, entry)
    sensor.hass = hass
    sensor._track_dynamic_entities()

    hass.states.async_set("input_select.ziel", "Bochum Hbf")
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 1

    # Attribute-only change: no refresh.
    hass.states.async_set("input_select.ziel", "Bochum Hbf", {"options": ["Bochum Hbf"]})
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 1

    hass.states.async_set("input_boolean.pendeln", "off")
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 2

    attrs = sensor.extra_state_attributes
    assert attrs["destination_entity"] == "input_select.ziel"
    assert attrs["active_entity"] == "input_boolean.pendeln"
    assert "paused" in attrs

    await sensor.async_will_remove_from_hass()
    hass.states.async_set("input_select.ziel", "Essen Hbf")
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 2


async def test_options_update_sets_and_clears_entities(hass: HomeAssistant):
    coordinator = _coordinator(hass)
    coordinator.async_request_refresh = AsyncMock()
    base = {
        CONF_TRIP_PROVIDER: "vrr",
        CONF_TRIP_ORIGIN: "Düsseldorf Hbf",
        CONF_TRIP_ORIGIN_CITY: "Düsseldorf",
        CONF_TRIP_DESTINATION: "Köln Hbf",
        CONF_TRIP_DESTINATION_CITY: "Köln",
        CONF_IS_TRIP: True,
    }
    sensor = TripSensor(coordinator, MockConfigEntry(domain=DOMAIN, data=base))
    sensor.hass = hass

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=base,
        options={CONF_TRIP_DESTINATION_ENTITY: "input_text.ziel", CONF_TRIP_ACTIVE_ENTITY: "switch.pendeln"},
    )
    await sensor._async_update_listener(hass, entry)
    assert coordinator.destination_entity == "input_text.ziel"
    assert coordinator.active_entity == "switch.pendeln"
    assert sensor._unsub_dynamic is not None

    cleared = MockConfigEntry(
        domain=DOMAIN, data=base, options={CONF_TRIP_DESTINATION_ENTITY: "", CONF_TRIP_ACTIVE_ENTITY: ""}
    )
    await sensor._async_update_listener(hass, cleared)
    assert coordinator.destination_entity is None
    assert coordinator.active_entity is None
    assert sensor._unsub_dynamic is None


def test_dynamic_discriminator_and_label():
    assert trip_dynamic_discriminator({}) == ""
    assert trip_dynamic_label({}) == ""
    a = trip_dynamic_discriminator({CONF_TRIP_DESTINATION_ENTITY: "input_text.ziel"})
    b = trip_dynamic_discriminator({CONF_TRIP_DESTINATION_ENTITY: "input_text.ziel", CONF_TRIP_ACTIVE_ENTITY: "x.y"})
    assert a and b and a != b
    assert trip_dynamic_label({CONF_TRIP_DESTINATION_ENTITY: "input_text.ziel"}) == "to input_text.ziel"


# ── names without a city (cosmetics) ──────────────────────────────────────────


async def test_names_have_no_dangling_comma_without_city(hass: HomeAssistant):
    from custom_components.openpublictransport.trip_sensor import trip_device_name

    coordinator = TripDataUpdateCoordinator(
        hass,
        provider="kvv",
        origin="Rastatt, Bernhardusbrunnen",
        origin_city="",
        destination="Karlsruhe, Hauptfriedhof",
        destination_city="",
    )
    assert trip_device_name(coordinator) == "Rastatt, Bernhardusbrunnen → Karlsruhe, Hauptfriedhof"
    sensor = TripSensor(coordinator, MockConfigEntry(domain=DOMAIN, data={CONF_IS_TRIP: True}))
    coordinator.data = JOURNEYS
    attrs = sensor.extra_state_attributes
    assert attrs["origin"] == "Rastatt, Bernhardusbrunnen"
    assert attrs["destination"] == "Karlsruhe, Hauptfriedhof"


async def test_coordinator_name_follows_dynamic_destination(hass: HomeAssistant):
    hass.states.async_set("input_text.ziel", "Essen Hbf")
    coordinator = _coordinator(hass, destination_entity="input_text.ziel")
    provider = _provider([{"id": "de:05113:9289", "name": "Essen Hbf", "place": "Essen"}])
    with patch(PLAN, new_callable=AsyncMock, return_value=JOURNEYS), patch(GET_PROVIDER, return_value=provider):
        await coordinator._async_update_data()
    assert coordinator.name == "Trip Düsseldorf Hbf → Essen Hbf"
