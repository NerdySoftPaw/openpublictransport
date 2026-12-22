"""Camera platform for Open Public Transport integration.

Renders a departure board image (like a real station display) that
updates with each coordinator refresh. Yellow on black, classic look.

Multi-stop entries get the same board, fed with the merged departures of
their source sensors (see multi_stop.py).
"""

import io
import logging
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util
from PIL import Image, ImageDraw, ImageFont

from .const import CONF_TRANSPORTATION_TYPES, DOMAIN, TRANSPORTATION_TYPES
from .multi_stop import (
    CONF_IS_MULTI_STOP,
    CONF_SOURCE_ENTITIES,
    merge_source_departures,
    multi_stop_device_info,
    multi_stop_name,
)
from .sensor import PublicTransportDataUpdateCoordinator, station_device_name, station_entity_key

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)

# Board styling
BG_COLOR = (0, 0, 0)
HEADER_COLOR = (255, 200, 0)
TEXT_COLOR = (255, 200, 0)
DELAY_COLOR = (255, 80, 80)
ON_TIME_COLOR = (80, 255, 80)
LINE_COLOR = (60, 60, 60)
HEADER_TEXT_COLOR = (160, 160, 140)
BOARD_WIDTH = 800
ROW_HEIGHT = 36
HEADER_HEIGHT = 50
PADDING = 16
MAX_ROWS = 10
FONT_SIZES = (22, 18, 14)


@lru_cache(maxsize=None)
def _get_font(size: int) -> ImageFont.FreeTypeFont:
    """Get a font with Unicode support (for umlauts etc.), falling back gracefully."""
    bundled_font = Path(__file__).parent / "fonts" / "DejaVuSansMono.ttf"
    font_paths = [
        # Bundled font (always works)
        str(bundled_font),
        # Linux (HAOS, Docker)
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
        "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
        # macOS
        "/System/Library/Fonts/SFNSMono.ttf",
        "/System/Library/Fonts/Supplemental/Courier New.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for font_path in font_paths:
        try:
            return ImageFont.truetype(font_path, size)
        except (OSError, IOError):
            continue
    return ImageFont.load_default(size=size)


def _preload_fonts() -> None:
    """Load (and cache) all board fonts; run in the executor to keep file I/O off the event loop."""
    for size in FONT_SIZES:
        _get_font(size)


def render_departure_board(
    station_name: str,
    departures: list[dict],
    now: datetime,
) -> bytes:
    """Render a departure board image as PNG bytes."""
    num_rows = min(len(departures), MAX_ROWS)
    board_height = HEADER_HEIGHT + (num_rows * ROW_HEIGHT) + PADDING * 2

    if num_rows == 0:
        board_height = HEADER_HEIGHT + ROW_HEIGHT + PADDING * 2

    img = Image.new("RGB", (BOARD_WIDTH, board_height), BG_COLOR)
    draw = ImageDraw.Draw(img)

    font_header = _get_font(22)
    font_row = _get_font(18)
    font_small = _get_font(14)

    # Header bar
    draw.rectangle([(0, 0), (BOARD_WIDTH, HEADER_HEIGHT)], fill=(20, 20, 20))
    draw.text((PADDING, 12), station_name, fill=HEADER_COLOR, font=font_header)
    time_str = now.strftime("%H:%M")
    time_bbox = draw.textbbox((0, 0), time_str, font=font_header)
    time_width = time_bbox[2] - time_bbox[0]
    draw.text((BOARD_WIDTH - PADDING - time_width, 12), time_str, fill=HEADER_COLOR, font=font_header)

    if num_rows == 0:
        y = HEADER_HEIGHT + PADDING
        draw.text((PADDING, y + 8), "Keine Abfahrten / No departures", fill=LINE_COLOR, font=font_row)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    # Column positions
    col_time = PADDING
    col_line = 130
    col_dest = 240
    col_platform = 680

    # Column headers
    y = HEADER_HEIGHT + 4
    draw.text((col_time, y), "Zeit", fill=HEADER_TEXT_COLOR, font=font_small)
    draw.text((col_line, y), "Linie", fill=HEADER_TEXT_COLOR, font=font_small)
    draw.text((col_dest, y), "Ziel", fill=HEADER_TEXT_COLOR, font=font_small)
    draw.text((col_platform, y), "Gleis", fill=HEADER_TEXT_COLOR, font=font_small)

    # Departure rows
    for i, dep in enumerate(departures[:MAX_ROWS]):
        y = HEADER_HEIGHT + 20 + (i * ROW_HEIGHT)

        # Separator line
        draw.line([(PADDING, y), (BOARD_WIDTH - PADDING, y)], fill=LINE_COLOR, width=1)

        row_y = y + 8

        # Time (planned) + delay in brackets
        dep_time = dep.get("planned_time", dep.get("departure_time", ""))
        delay = dep.get("delay", 0)
        draw.text((col_time, row_y), dep_time, fill=TEXT_COLOR, font=font_row)
        if delay > 0:
            delay_text = f"(+{delay})"
            time_bbox = draw.textbbox((0, 0), dep_time, font=font_row)
            time_w = time_bbox[2] - time_bbox[0]
            draw.text((col_time + time_w + 4, row_y), delay_text, fill=DELAY_COLOR, font=font_row)

        # Line number
        line = dep.get("line", "")
        draw.text((col_line + 20, row_y), line[:12], fill=TEXT_COLOR, font=font_row)

        # Destination (truncate)
        dest = dep.get("destination", "")
        if len(dest) > 35:
            dest = dest[:33] + "…"
        draw.text((col_dest, row_y), dest, fill=TEXT_COLOR, font=font_row)

        # Platform
        platform = dep.get("platform", "")
        if platform:
            draw.text((col_platform, row_y), str(platform)[:6], fill=TEXT_COLOR, font=font_row)

        # Realtime indicator after platform
        if dep.get("is_realtime") and delay == 0 and not dep.get("cancelled"):
            platform_text = str(platform)[:6] if platform else ""
            if platform_text:
                plat_bbox = draw.textbbox((0, 0), platform_text, font=font_row)
                plat_w = plat_bbox[2] - plat_bbox[0]
                draw.text((col_platform + plat_w + 6, row_y), "✓", fill=ON_TIME_COLOR, font=font_small)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up camera from a config entry."""
    if config_entry.data.get(CONF_IS_MULTI_STOP):
        source_entities = config_entry.data.get(CONF_SOURCE_ENTITIES, [])
        if not source_entities:
            return
        await hass.async_add_executor_job(_preload_fonts)
        async_add_entities([MultiStopBoardCamera(config_entry, source_entities)])
        return

    coordinator = config_entry.runtime_data

    if not coordinator:
        return

    await hass.async_add_executor_job(_preload_fonts)
    async_add_entities([DepartureBoardCamera(coordinator, config_entry)])


class DepartureBoardCamera(CoordinatorEntity, Camera):
    """Camera entity rendering a departure board image."""

    _attr_entity_registry_enabled_default = False
    _attr_has_entity_name = True
    _attr_is_streaming = False
    _attr_translation_key = "board"

    def __init__(
        self,
        coordinator: PublicTransportDataUpdateCoordinator,
        config_entry: ConfigEntry,
    ):
        """Initialize the camera."""
        CoordinatorEntity.__init__(self, coordinator)
        Camera.__init__(self)
        self._config_entry = config_entry
        self._image: bytes | None = None

        place_dm = coordinator.place_dm
        name_dm = coordinator.name_dm
        entity_key = station_entity_key(coordinator, config_entry)

        self._station_name = f"{place_dm} - {name_dm}" if place_dm else name_dm
        self._attr_unique_id = f"{entity_key}_board"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entity_key)},
            name=station_device_name(coordinator, config_entry),
            suggested_area=place_dm,
        )

        self._transportation_types = set(
            config_entry.options.get(
                CONF_TRANSPORTATION_TYPES,
                config_entry.data.get(CONF_TRANSPORTATION_TYPES, list(TRANSPORTATION_TYPES.keys())),
            )
        )

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        """Return the departure board image."""
        return self._image

    async def async_added_to_hass(self) -> None:
        """Render the board on add so it isn't blank after a restart."""
        await super().async_added_to_hass()
        if self.coordinator.data:
            self._handle_coordinator_update()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Re-render the board when data updates."""
        if not self.coordinator.data or not self.coordinator.provider_instance:
            self._image = render_departure_board(self._station_name, [], dt_util.now())
            self.async_write_ha_state()
            return

        provider_instance = self.coordinator.provider_instance
        stop_events = self.coordinator.data.get("stopEvents", [])
        tz = dt_util.get_time_zone(provider_instance.get_timezone())
        now = dt_util.now()

        departures = []
        for stop in stop_events:
            dep = provider_instance.parse_departure(stop, tz, now)
            if dep and dep.transportation_type in self._transportation_types:
                departures.append(dep.to_dict())

        departures.sort(key=lambda d: d.get("departure_time", ""))
        self._image = render_departure_board(self._station_name, departures, now)
        self.async_write_ha_state()


class MultiStopBoardCamera(Camera):
    """Camera entity rendering the merged departures of a multi-stop entry."""

    _attr_entity_registry_enabled_default = False
    _attr_has_entity_name = True
    _attr_is_streaming = False
    _attr_should_poll = False
    _attr_translation_key = "board"

    def __init__(self, config_entry: ConfigEntry, source_entities: list[str]):
        """Initialize the camera."""
        super().__init__()
        self._config_entry = config_entry
        self._source_entities = source_entities
        self._image: bytes | None = None
        self._title = multi_stop_name(config_entry)
        self._attr_unique_id = f"multi_stop_{config_entry.entry_id}_board"
        self._attr_device_info = multi_stop_device_info(config_entry)

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        """Return the departure board image."""
        return self._image

    async def async_added_to_hass(self) -> None:
        """Listen to the source sensors and render the initial board."""
        await super().async_added_to_hass()

        @callback
        def _state_changed(event: Event[EventStateChangedData]) -> None:
            self._update_from_sources()
            self.async_write_ha_state()

        self.async_on_remove(async_track_state_change_event(self.hass, self._source_entities, _state_changed))
        self._update_from_sources()

    @callback
    def _update_from_sources(self) -> None:
        """Re-render the board from the merged source departures."""
        departures = merge_source_departures(self.hass, self._source_entities)
        self._image = render_departure_board(self._title, departures, dt_util.now())
