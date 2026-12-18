"""Trip sensor for Open Public Transport integration.

Polls for route options from A to B and shows the next best connection.
Created via the plan_trip config flow.
"""

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from openpublictransport import (
    ApiConnectionError,
    ApiError,
    ApiTimeoutError,
    AuthenticationError,
    OpenPublicTransportError,
)
from openpublictransport.providers import get_provider

from .const import (
    CONF_ARRIVAL_OFFSET,
    CONF_ARRIVAL_TIME,
    CONF_ARRIVAL_TIME_ENTITY,
    CONF_ENTRY_LABEL,
    CONF_ENTRY_SUFFIX,
    CONF_LINE_FILTER,
    CONF_OTP_BASE_URL,
    CONF_OTP_CUSTOM_API_KEY,
    CONF_SCAN_INTERVAL,
    CONF_TRANSPORTATION_TYPES,
    CONF_TRIP_ACTIVE_ENTITY,
    CONF_TRIP_DESTINATION_ENTITY,
    CONF_VBN_API_KEY,
    CONF_WALKING_TIME,
    DEFAULT_ARRIVAL_OFFSET,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_WALKING_TIME,
    DOMAIN,
    TRANSPORTATION_TYPES,
)
from .filters import current_trip_arrival, trip_arrival_label
from .polling import backoff_interval, effective_scan_interval, peak_factor
from .sensor import _RESTORE_SKIP_ATTRS
from .trip import TripOptionNotSupportedError, async_plan_trip

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)

CONF_TRIP_ORIGIN = "trip_origin"
CONF_TRIP_ORIGIN_CITY = "trip_origin_city"
CONF_TRIP_DESTINATION = "trip_destination"
CONF_TRIP_DESTINATION_CITY = "trip_destination_city"
CONF_TRIP_PROVIDER = "trip_provider"
CONF_IS_TRIP = "is_trip"
# Optional via stop with a minimum stay there (issue #110).
CONF_TRIP_VIA = "trip_via"
CONF_TRIP_VIA_CITY = "trip_via_city"
CONF_TRIP_VIA_ID = "trip_via_id"
CONF_TRIP_VIA_DWELL = "trip_via_dwell_minutes"

# Legs that are not a vehicle ride carry no line and no selectable transport
# type, so neither filter has anything to say about them.
_NON_VEHICLE_LEG_TYPES = frozenset({"walk", "bicycle", ""})


def _trip_line_filter(config_entry: ConfigEntry) -> set[str]:
    """Return the entry's line filter, lowercased; empty means "every line"."""
    raw = config_entry.options.get(CONF_LINE_FILTER, config_entry.data.get(CONF_LINE_FILTER, ""))
    return {line.strip().lower() for line in str(raw or "").split(",") if line.strip()}


def _entry_value(config_entry: ConfigEntry, key: str) -> Optional[str]:
    """An optional entity setting; options win, an emptied field clears it."""
    return config_entry.options.get(key, config_entry.data.get(key)) or None


def _trip_transport_types(config_entry: ConfigEntry) -> set[str]:
    """Return the transport types the entry allows.

    Restricted to the types the options flow can actually deselect: a journey on
    a ferry or a taxi must not disappear just because those are absent from a
    four-checkbox form that never offered them.
    """
    configured = config_entry.options.get(
        CONF_TRANSPORTATION_TYPES,
        config_entry.data.get(CONF_TRANSPORTATION_TYPES, list(TRANSPORTATION_TYPES)),
    )
    return set(configured or TRANSPORTATION_TYPES) & set(TRANSPORTATION_TYPES)


class TripDataUpdateCoordinator(DataUpdateCoordinator):
    """Coordinator for trip planning data."""

    def __init__(
        self,
        hass: HomeAssistant,
        provider: str,
        origin: str,
        origin_city: str,
        destination: str,
        destination_city: str,
        scan_interval: int = 120,
        origin_id: Optional[str] = None,
        dest_id: Optional[str] = None,
        api_key: Optional[str] = None,
        custom_url: Optional[str] = None,
        walking_time: int = DEFAULT_WALKING_TIME,
        line_filter: Optional[set[str]] = None,
        transport_types: Optional[set[str]] = None,
        arrival_time: Optional[str] = None,
        arrival_time_entity: Optional[str] = None,
        arrival_offset: int = DEFAULT_ARRIVAL_OFFSET,
        via: Optional[str] = None,
        via_city: Optional[str] = None,
        via_id: Optional[str] = None,
        via_dwell_minutes: int = 0,
        destination_entity: Optional[str] = None,
        active_entity: Optional[str] = None,
    ):
        """Initialize."""
        # Raised to the provider's minimum (VRR, issue #123).
        self._base_scan_interval = effective_scan_interval(provider, scan_interval)
        # Failed requests in a row; drives the backoff.
        self._failure_count = 0
        super().__init__(
            hass,
            _LOGGER,
            name=f"Trip {origin} → {destination}",
            update_interval=timedelta(seconds=self._base_scan_interval),
        )
        self.provider = provider
        self.origin = origin
        self.origin_city = origin_city
        self.destination = destination
        self.destination_city = destination_city
        self.origin_id = origin_id
        self.dest_id = dest_id
        self.api_key = api_key
        self.custom_url = custom_url
        self.walking_time = walking_time
        # The same filters the departure board applies, honoured for trips too:
        # they were configurable on a trip device but changed nothing (issue #87).
        self.line_filter = line_filter or set()
        self.transport_types = transport_types if transport_types is not None else set(TRANSPORTATION_TYPES)
        # "HH:MM" target arrival time — switches the trip to "arrive by" mode
        # (e.g. arrive 15 min before a child's first lesson) instead of "best
        # connection from now". None/empty keeps the original behaviour.
        self.arrival_time = arrival_time
        # Entity ID (input_datetime/sensor) read fresh on every poll — lets the
        # target track a schedule that shifts day to day (e.g. a substitute
        # teacher moving the first lesson). Takes priority over arrival_time
        # whenever it resolves to a valid time.
        self.arrival_time_entity = arrival_time_entity
        self.arrival_offset = arrival_offset
        # Every connection runs through this stop, staying at least
        # via_dwell_minutes there (issue #110). None = direct.
        self.via = via or None
        self.via_city = via_city or ""
        self.via_id = via_id or None
        self.via_dwell_minutes = int(via_dwell_minutes or 0)
        # The actual target arrival used on the last refresh (static, entity-
        # sourced, or none) — surfaced to the sensor so the dashboard can show
        # what time it's really planning against.
        self.last_target_arrival: Optional[datetime] = None
        # Mirrors PublicTransportDataUpdateCoordinator so diagnostics can report
        # it for trip entries too (issue #58).
        self.last_update_success_time: Optional[datetime] = None
        # Dynamic trips (issue #119). destination_entity's state, when it has
        # one, replaces the configured destination; the configured one is the
        # fallback. While active_entity is off, no request is made at all.
        self.destination_entity = destination_entity or None
        self.active_entity = active_entity or None
        self.paused = False
        # The destination the last refresh planned to (name, city, id).
        self.active_destination: tuple[str, str, Optional[str]] = (destination, destination_city, dest_id)
        # Search text → resolved stop, so an unchanged entity costs no search.
        self._destination_cache: Dict[str, tuple[str, str, Optional[str]]] = {}

    def is_active(self) -> bool:
        """False only while the active entity is explicitly off.

        A missing or unavailable entity keeps polling: a broken helper should
        not silently freeze the trip.
        """
        if not self.active_entity:
            return True
        state = self.hass.states.get(self.active_entity)
        return state is None or state.state != STATE_OFF

    async def _resolve_destination(self) -> tuple[str, str, Optional[str]]:
        """Return (name, city, id) of the stop to plan to on this refresh.

        Reads destination_entity's state and looks it up with the provider's
        stop search (first match wins, cached per text). An empty or
        unavailable entity falls back to the configured destination.
        """
        configured = (self.destination, self.destination_city, self.dest_id)
        if not self.destination_entity:
            return configured
        state = self.hass.states.get(self.destination_entity)
        text = str(state.state).strip() if state is not None else ""
        if not text or text in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            _LOGGER.debug(
                "Trip %s: %s has no usable state, using the configured destination",
                self.origin,
                self.destination_entity,
            )
            return configured
        key = text.casefold()
        if key not in self._destination_cache:
            provider = get_provider(
                self.provider, async_get_clientsession(self.hass), api_key=self.api_key, custom_url=self.custom_url
            )
            if provider is None:
                raise UpdateFailed(f"{self.provider}: provider not available")
            try:
                stops = await provider.search_stops(text)
            except OpenPublicTransportError as err:
                raise UpdateFailed(f"{self.provider}: stop search for {text!r} failed ({err})") from err
            if not stops:
                raise UpdateFailed(f"{self.provider}: no stop found for {text!r} from {self.destination_entity}")
            stop = stops[0]
            self._destination_cache[key] = (
                str(stop.get("name") or text),
                str(stop.get("place") or ""),
                str(stop.get("id") or "") or None,
            )
        return self._destination_cache[key]

    def set_base_scan_interval(self, scan_interval: int) -> None:
        """Apply a new configured interval, raised to the provider's minimum."""
        self._base_scan_interval = effective_scan_interval(self.provider, scan_interval)
        self._failure_count = 0
        self.update_interval = timedelta(seconds=self._base_scan_interval)

    def _next_interval(self, failed: bool) -> None:
        """Back off after failures; otherwise poll at the base interval.

        Providers with peak hours (VRR) are polled half as often during them.
        """
        if failed:
            self._failure_count += 1
            seconds = backoff_interval(self._base_scan_interval, self._failure_count)
        else:
            self._failure_count = 0
            seconds = self._base_scan_interval * peak_factor(self.provider, dt_util.now())
        self.update_interval = timedelta(seconds=seconds)

    async def _async_update_data(self) -> Optional[List[Dict[str, Any]]]:
        """Fetch trip data and set the interval until the next fetch."""
        try:
            data = await self._async_fetch_trip()
        except UpdateFailed:
            self._next_interval(failed=True)
            raise
        self._next_interval(failed=False)
        return data

    async def _async_fetch_trip(self) -> Optional[List[Dict[str, Any]]]:
        """Fetch trip data."""
        # Paused by its active entity (issue #119): keep the last result and
        # make no request. Turning the entity on triggers a refresh.
        self.paused = not self.is_active()
        if self.paused:
            return self.data
        destination, destination_city, dest_id = await self._resolve_destination()
        self.active_destination = (destination, destination_city, dest_id)
        # HA's own "Finished fetching …" lines use the coordinator name; keep it
        # on the destination actually planned to.
        self.name = f"Trip {self.origin} → {destination}"
        # Ask for connections the traveller can still reach: with a walking time
        # configured, the first one that counts leaves that many minutes from now.
        # Without one, pass None so the provider anchors on its own clock.
        earliest = dt_util.now() + timedelta(minutes=self.walking_time) if self.walking_time else None

        # Arrive-by mode targets the next occurrence of a target HH:MM — today
        # if it's still ahead, otherwise tomorrow — instead of asking for the
        # next connection from now. A configured entity (e.g. an input_datetime
        # kept in sync with the school timetable) is read fresh on every poll
        # and wins over the static arrival_time whenever it resolves.
        target_arrival = None
        if self.arrival_time_entity:
            target_arrival = self._resolve_arrival_from_entity()
        if target_arrival is None and self.arrival_time:
            target_arrival = _next_arrival_datetime(self.arrival_time)
        self.last_target_arrival = target_arrival

        try:
            data = await async_plan_trip(
                self.hass,
                self.provider,
                self.origin,
                self.origin_city,
                destination,
                destination_city,
                departure_time=None if target_arrival else earliest,
                origin_id=self.origin_id,
                dest_id=dest_id,
                api_key=self.api_key,
                custom_url=self.custom_url,
                arrival_time=target_arrival,
                via_id=self.via_id,
                via_name=self.via,
                via_place=self.via_city,
                via_dwell_minutes=self.via_dwell_minutes,
            )
        except TripOptionNotSupportedError as err:
            # Planning without the via the user set up would show a journey
            # they did not ask for; stay unavailable and say why.
            raise UpdateFailed(str(err)) from err
        except AuthenticationError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ApiError as err:
            # Without this the entity stayed "available" through an outage,
            # silently serving its last known connection (#88).
            raise UpdateFailed(f"{self.provider}: HTTP {err.status}") from err
        except (ApiTimeoutError, ApiConnectionError) as err:
            raise UpdateFailed(f"{self.provider}: unreachable ({err})") from err
        except OpenPublicTransportError as err:
            raise UpdateFailed(f"{self.provider}: {err}") from err
        if data is not None:
            # `None` is a failed or unsupported lookup; an empty list is a
            # successful query that simply found no connection (EFA's
            # _parse_journeys returns [] for an empty board). Both leave
            # last_update_success True, so only the former must skip the stamp.
            self.last_update_success_time = dt_util.now()
            data = self._drop_departed(data)
            data = self._apply_filters(data)
            if target_arrival is not None:
                data = _latest_arrivals_first(data, target_arrival)
        return data

    def _apply_filters(self, journeys: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Drop connections that use a line or transport type the entry excludes.

        A trip is only wanted if *every* vehicle on it is wanted, so one
        disallowed leg removes the whole connection — a journey that ends on the
        400 bus is not a U43 journey. A leg whose transport type could not be
        resolved is left alone: filtering on a guess would hide connections the
        provider did describe correctly.
        """
        if not self.line_filter and self.transport_types >= set(TRANSPORTATION_TYPES):
            return journeys

        kept = [journey for journey in journeys if self._journey_allowed(journey)]
        if len(kept) < len(journeys):
            _LOGGER.debug(
                "Trip %s → %s: %s of %s connection(s) filtered out (lines=%s, types=%s)",
                self.origin,
                self.active_destination[0],
                len(journeys) - len(kept),
                len(journeys),
                sorted(self.line_filter) or "all",
                sorted(self.transport_types),
            )
        return kept

    def _journey_allowed(self, journey: Dict[str, Any]) -> bool:
        """Return True when every vehicle leg of a journey passes both filters."""
        for leg in journey.get("legs", []):
            transport_type = str(leg.get("transport_type") or "").lower()
            if transport_type in _NON_VEHICLE_LEG_TYPES:
                continue
            if transport_type in TRANSPORTATION_TYPES and transport_type not in self.transport_types:
                return False
            line = str(leg.get("line") or "").strip().lower()
            if self.line_filter and line and line not in self.line_filter:
                return False
        return True

    def _resolve_arrival_from_entity(self) -> Optional[datetime]:
        """Read today's target arrival time from `arrival_time_entity`.

        Returns None (falling back to the static `arrival_time`, if any) when
        the entity is missing, unavailable, or its state can't be read as a
        time — a schedule automation lagging behind should degrade gracefully,
        not break the trip sensor.
        """
        state = self.hass.states.get(self.arrival_time_entity)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            _LOGGER.debug(
                "Trip %s → %s: arrival_time_entity %s has no usable state",
                self.origin,
                self.active_destination[0],
                self.arrival_time_entity,
            )
            return None

        hhmm = _extract_hhmm(state.state)
        if hhmm is None:
            _LOGGER.warning(
                "Trip %s → %s: could not parse a time from %s's state %r",
                self.origin,
                self.active_destination[0],
                self.arrival_time_entity,
                state.state,
            )
            return None

        target = _next_arrival_datetime(hhmm)
        if target is None:
            return None
        return target - timedelta(minutes=self.arrival_offset)

    def _drop_departed(self, journeys: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Drop connections that have already left.

        EFA anchors the requested time on the first *vehicle* departure and
        back-dates the walk to the platform, so its first journey has regularly
        already started — which is what put a past connection into the sensor
        state in issue #72. A journey whose departure cannot be parsed is kept:
        better an unrated connection than an empty sensor.
        """
        cutoff = dt_util.now() + timedelta(minutes=self.walking_time)
        reachable = [
            journey
            for journey in journeys
            if (departure := dt_util.parse_datetime(journey.get("departure_timestamp") or "")) is None
            or departure >= cutoff
        ]
        if len(reachable) < len(journeys):
            _LOGGER.debug(
                "Trip %s → %s: dropped %s connection(s) departing before %s",
                self.origin,
                self.active_destination[0],
                len(journeys) - len(reachable),
                cutoff.isoformat(),
            )
        return reachable


def _latest_arrivals_first(journeys: List[Dict[str, Any]], target: datetime) -> List[Dict[str, Any]]:
    """Order arrive-by results so the sensor shows the latest connection that makes it.

    Providers answer an arrive-by query with connections *around* the target
    and in ascending order (EFA even returns one arriving after it), so the
    first entry was not the "latest one that still arrives by" the entry asks
    for. Connections arriving after the target are dropped; one whose arrival
    cannot be parsed is kept at the end.
    """

    def arrival(journey: Dict[str, Any]) -> Optional[datetime]:
        return dt_util.parse_datetime(journey.get("arrival_timestamp") or "")

    in_time = [j for j in journeys if (arrival(j) is None or arrival(j) <= target)]
    known = sorted((j for j in in_time if arrival(j) is not None), key=arrival, reverse=True)
    return known + [j for j in in_time if arrival(j) is None]


def _next_arrival_datetime(time_str: str) -> Optional[datetime]:
    """Return the next local occurrence of an "HH:MM" time, today or tomorrow.

    Rolls over to tomorrow once today's occurrence has already passed, so a
    school-run trip planner keeps targeting a real, still-reachable arrival
    instead of silently falling back to "now".
    """
    try:
        hour, minute = (int(part) for part in time_str.split(":", 1))
    except (ValueError, AttributeError):
        return None

    now = dt_util.now()
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def _extract_hhmm(value: str) -> Optional[str]:
    """Pull an "HH:MM" time-of-day out of an entity state string.

    Covers the shapes a source entity is likely to hold: an `input_datetime`
    state ("07:45:00" time-only, or "2026-09-15 07:45:00" with a date), and a
    timestamp `sensor` state (ISO-8601, e.g. "2026-09-15T07:45:00+02:00").
    """
    dt = dt_util.parse_datetime(value)
    if dt is not None:
        return dt_util.as_local(dt).strftime("%H:%M")

    parts = value.split(":")
    if len(parts) < 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def trip_entity_key(coordinator: "TripDataUpdateCoordinator", config_entry: Optional[ConfigEntry] = None) -> str:
    """Return the key the trip entity's unique_id and device identifier build on.

    Historically ``f"{provider}_trip_{origin_city}_{origin}_{dest_city}_{dest}"``,
    which collides when the same route is configured twice with a different
    arrival time. Entries created with a target arrival carry a stable
    discriminator in ``entry.data[CONF_ENTRY_SUFFIX]`` and append it here —
    mirrors ``station_entity_key`` in sensor.py (issue #55).

    Entries without that key — every trip entry that existed before arrival
    times were added — get the exact legacy string back, so no existing
    entity or device is renamed.
    """
    base = (
        (
            f"{coordinator.provider}_trip_"
            f"{coordinator.origin_city}_{coordinator.origin}_{coordinator.destination_city}_{coordinator.destination}"
        )
        .lower()
        .replace(" ", "_")
    )

    suffix = ""
    if config_entry is not None:
        suffix = str(config_entry.data.get(CONF_ENTRY_SUFFIX) or "").strip()

    return f"{base}_{suffix}" if suffix else base


def _place(name: Any, city: Any) -> str:
    """ "Stop, City" without a dangling ", " when the provider gave no city."""
    return ", ".join(str(part).strip() for part in (name, city) if str(part or "").strip())


def trip_device_name(coordinator: "TripDataUpdateCoordinator", config_entry: Optional[ConfigEntry] = None) -> str:
    """Return the device name, disambiguated when a route is configured twice.

    Without a discriminator this is the historical "Origin, City → Dest,
    City", so no pre-existing device is renamed. A deliberate duplicate (a
    second arrival time for the same route) gets its arrival config appended
    so the two are told apart in the UI — mirrors ``station_device_name``.
    """
    base = (
        f"{_place(coordinator.origin, coordinator.origin_city)} → "
        f"{_place(coordinator.destination, coordinator.destination_city)}"
    )
    # Only entries with a via stop get it in their name, so no existing device
    # is renamed (issue #110).
    via = getattr(coordinator, "via", None)
    if isinstance(via, str) and via:
        dwell = getattr(coordinator, "via_dwell_minutes", 0)
        base = f"{base} via {via}" + (f" ({dwell} min)" if isinstance(dwell, int) and dwell else "")

    if config_entry is None or not str(config_entry.data.get(CONF_ENTRY_SUFFIX) or "").strip():
        return base

    label = (
        trip_arrival_label(current_trip_arrival(config_entry))
        or str(config_entry.data.get(CONF_ENTRY_LABEL) or "").strip()
    )

    return f"{base} ({label})" if label else base


async def async_setup_trip_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
) -> bool:
    """Set up a trip sensor from a config entry."""
    provider = config_entry.data[CONF_TRIP_PROVIDER]
    origin = config_entry.data[CONF_TRIP_ORIGIN]
    origin_city = config_entry.data[CONF_TRIP_ORIGIN_CITY]
    destination = config_entry.data[CONF_TRIP_DESTINATION]
    destination_city = config_entry.data[CONF_TRIP_DESTINATION_CITY]
    origin_id = config_entry.data.get("trip_origin_id")
    dest_id = config_entry.data.get("trip_destination_id")
    # Options win over data — both are configurable after setup via the options flow
    scan_interval = config_entry.options.get(
        CONF_SCAN_INTERVAL, config_entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    )
    walking_time = config_entry.options.get(
        CONF_WALKING_TIME, config_entry.data.get(CONF_WALKING_TIME, DEFAULT_WALKING_TIME)
    )
    arrival_time = config_entry.options.get(CONF_ARRIVAL_TIME, config_entry.data.get(CONF_ARRIVAL_TIME)) or None
    arrival_time_entity = (
        config_entry.options.get(CONF_ARRIVAL_TIME_ENTITY, config_entry.data.get(CONF_ARRIVAL_TIME_ENTITY)) or None
    )
    arrival_offset = config_entry.options.get(
        CONF_ARRIVAL_OFFSET, config_entry.data.get(CONF_ARRIVAL_OFFSET, DEFAULT_ARRIVAL_OFFSET)
    )

    # Resolve API key and custom URL based on provider
    if provider == "vbn_otp":
        api_key = config_entry.data.get(CONF_VBN_API_KEY)
        custom_url = None
    elif provider == "otp_custom":
        api_key = config_entry.data.get(CONF_OTP_CUSTOM_API_KEY)
        custom_url = config_entry.data.get(CONF_OTP_BASE_URL)
    else:
        api_key = None
        custom_url = None

    coordinator = TripDataUpdateCoordinator(
        hass,
        provider,
        origin,
        origin_city,
        destination,
        destination_city,
        scan_interval,
        origin_id=origin_id,
        dest_id=dest_id,
        api_key=api_key,
        custom_url=custom_url,
        walking_time=walking_time,
        line_filter=_trip_line_filter(config_entry),
        transport_types=_trip_transport_types(config_entry),
        arrival_time=arrival_time,
        arrival_time_entity=arrival_time_entity,
        arrival_offset=arrival_offset,
        via=config_entry.data.get(CONF_TRIP_VIA),
        via_city=config_entry.data.get(CONF_TRIP_VIA_CITY),
        via_id=config_entry.data.get(CONF_TRIP_VIA_ID),
        via_dwell_minutes=config_entry.data.get(CONF_TRIP_VIA_DWELL, 0),
        destination_entity=_entry_value(config_entry, CONF_TRIP_DESTINATION_ENTITY),
        active_entity=_entry_value(config_entry, CONF_TRIP_ACTIVE_ENTITY),
    )

    config_entry.runtime_data = coordinator

    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(config_entry, ["sensor"])

    return True


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up trip sensor platform."""
    if not config_entry.data.get(CONF_IS_TRIP):
        return

    coordinator = config_entry.runtime_data
    if not coordinator:
        return

    async_add_entities([TripSensor(coordinator, config_entry)])


class TripSensor(CoordinatorEntity, RestoreEntity, SensorEntity):
    """Sensor showing the next best trip from A to B."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TripDataUpdateCoordinator,
        config_entry: ConfigEntry,
    ):
        """Initialize."""
        super().__init__(coordinator)
        self._config_entry = config_entry
        self._attr_icon = "mdi:routes"
        self._restored_state: str | None = None
        self._restored_attributes: dict[str, Any] = {}
        self._unsub_dynamic = None

        provider = coordinator.provider

        self._attr_unique_id = trip_entity_key(coordinator, config_entry)
        self._attr_name = None  # device name IS the entity name

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=trip_device_name(coordinator, config_entry),
            manufacturer=f"{provider.upper()} Public Transport",
            model="Trip Planner",
        )

        # Listen to options updates — without this a changed walking time or
        # scan interval only took effect after a restart.
        self._config_entry.async_on_unload(self._config_entry.add_update_listener(self._async_update_listener))

    async def _async_update_listener(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Handle options update."""
        self.coordinator.walking_time = config_entry.options.get(
            CONF_WALKING_TIME,
            config_entry.data.get(CONF_WALKING_TIME, DEFAULT_WALKING_TIME),
        )
        self.coordinator.arrival_time = (
            config_entry.options.get(CONF_ARRIVAL_TIME, config_entry.data.get(CONF_ARRIVAL_TIME)) or None
        )
        self.coordinator.arrival_time_entity = (
            config_entry.options.get(CONF_ARRIVAL_TIME_ENTITY, config_entry.data.get(CONF_ARRIVAL_TIME_ENTITY)) or None
        )
        self.coordinator.arrival_offset = config_entry.options.get(
            CONF_ARRIVAL_OFFSET, config_entry.data.get(CONF_ARRIVAL_OFFSET, DEFAULT_ARRIVAL_OFFSET)
        )
        scan_interval = config_entry.options.get(
            CONF_SCAN_INTERVAL,
            config_entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
        self.coordinator.set_base_scan_interval(scan_interval)
        self.coordinator.line_filter = _trip_line_filter(config_entry)
        self.coordinator.transport_types = _trip_transport_types(config_entry)
        self.coordinator.destination_entity = _entry_value(config_entry, CONF_TRIP_DESTINATION_ENTITY)
        self.coordinator.active_entity = _entry_value(config_entry, CONF_TRIP_ACTIVE_ENTITY)
        self._track_dynamic_entities()

        await self.coordinator.async_request_refresh()

    def _track_dynamic_entities(self) -> None:
        """Refresh as soon as the destination or active entity changes (issue #119)."""
        if self._unsub_dynamic is not None:
            self._unsub_dynamic()
            self._unsub_dynamic = None
        if self.hass is None:
            return
        watched = [e for e in (self.coordinator.destination_entity, self.coordinator.active_entity) if e]
        if watched:
            self._unsub_dynamic = async_track_state_change_event(self.hass, watched, self._async_dynamic_changed)

    @callback
    def _async_dynamic_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if old is not None and new is not None and old.state == new.state:
            return  # attribute-only change
        self.hass.async_create_task(self.coordinator.async_request_refresh())

    def _dynamic_attrs(self) -> dict[str, Any]:
        return _dynamic_trip_attrs(self.coordinator)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_dynamic is not None:
            self._unsub_dynamic()
            self._unsub_dynamic = None
        await super().async_will_remove_from_hass()

    async def async_added_to_hass(self) -> None:
        """Restore the last trip so the sensor isn't blank right after a restart.

        Only used while the coordinator has no data yet (``data is None``); a
        valid empty result (``[]``) still shows "No connections" rather than a
        stale connection.
        """
        await super().async_added_to_hass()
        self._track_dynamic_entities()
        if self.coordinator.data is not None:
            return
        last_state = await self.async_get_last_state()
        if last_state and last_state.state not in (None, STATE_UNKNOWN, STATE_UNAVAILABLE):
            self._restored_state = last_state.state
            self._restored_attributes = {
                key: value for key, value in last_state.attributes.items() if key not in _RESTORE_SKIP_ATTRS
            }
            self.async_write_ha_state()

    @property
    def native_value(self) -> str | None:
        """Return the next trip as state."""
        journeys = self.coordinator.data
        if journeys is None and self._restored_state is not None:
            return self._restored_state
        if not journeys:
            return "No connections"

        j = journeys[0]
        dep = j.get("departure", "")
        arr = j.get("arrival", "")
        dur = j.get("duration_minutes", 0)
        transfers = j.get("transfers", 0)

        if dep and arr:
            return f"{dep} → {arr} ({dur} min, {transfers} transfers)"
        return "No connections"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return trip details as attributes."""
        journeys = self.coordinator.data
        if journeys is None and self._restored_attributes:
            return {**self._restored_attributes, **self._dynamic_attrs()}
        if not journeys:
            return self._dynamic_attrs()

        best = journeys[0]
        attrs = {
            # The same name the alternatives carry, so a caller can refer to
            # the connection the sensor is showing as well (see `_journey_id`).
            "id": best.get("id"),
            "departure": best.get("departure"),
            "arrival": best.get("arrival"),
            "departure_timestamp": best.get("departure_timestamp"),
            "arrival_timestamp": best.get("arrival_timestamp"),
            "in_minutes": _minutes_until(best),
            "duration_minutes": best.get("duration_minutes"),
            "transfers": best.get("transfers"),
            "connection_feasible": best.get("connection_feasible"),
            "transfer_risk": best.get("transfer_risk"),
            "min_transfer_time": best.get("min_transfer_time"),
            "legs": best.get("legs", []),
            "alternative_journeys": len(journeys) - 1,
            "origin": _place(self.coordinator.origin, self.coordinator.origin_city),
            "destination": _place(*self.coordinator.active_destination[:2]),
        }
        attrs.update(self._dynamic_attrs())
        # The time of the last real answer from the provider (card#18).
        if self.coordinator.last_update_success_time is not None:
            attrs["last_fetched"] = self.coordinator.last_update_success_time.isoformat()
        if self.coordinator.via:
            attrs["via"] = f"{self.coordinator.via}, {self.coordinator.via_city}".rstrip(", ")
            attrs["via_dwell_minutes"] = self.coordinator.via_dwell_minutes
        if self.coordinator.last_target_arrival is not None:
            attrs["target_arrival_time"] = self.coordinator.last_target_arrival.isoformat()
        if self.coordinator.arrival_time_entity:
            attrs["arrival_time_entity"] = self.coordinator.arrival_time_entity

        # All journey options
        if len(journeys) > 1:
            attrs["next_journeys"] = [
                {
                    # What the card sends back to `get_journeys` to say which
                    # connection it means — see `_journey_id`.
                    "id": j.get("id"),
                    "departure": j.get("departure"),
                    "arrival": j.get("arrival"),
                    "departure_timestamp": j.get("departure_timestamp"),
                    "arrival_timestamp": j.get("arrival_timestamp"),
                    "in_minutes": _minutes_until(j),
                    "duration_minutes": j.get("duration_minutes"),
                    "transfers": j.get("transfers"),
                    "transfer_risk": j.get("transfer_risk"),
                }
                for j in journeys[1:4]  # Next 3 alternatives
            ]

        return attrs


def _dynamic_trip_attrs(coordinator: "TripDataUpdateCoordinator") -> dict[str, Any]:
    """Attributes of a dynamic trip (issue #119); empty for a plain one."""
    attrs: dict[str, Any] = {}
    if coordinator.destination_entity:
        attrs["destination_entity"] = coordinator.destination_entity
    if coordinator.active_entity:
        attrs["active_entity"] = coordinator.active_entity
        attrs["paused"] = coordinator.paused
    return attrs


def _minutes_until(journey: Dict[str, Any]) -> Optional[int]:
    """Minutes from now until a journey departs (None when it has no timestamp).

    Counts down to the start of the journey — including an initial walk to the
    platform, because that is when the traveller has to set off. Rounds down, so
    a departure that has just passed reads as ``-1`` rather than a hopeful ``0``.
    """
    departure = dt_util.parse_datetime(journey.get("departure_timestamp") or "")
    if departure is None:
        return None
    return int((departure - dt_util.now()).total_seconds() // 60)
