import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from openpublictransport import (
    ApiConnectionError,
    ApiError,
    ApiTimeoutError,
    AuthenticationError,
    get_provider,
)
from openpublictransport.parsers import normalize_platform

from .const import (
    API_RATE_LIMIT_PER_DAY,
    CONF_API_KEY_SECONDARY,
    CONF_DEPARTURES,
    CONF_DESTINATION_FILTER,
    CONF_ENTRY_LABEL,
    CONF_ENTRY_SUFFIX,
    CONF_FAVORITE_LINES,
    CONF_HVV_GTI_PASSWORD,
    CONF_LINE_FILTER,
    CONF_NTA_API_KEY_SECONDARY,
    CONF_PLATFORM_FILTER,
    CONF_SCAN_INTERVAL,
    CONF_TRANSPORTATION_TYPES,
    CONF_USE_PROVIDER_LOGO,
    CONF_WALKING_TIME,
    DEFAULT_DEPARTURES,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_WALKING_TIME,
    DOMAIN,
    FILTERED_FETCH_LIMIT,
    PROVIDER_ENTITY_PICTURES,
    PROVIDER_HVV_GTI,
    PROVIDER_NTA_IE,
    SECONDARY_API_KEY_PROVIDERS,
    TRANSPORTATION_TYPES,
)
from .filters import current_filters, filter_label, matches_filter, split_filter
from .polling import backoff_interval, effective_scan_interval, peak_factor

_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0

# HA-managed attribute keys to drop when restoring our own extra_state_attributes
# from a persisted state (they are re-derived by HA / our properties).
_RESTORE_SKIP_ATTRS = frozenset(
    {
        "friendly_name",
        "icon",
        "entity_picture",
        "attribution",
        "device_class",
        "unit_of_measurement",
        "state_class",
        "supported_features",
    }
)
INTEGRATION_VERSION = json.loads((Path(__file__).parent / "manifest.json").read_text()).get("version", "unknown")


def station_entity_key(coordinator: Any, config_entry: Optional[ConfigEntry] = None) -> str:
    """Return the key every entity unique_id and the device identifier build on.

    Historically ``f"{provider}_{station_id}"``. That collides when the same
    station is configured twice with different filters, so entries created
    since issue #55 carry a stable discriminator in
    ``entry.data[CONF_ENTRY_SUFFIX]`` and append it here.

    Entries without that key — every entry that existed before — get the exact
    legacy string back, so no existing entity or device is renamed.
    """
    station_id = coordinator.station_id
    station_key = station_id or f"{coordinator.place_dm}_{coordinator.name_dm}".lower().replace(" ", "_")
    base = f"{coordinator.provider}_{station_key}"

    suffix = ""
    if config_entry is not None:
        suffix = str(config_entry.data.get(CONF_ENTRY_SUFFIX) or "").strip()

    return f"{base}_{suffix}" if suffix else base


def station_device_name(coordinator: Any, config_entry: Optional[ConfigEntry] = None) -> str:
    """Return the device name, disambiguated when a station is configured twice.

    Without a discriminator this is the historical ``"Agency - Stop"``, so no
    pre-existing device is renamed. Entries created as a deliberate duplicate
    (issue #55) get their filter appended so the two are told apart in the UI.

    That label follows the *current* filters, unlike the unique-ID suffix,
    which is frozen at creation. The two deliberately diverge once the filters
    are edited under Options: renaming a device is harmless — entity IDs were
    assigned once, at creation — whereas moving the suffix would rename every
    entity of the entry.
    """
    name_dm = coordinator.name_dm
    agency_name = coordinator.agency_name
    base = f"{agency_name} - {name_dm}" if agency_name else name_dm

    if config_entry is None or not str(config_entry.data.get(CONF_ENTRY_SUFFIX) or "").strip():
        return base

    label = filter_label(current_filters(config_entry)) or str(config_entry.data.get(CONF_ENTRY_LABEL) or "").strip()

    return f"{base} ({label})" if label else base


class PublicTransportDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching public transport data from API."""

    def __init__(
        self,
        hass: HomeAssistant,
        provider: str,
        place_dm: str,
        name_dm: str,
        station_id: Optional[str],
        departures_limit: int,
        scan_interval: int,
        config_entry: Optional[ConfigEntry] = None,
        api_key: Optional[str] = None,
        custom_url: Optional[str] = None,
    ):
        """Initialize."""
        self.provider = provider
        self.place_dm = place_dm
        self.name_dm = name_dm
        self.station_id = station_id
        self.departures_limit = departures_limit
        self._api_calls_today = 0
        self._last_api_reset = datetime.now().date()
        self.api_key = api_key  # For Trafiklab API or NTA API (Primary)
        # NTA's optional fallback key, and HVV GTI's password (its HMAC key)
        self.api_key_secondary: Optional[str] = None
        self.custom_url = custom_url  # For otp_custom provider

        # Note: config_entry parameter was added in HA 2024.11+
        # We store it ourselves for compatibility with older versions
        self._config_entry = config_entry
        self._base_scan_interval = effective_scan_interval(provider, scan_interval)
        self._empty_result_count = 0
        # Failed requests in a row; drives the backoff (issue #123).
        self._failure_count = 0
        self.agency_name = config_entry.data.get("agency_name", "") if config_entry else ""

        # Providers whose second credential lives in entry.data rather than
        # being threaded through the constructor.
        secondary_key_conf = {
            PROVIDER_NTA_IE: CONF_NTA_API_KEY_SECONDARY,
            PROVIDER_HVV_GTI: CONF_HVV_GTI_PASSWORD,
            **{p: CONF_API_KEY_SECONDARY for p in SECONDARY_API_KEY_PROVIDERS},
        }.get(provider)
        if secondary_key_conf and config_entry:
            self.api_key_secondary = config_entry.data.get(secondary_key_conf)

        self.last_update_success_time: Optional[datetime] = None

        # Provider is initialized lazily on first update to avoid creating
        # an aiohttp session (and its thread pool) before any data is fetched.
        self.provider_instance = None

        super().__init__(
            hass,
            _LOGGER,
            name=f"{provider.upper()} {place_dm} - {name_dm}",
            update_interval=timedelta(seconds=self._base_scan_interval),
        )
        # Set config_entry so async_config_entry_first_refresh works (HA 2024.8+)
        self.config_entry = config_entry

    async def async_shutdown(self) -> None:
        """Shutdown the coordinator and cleanup resources.

        This method should be called when the config entry is being unloaded
        to ensure proper cleanup of provider resources (e.g., GTFS data).
        """
        _LOGGER.debug("Shutting down coordinator for %s", self.provider)

        # Cleanup provider resources (including GTFS data reference)
        if self.provider_instance and hasattr(self.provider_instance, "cleanup"):
            try:
                await self.provider_instance.cleanup()
                _LOGGER.debug("Provider cleanup completed for %s", self.provider)
            except Exception as e:
                _LOGGER.warning("Error during provider cleanup for %s: %s", self.provider, e)

    def _check_rate_limit(self) -> bool:
        """Check if we're within API rate limits."""
        today = datetime.now().date()
        if today > self._last_api_reset:
            self._api_calls_today = 0
            self._last_api_reset = today
            # Clear rate limit repair issue when new day starts
            ir.async_delete_issue(self.hass, DOMAIN, f"rate_limit_{self.provider}")

        if self._api_calls_today >= API_RATE_LIMIT_PER_DAY:
            _LOGGER.warning("API rate limit approached, skipping update")
            # Create repair issue
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"rate_limit_{self.provider}",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="rate_limit_reached",
                translation_placeholders={
                    "provider": self.provider.upper(),
                    "limit": str(API_RATE_LIMIT_PER_DAY),
                },
            )
            return False
        return True

    def _adjust_polling_interval(self, has_departures: bool) -> None:
        """Adjust polling interval based on time of day and results.

        - Night (1:00-4:30): poll every 10 minutes
        - Empty results: gradually increase interval (up to 5x base)
        - Normal: use configured base interval
        Outside the night, providers with peak hours (VRR) are polled half as
        often during them (issue #123).
        """
        now = dt_util.now()
        hour = now.hour

        # Night mode: 1:00 - 4:30 → very slow polling
        if 1 <= hour < 5 or (hour == 0 and now.minute >= 30):
            new_interval = max(self._base_scan_interval * 10, 600)
            self._empty_result_count = 0
        elif not has_departures:
            # No departures: gradually increase interval
            self._empty_result_count += 1
            multiplier = min(self._empty_result_count, 5)
            new_interval = self._base_scan_interval * multiplier
        else:
            # Normal: back to base interval
            self._empty_result_count = 0
            new_interval = self._base_scan_interval
        if not (1 <= hour < 5 or (hour == 0 and now.minute >= 30)):
            new_interval *= peak_factor(self.provider, now)

        new_td = timedelta(seconds=new_interval)
        if self.update_interval != new_td:
            self.update_interval: timedelta = new_td
            _LOGGER.debug("Adjusted polling interval to %ss for %s", new_interval, self.provider)

    def _ensure_provider(self) -> None:
        """Initialize provider instance on first use."""
        if self.provider_instance is None:
            session = async_get_clientsession(self.hass)
            self.provider_instance = get_provider(
                self.provider,
                session,
                api_key=self.api_key,
                api_key_secondary=self.api_key_secondary,
                custom_url=self.custom_url,
                # Providers that can localize notices (HVV GTI, card#29)
                # follow Home Assistant's language.
                language=self.hass.config.language,
            )
            if not self.provider_instance:
                _LOGGER.error("Failed to initialize provider: %s", self.provider)

    async def _async_update_data(self) -> Dict[str, Any]:
        """Fetch data from API."""
        if not self._check_rate_limit():
            # Return last known data instead of failing
            if self.data:
                return self.data
            raise UpdateFailed("API rate limit reached")

        try:
            data = await self._fetch_departures()
            if data is None or not isinstance(data, dict):
                # The library raises on failure, so a missing payload here means
                # the provider had nothing to say — not that it is unreachable.
                raise UpdateFailed(f"{self.provider}: no departure data returned")

            self._api_calls_today += 1
            self._failure_count = 0
            self.last_update_success_time = dt_util.now()
            if not self.last_update_success:
                _LOGGER.info("%s: connection re-established", self.provider)
            ir.async_delete_issue(self.hass, DOMAIN, f"api_error_{self.provider}")
            has_departures = bool(data.get("stopEvents"))
            self._adjust_polling_interval(has_departures)
            return data
        except ConfigEntryAuthFailed:
            raise
        except AuthenticationError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ApiError as err:
            # Carry the HTTP status into the log and the repair issue (#88).
            self._report_unavailable(f"HTTP {err.status}")
            self._back_off()
            raise UpdateFailed(f"{self.provider}: HTTP {err.status}") from err
        except (ApiTimeoutError, ApiConnectionError) as err:
            self._report_unavailable(str(err))
            self._back_off()
            raise UpdateFailed(f"{self.provider}: unreachable ({err})") from err
        except UpdateFailed:
            self._back_off()
            raise
        except Exception as err:
            self._report_unavailable(str(err))
            self._back_off()
            raise UpdateFailed(f"Error fetching data: {err}")

    def _back_off(self) -> None:
        """Wait longer after each failed request in a row (issue #123)."""
        self._failure_count += 1
        seconds = backoff_interval(self._base_scan_interval, self._failure_count)
        self.update_interval = timedelta(seconds=seconds)
        _LOGGER.debug("%s: %s failed request(s) in a row, next try in %ss", self.provider, self._failure_count, seconds)

    def _report_unavailable(self, reason: str) -> None:
        """Log the outage once and raise a repair issue for the user."""
        if self.last_update_success:
            _LOGGER.warning("%s: unavailable (%s) — will retry", self.provider, reason)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"api_error_{self.provider}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="api_error",
            translation_placeholders={"provider": self.provider.upper()},
        )

    def _compute_fetch_limit(self) -> int:
        """Over-fetch a larger board when any client-side filter is active.

        Filters are applied client-side after the fetch, so requesting only
        ``departures_limit`` starves filtered results at busy stops (issue #43).
        The transportation type filter is the outermost gate of all — a mixed
        stop can spend the whole board on buses before a "trains only" filter
        ever runs (issue #81). The display count is unchanged — the sensor
        still truncates to ``departures_limit`` after filtering.
        """
        entry = self._config_entry
        if entry is not None:
            active = (
                entry.options.get(key, entry.data.get(key, "")) or ""
                for key in (CONF_LINE_FILTER, CONF_DESTINATION_FILTER, CONF_PLATFORM_FILTER)
            )
            if any(value.strip() for value in active):
                return max(self.departures_limit, FILTERED_FETCH_LIMIT)
            if self._transportation_types_restrict():
                return max(self.departures_limit, FILTERED_FETCH_LIMIT)
        return self.departures_limit

    def _transportation_types_restrict(self) -> bool:
        """Return True when the configured types are a proper subset of all types.

        Selecting every type (the default) filters nothing, so it must not
        trigger the larger fetch.
        """
        entry = self._config_entry
        if entry is None:
            return False
        configured = entry.options.get(CONF_TRANSPORTATION_TYPES, entry.data.get(CONF_TRANSPORTATION_TYPES))
        if not isinstance(configured, (list, tuple, set)):
            return False
        selected = {str(value) for value in configured} & set(TRANSPORTATION_TYPES)
        return bool(selected) and selected != set(TRANSPORTATION_TYPES)

    async def _fetch_departures(self) -> Optional[Dict[str, Any]]:
        """Fetch departure data from the API."""
        self._ensure_provider()
        if not self.provider_instance:
            raise UpdateFailed(f"No provider instance for {self.provider}")

        return await self.provider_instance.fetch_departures(
            self.station_id, self.place_dm, self.name_dm, self._compute_fetch_limit()
        )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensor from a config entry."""
    # Multi-stop entries are handled by multi_stop.py
    if config_entry.data.get("is_multi_stop"):
        from .multi_stop import async_setup_entry as multi_setup

        return await multi_setup(hass, config_entry, async_add_entities)
    # Trip entries are handled by trip_sensor.py
    if config_entry.data.get("is_trip"):
        from .trip_sensor import async_setup_entry as trip_setup

        return await trip_setup(hass, config_entry, async_add_entities)
    coordinator = config_entry.runtime_data

    # Use options if available, otherwise fall back to data
    transportation_types = config_entry.options.get(
        CONF_TRANSPORTATION_TYPES,
        config_entry.data.get(CONF_TRANSPORTATION_TYPES, list(TRANSPORTATION_TYPES.keys())),
    )

    # Create sensor
    from .statistics import PunctualitySensor

    async_add_entities(
        [
            MultiProviderSensor(
                coordinator,
                config_entry,
                transportation_types,
            ),
            PunctualitySensor(
                coordinator,
                config_entry,
            ),
        ]
    )


class MultiProviderSensor(CoordinatorEntity, RestoreEntity, SensorEntity):
    _attr_has_entity_name = True
    """Sensor für VRR/KVV/HVV using DataUpdateCoordinator."""

    def __init__(
        self,
        coordinator: PublicTransportDataUpdateCoordinator,
        config_entry: ConfigEntry,
        transportation_types: List[str],
    ):
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._config_entry = config_entry
        self.transportation_types = transportation_types or list(TRANSPORTATION_TYPES.keys())
        self._state: str | None = None
        self._attributes: dict[str, Any] = {}

        self._load_filters(config_entry)

        # Get favorite lines from options/data
        fav_str = config_entry.options.get(CONF_FAVORITE_LINES, config_entry.data.get(CONF_FAVORITE_LINES, ""))
        self._favorite_lines: set[str] = (
            {line.strip().lower() for line in fav_str.split(",") if line.strip()} if fav_str else set()
        )

        # Get walking time from options/data
        self._walking_time = config_entry.options.get(
            CONF_WALKING_TIME, config_entry.data.get(CONF_WALKING_TIME, DEFAULT_WALKING_TIME)
        )

        # Get option for provider logo display
        self._use_provider_logo = config_entry.options.get(
            CONF_USE_PROVIDER_LOGO, config_entry.data.get(CONF_USE_PROVIDER_LOGO, False)
        )

        # Setup entity
        self._provider = coordinator.provider
        provider = self._provider
        place_dm = coordinator.place_dm

        entity_key = station_entity_key(coordinator, config_entry)
        self._attr_unique_id = entity_key
        display_name = station_device_name(coordinator, config_entry)
        self._attr_name = None  # device name IS the entity name

        # Device info
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entity_key)},
            name=display_name,
            manufacturer=f"{provider.upper()} Public Transport",
            model="Departure Monitor",
            sw_version=INTEGRATION_VERSION,
            configuration_url="https://github.com/NerdySoftPaw/openpublictransport",
            suggested_area=place_dm,
        )

        # Listen to options updates
        self._config_entry.async_on_unload(self._config_entry.add_update_listener(self._async_update_listener))

    @property
    def state(self):
        """Return the state, which is the departure time of the next departure."""
        return self._state

    @property
    def extra_state_attributes(self):
        """Return additional attributes, including all departures."""
        return self._attributes

    def _last_fetched(self) -> Optional[str]:
        """When the coordinator last got an answer from the provider.

        Unlike ``last_updated``, which is stamped whenever the attributes are
        rebuilt, this only moves on a real request, not when a rate-limited
        poll hands back cached data (card#18).
        """
        fetched = self.coordinator.last_update_success_time
        return fetched.isoformat() if fetched else None

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return self.coordinator.last_update_success

    @property
    def icon(self):
        """Return the icon to use in the frontend based on next departure."""
        # Icon mapping for different transportation types
        icon_mapping = {
            "bus": "mdi:bus-clock",
            "tram": "mdi:tram",
            "subway": "mdi:subway-variant",
            "train": "mdi:train",
            "ferry": "mdi:ferry",
            "taxi": "mdi:taxi",
            "on_demand": "mdi:bus-alert",
        }

        # Try to get the transportation type of the next departure
        departures = self._attributes.get("departures", [])
        if departures and len(departures) > 0:
            first_dep = departures[0]
            next_transport_type = first_dep.get("transportation_type", "bus") if isinstance(first_dep, dict) else "bus"
            return icon_mapping.get(next_transport_type, "mdi:bus-clock")

        return "mdi:bus-clock"  # Default icon

    @property
    def entity_picture(self) -> str | None:
        """Return the entity picture (provider logo) to use in the frontend.

        Note: When entity_picture is set, it takes precedence over the icon.
        To use icons instead, this returns None when use_provider_logo is False.
        """
        # Only return provider logo if the option is enabled
        if self._use_provider_logo:
            return PROVIDER_ENTITY_PICTURES.get(self._provider)
        return None

    async def async_added_to_hass(self) -> None:
        """Populate state immediately on add, restoring from disk if needed.

        Chains CoordinatorEntity (registers the coordinator listener) and
        RestoreEntity (state persistence). Without this, the push-style entity
        would show ``unknown`` after a restart until the next poll (up to
        ``scan_interval``), even though ``coordinator.data`` is already populated
        by the blocking first refresh.
        """
        await super().async_added_to_hass()
        if self.coordinator.data:
            # Fresh data was already fetched during setup — show it now.
            self._handle_coordinator_update()
            return
        # No data yet (e.g. degraded startup): fall back to the last known state
        # so the sensor isn't empty until the first successful fetch.
        last_state = await self.async_get_last_state()
        if last_state and last_state.state not in (None, STATE_UNKNOWN, STATE_UNAVAILABLE):
            self._state = last_state.state
            self._attributes = {
                key: value for key, value in last_state.attributes.items() if key not in _RESTORE_SKIP_ATTRS
            }
            self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if self.coordinator.data:
            self._process_departure_data(self.coordinator.data)
        self.async_write_ha_state()

    def _load_filters(self, config_entry: ConfigEntry) -> None:
        """(Re)read line, destination and platform filters; options win over data.

        Called at setup and on every options update, so a filter changed under
        Configure applies without a restart (issue #121).
        """
        # Line filter: exact match, case-insensitive
        line_filter_str = config_entry.options.get(CONF_LINE_FILTER, config_entry.data.get(CONF_LINE_FILTER, ""))
        line_include, line_exclude = split_filter(line_filter_str, str.lower)
        self._line_filter: set[str] = set(line_include)
        self._line_exclude: set[str] = set(line_exclude)

        # Destination filter: substring match, case-insensitive. A leading "!"
        # excludes a destination instead (issue #93)
        dest_filter_str = config_entry.options.get(
            CONF_DESTINATION_FILTER, config_entry.data.get(CONF_DESTINATION_FILTER, "")
        )
        self._destination_filter, self._destination_exclude = split_filter(dest_filter_str, str.lower)

        # Platform filter: exact match on the normalized track, so "3" and
        # "Gleis 3" are interchangeable (issue #57)
        platform_filter_str = config_entry.options.get(
            CONF_PLATFORM_FILTER, config_entry.data.get(CONF_PLATFORM_FILTER, "")
        )
        platform_include, platform_exclude = split_filter(platform_filter_str, normalize_platform)
        self._platform_filter: set[str] = set(platform_include)
        self._platform_exclude: set[str] = set(platform_exclude)

    async def _async_update_listener(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Handle options update."""
        self._load_filters(config_entry)

        # Update transportation types
        self.transportation_types = config_entry.options.get(
            CONF_TRANSPORTATION_TYPES,
            config_entry.data.get(CONF_TRANSPORTATION_TYPES, list(TRANSPORTATION_TYPES.keys())),
        )

        # Update provider logo setting
        self._use_provider_logo = config_entry.options.get(
            CONF_USE_PROVIDER_LOGO,
            config_entry.data.get(CONF_USE_PROVIDER_LOGO, False),
        )

        # Update walking time
        self._walking_time = config_entry.options.get(
            CONF_WALKING_TIME,
            config_entry.data.get(CONF_WALKING_TIME, DEFAULT_WALKING_TIME),
        )

        # Update favorite lines
        fav_str = config_entry.options.get(CONF_FAVORITE_LINES, config_entry.data.get(CONF_FAVORITE_LINES, ""))
        self._favorite_lines = (
            {line.strip().lower() for line in fav_str.split(",") if line.strip()} if fav_str else set()
        )

        # Update coordinator settings
        departures = config_entry.options.get(
            CONF_DEPARTURES, config_entry.data.get(CONF_DEPARTURES, DEFAULT_DEPARTURES)
        )
        scan_interval = config_entry.options.get(
            CONF_SCAN_INTERVAL, config_entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )

        # Update coordinator
        self.coordinator.departures_limit = departures
        self.coordinator.update_interval = timedelta(seconds=scan_interval)

        # Force refresh
        await self.coordinator.async_request_refresh()

    def _process_departure_data(self, data: Dict[str, Any]) -> None:
        """Process the departure data from the provider API.

        Parses raw API response, filters departures by configured transportation types,
        calculates statistics, and updates sensor state and attributes.

        Args:
            data: Raw API response containing stopEvents
        """
        # Validate response structure
        if not isinstance(data, dict):
            _LOGGER.error("Invalid API response: expected dict, got %s", type(data))
            return

        stop_events = data.get("stopEvents", [])

        # Validate stopEvents is a list
        if not isinstance(stop_events, list):
            _LOGGER.error("Invalid stopEvents in API response: expected list, got %s", type(stop_events))
            return

        # Cache frequently accessed values
        # " - Stop" when the provider gave no place (EFA names often carry it already)
        station_name = " - ".join(
            str(part).strip()
            for part in (self.coordinator.place_dm, self.coordinator.name_dm)
            if str(part or "").strip()
        )
        station_id = self.coordinator.station_id

        if not stop_events:
            self._state = "No departures"
            self._attributes = {
                "departures": [],
                "next_3_departures": [],
                "station_name": station_name,
                "last_updated": dt_util.utcnow().isoformat(),
                "last_fetched": self._last_fetched(),
                "next_departure_minutes": None,
                "station_id": station_id,
                "total_departures": 0,
                "delayed_count": 0,
                "on_time_count": 0,
                "average_delay": 0,
                "earliest_departure": None,
                "latest_departure": None,
            }
            return

        departures = []
        provider_instance = self.coordinator.provider_instance
        tz = dt_util.get_time_zone(provider_instance.get_timezone())
        now = dt_util.now()

        # Cache transportation_types to avoid repeated lookups
        transport_types_set = set(self.transportation_types)  # Set lookup is O(1) vs list O(n)

        for stop in stop_events:
            dep = provider_instance.parse_departure(stop, tz, now)
            # Filter by configured transportation types and line filter
            if dep and dep.transportation_type in transport_types_set:
                if not matches_filter(dep.line.lower(), self._line_filter, self._line_exclude, substring=False):
                    continue
                if not matches_filter(
                    (dep.destination or "").lower(),
                    self._destination_filter,
                    self._destination_exclude,
                    substring=True,
                ):
                    continue
                if not matches_filter(
                    normalize_platform(dep.platform), self._platform_filter, self._platform_exclude, substring=False
                ):
                    continue
                departures.append(dep)

        # Sort: favorites first (by time), then rest (by time)
        if self._favorite_lines:
            departures.sort(key=lambda x: (0 if x.line.lower() in self._favorite_lines else 1, x.departure_time_obj))
        else:
            departures.sort(key=lambda x: x.departure_time_obj)

        # Filter out departures that can't be reached (walking time)
        if self._walking_time > 0:
            departures = [d for d in departures if d.minutes_until_departure >= self._walking_time]

        # Limit to requested number
        departures_limit = self.coordinator.departures_limit
        departures = departures[:departures_limit]

        # Set state and attributes
        if departures:
            next_departure = departures[0]
            self._state = next_departure.departure_time
            next_minutes = next_departure.minutes_until_departure
        else:
            self._state = "No departures"
            next_minutes = None

        # Calculate statistics and convert to dicts in one pass
        clean_departures = []
        departure_times = []
        delayed_count = 0
        on_time_count = 0
        total_delay = 0

        for dep in departures:
            # Extract departure_time_obj for stats
            dep_time_obj = dep.departure_time_obj
            if dep_time_obj:
                departure_times.append(dep_time_obj)

            # Count delays
            # A cancelled trip is neither delayed nor on time.
            delay = dep.delay
            if getattr(dep, "cancelled", False):
                pass
            elif delay > 0:
                delayed_count += 1
                total_delay += delay
            else:
                on_time_count += 1

            # Convert UnifiedDeparture to dict for attributes
            dep_dict = dep.to_dict()
            # A full timestamp lets a dashboard count down between polls, which
            # the minute count above cannot (card#17). Only an aware time is
            # sent: a naive one would be read as UTC by a browser.
            if dep_time_obj and dep_time_obj.tzinfo is not None:
                dep_dict["departure_timestamp"] = dep_time_obj.isoformat()
            if self._favorite_lines and dep.line.lower() in self._favorite_lines:
                dep_dict["is_favorite"] = True
            clean_departures.append(dep_dict)

        # Next 3 departures (simplified)
        next_3_departures = clean_departures[:3]

        # Average delay
        average_delay = round(total_delay / delayed_count, 1) if delayed_count > 0 else 0

        # Earliest and latest departure times
        earliest_departure = None
        latest_departure = None
        if departure_times:
            earliest_departure = min(departure_times).strftime("%H:%M")
            latest_departure = max(departure_times).strftime("%H:%M")

        self._attributes = {
            "departures": clean_departures,
            "next_3_departures": next_3_departures,
            "station_name": station_name,
            "last_updated": dt_util.utcnow().isoformat(),
            "last_fetched": self._last_fetched(),
            "next_departure_minutes": next_minutes,
            "station_id": station_id,
            "total_departures": len(clean_departures),
            "delayed_count": delayed_count,
            "on_time_count": on_time_count,
            "average_delay": average_delay,
            "earliest_departure": earliest_departure,
            "latest_departure": latest_departure,
        }
