"""Config flow for Open Public Transport integration with autocomplete support."""

import asyncio
import logging
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

import aiohttp
import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from aiohttp import ClientConnectorError
from homeassistant import config_entries
from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from openpublictransport import (
    ApiConnectionError,
    ApiError,
    ApiResponseError,
    ApiTimeoutError,
    AuthenticationError,
    OpenPublicTransportError,
    get_provider,
    get_provider_class,
)

from .const import (
    CONF_API_KEY,
    CONF_API_KEY_SECONDARY,
    CONF_ARRIVAL_OFFSET,
    CONF_ARRIVAL_TIME,
    CONF_ARRIVAL_TIME_ENTITY,
    CONF_DELAY_THRESHOLD,
    CONF_DEPARTURES,
    CONF_DESTINATION_FILTER,
    CONF_ENTRY_LABEL,
    CONF_ENTRY_SUFFIX,
    CONF_FAVORITE_LINES,
    CONF_HVV_GTI_PASSWORD,
    CONF_HVV_GTI_USER,
    CONF_LINE_FILTER,
    CONF_NATIONAL_RAIL_API_KEY,
    CONF_NTA_API_KEY,
    CONF_NTA_API_KEY_SECONDARY,
    CONF_OTP_BASE_URL,
    CONF_OTP_CUSTOM_API_KEY,
    CONF_PLATFORM_FILTER,
    CONF_PROVIDER,
    CONF_REJSEPLANEN_API_KEY,
    CONF_RMV_API_KEY,
    CONF_SCAN_INTERVAL,
    CONF_STATION_ID,
    CONF_TRAFIKLAB_API_KEY,
    CONF_TRANSPORTATION_TYPES,
    CONF_TRIP_ACTIVE_ENTITY,
    CONF_TRIP_DESTINATION_ENTITY,
    CONF_USE_PROVIDER_LOGO,
    CONF_VBN_API_KEY,
    CONF_WALKING_TIME,
    DEFAULT_ARRIVAL_OFFSET,
    DEFAULT_DELAY_THRESHOLD,
    DEFAULT_DEPARTURES,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_WALKING_TIME,
    DOMAIN,
    GENERIC_API_KEY_PROVIDERS,
    PROVIDER_HVV,
    PROVIDER_HVV_GTI,
    PROVIDER_KVV,
    PROVIDER_NATIONAL_RAIL,
    PROVIDER_NTA_IE,
    PROVIDER_OTP_CUSTOM,
    PROVIDER_REJSEPLANEN,
    PROVIDER_RMV,
    PROVIDER_TRAFIKLAB_SE,
    PROVIDER_VBN_OTP,
    PROVIDER_VBN_TRIAS,
    PROVIDER_VRR,
    SECONDARY_API_KEY_PROVIDERS,
    TRANSPORTATION_TYPES,
    TRIP_ACTIVE_ENTITY_DOMAINS,
    TRIP_DESTINATION_ENTITY_DOMAINS,
)
from .filters import (
    filter_discriminator,
    filter_label,
    trip_arrival_discriminator,
    trip_arrival_label,
    trip_dynamic_discriminator,
    trip_dynamic_label,
    trip_via_discriminator,
)
from .trip import supports_trip_planning, via_support

_LOGGER = logging.getLogger(__name__)


def _is_http_url(url: str) -> bool:
    """Return True for a syntactically usable http(s) URL.

    The form used to lean on ``cv.url`` for this, but a bare validator function
    cannot be serialized into a form schema, so the step never rendered. The
    check lives here instead, where it can report a translated error.
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _is_valid_hhmm(value: str) -> bool:
    """Return True for a well-formed 24h "HH:MM" time string."""
    try:
        hour, minute = value.split(":", 1)
        return 0 <= int(hour) <= 23 and 0 <= int(minute) <= 59
    except (ValueError, AttributeError):
        return False


# Alphabetically sorted provider dropdown entries ("SHORT — Region").
_PROVIDER_OPTIONS = [
    {"value": "avv_augsburg", "label": "AVV — Augsburg"},
    {"value": "bart_us", "label": "BART — USA (San Francisco)"},
    {"value": "beg", "label": "BEG — Bayern"},
    {"value": "bsvg", "label": "BSVG — Braunschweig"},
    {"value": "bvg", "label": "BVG — Berlin / Brandenburg"},
    {"value": "cta_us", "label": "CTA — USA (Chicago, API Key)"},
    {"value": "dart_us", "label": "DART — USA (Des Moines)"},
    {"value": "db", "label": "DB — Deutsche Bahn (Community API)"},
    {"value": "digitransit_fi", "label": "Digitransit — Finnland (API Key)"},
    {"value": "ding", "label": "DING — Ulm / Donau-Iller"},
    {"value": "entur_no", "label": "Entur — Norwegen"},
    {"value": "gvh", "label": "GVH — Hannover"},
    {"value": "hongkong", "label": "Hong Kong — KMB / MTR"},
    {"value": "hvv", "label": "HVV — Hamburg"},
    {"value": "hvv_gti", "label": "HVV — Hamburg (Geofox GTI, Zugangsdaten)"},
    {"value": "insa", "label": "INSA — Sachsen-Anhalt"},
    {"value": "irail_be", "label": "iRail — Belgien (SNCB / NMBS)"},
    {"value": "irishrail_ie", "label": "Irish Rail — Irland"},
    {"value": "kvv", "label": "KVV — Karlsruhe"},
    {"value": "mobiliteit_lu", "label": "mobilitéit.lu — Luxemburg"},
    {"value": "mvv", "label": "MVV — München"},
    {"value": "nahsh", "label": "NAH.SH — Schleswig-Holstein"},
    {"value": "national_rail", "label": "National Rail — Großbritannien (API Key)"},
    {"value": "ns_nl", "label": "NS — Niederlande"},
    {"value": "nta_ie", "label": "NTA — Irland (API Key)"},
    {"value": "nvbw", "label": "NVBW — Baden-Württemberg"},
    {"value": "nvv", "label": "NVV — Nordhessen (Kassel)"},
    {"value": "nwl", "label": "NWL — Westfalen-Lippe"},
    {"value": "otp_custom", "label": "OTP2 — Eigene Instanz (URL + optionaler API Key)"},
    {"value": "golemio_cz", "label": "PID — Tschechien (Prag, API Key)"},
    {"value": "rejseplanen", "label": "Rejseplanen — Dänemark (API Key)"},
    {"value": "rmv", "label": "RMV — Frankfurt / Rhein-Main (API Key)"},
    {"value": "rvv", "label": "RVV — Regensburg"},
    {"value": "saarvv", "label": "saarVV — Saarland"},
    {"value": "sbb", "label": "SBB — Schweiz"},
    {"value": "sl_se", "label": "SL — Schweden (Stockholm, ohne API Key)"},
    {"value": "tfl_uk", "label": "TfL — Großbritannien (London)"},
    {"value": "tfnsw_au", "label": "TfNSW — Australien (Sydney / NSW, API Key)"},
    {"value": "tpg_ch", "label": "TPG — Schweiz (Genf)"},
    {"value": "trafiklab_se", "label": "Trafiklab — Schweden (API Key)"},
    {"value": "transitous", "label": "Transitous — Weltweit (Community, Beta)"},
    {"value": "trimet_us", "label": "TriMet — USA (Portland)"},
    {"value": "ttc_ca", "label": "TTC — Kanada (Toronto)"},
    {"value": "vagfr", "label": "VAG — Freiburg"},
    {"value": "vao_at", "label": "VAO — Österreich (alle Verkehrsverbünde)"},
    {"value": "vbn_hafas", "label": "VBN — Bremen / Niedersachsen (ohne API Key)"},
    {"value": "vbn_otp", "label": "VBN — Bremen / Niedersachsen — OTP (API Key)"},
    {"value": "vbn_trias", "label": "VBN — Bremen / Niedersachsen — TRIAS (API Key)"},
    {"value": "vgn", "label": "VGN — Nürnberg"},
    {"value": "vmt", "label": "VMT — Thüringen (Erfurt / Jena / Weimar)"},
    {"value": "vmv", "label": "VMV — Mecklenburg-Vorpommern"},
    {"value": "vos", "label": "VOS — Osnabrück"},
    {"value": "vrn", "label": "VRN — Rhein-Neckar"},
    {"value": "vrr", "label": "VRR — Rhein-Ruhr (NRW)"},
    {"value": "vsn", "label": "VSN — Südniedersachsen (Göttingen)"},
    {"value": "vvo", "label": "VVO — Dresden"},
    {"value": "vvs", "label": "VVS — Stuttgart"},
    {"value": "wienerlinien_at", "label": "Wiener Linien — Österreich (Wien)"},
    {"value": "oebb", "label": "ÖBB — Österreich"},
]


# Free-text filter fields. They are offered as suggested values, not defaults:
# with a default, clearing a field made the frontend omit it and voluptuous put
# the old value back, so a filter could never be removed (issue #98).
TEXT_FILTER_KEYS = (CONF_LINE_FILTER, CONF_DESTINATION_FILTER, CONF_PLATFORM_FILTER, CONF_FAVORITE_LINES)


def _text_field(key: str, current: Any) -> vol.Optional:
    """Optional free-text field pre-filled with the current value but clearable."""
    return vol.Optional(key, description={"suggested_value": current or ""})


def _with_cleared_text_fields(user_input: Dict[str, Any]) -> Dict[str, Any]:
    """Store an emptied free-text field as "" instead of dropping it."""
    return {**{key: "" for key in TEXT_FILTER_KEYS}, **user_input}


def _provider_short_name(provider: Optional[str]) -> str:
    """Display name for entry titles: the part of the dropdown label before " — "."""
    for option in _PROVIDER_OPTIONS:
        if option["value"] == provider:
            return option["label"].split(" — ", 1)[0]
    return (provider or "").upper()


class OpenPublicTransportConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):  # type: ignore[call-arg]
    """Handle a config flow for Open Public Transport integration with autocomplete."""

    VERSION = 1

    def __init__(self):
        """Initialize the config flow."""
        self._entry_type: str = "departures"  # "departures" or "trip"
        self._provider: Optional[str] = None
        self._selected_stop: Optional[Dict[str, Any]] = None
        self._api_key: Optional[str] = None  # For Trafiklab or NTA (Primary)
        self._api_key_secondary: Optional[str] = None  # For NTA (Secondary, optional)
        self._otp_custom_url: Optional[str] = None  # For otp_custom provider
        # Trip planning fields
        self._trip_origin: Optional[Dict[str, Any]] = None
        self._trip_destination: Optional[Dict[str, Any]] = None
        self._trip_search_phase: str = "origin"  # "origin", "destination" or "via"
        # Optional via stop and the minimum stay there (issue #110)
        self._trip_via: Optional[Dict[str, Any]] = None
        self._trip_via_dwell: int = 0

        # Temp stop results — instance variable instead of hass.data to avoid cross-flow leaks
        self._found_stops: list[dict] = []

        # Reconfigure support
        self._reconfiguring: bool = False
        self._reconfigure_entry: Optional[config_entries.ConfigEntry] = None

        # API response cache to avoid duplicate requests
        self._search_cache: Dict[str, Dict[str, Any]] = {}
        self._cache_ttl: int = 300  # Cache TTL in seconds (5 minutes)

    @staticmethod
    def _provider_selector() -> SelectSelector:
        """Return alphabetically sorted provider dropdown."""
        options = _PROVIDER_OPTIONS
        return SelectSelector(SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN))

    async def async_step_user(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Handle the initial step - select entry type and provider."""
        errors: Dict[str, str] = {}

        if user_input is not None:
            self._entry_type = user_input.get("entry_type", "departures")

            if self._entry_type == "multi_stop":
                return await self.async_step_multi_stop()

            self._provider = user_input[CONF_PROVIDER]

            # Only EFA and OTP providers can plan trips — everything else would
            # create a trip sensor that never returns a connection (issue #80).
            if self._entry_type == "trip" and not supports_trip_planning(self._provider):
                errors["base"] = "trip_not_supported"
            else:
                if self._provider == PROVIDER_OTP_CUSTOM:
                    return await self.async_step_otp_custom_url()

                provider_class = get_provider_class(self._provider)
                if provider_class and provider_class(None).requires_api_key:  # type: ignore[arg-type]
                    return await self.async_step_api_key()

                if self._entry_type == "trip":
                    self._trip_search_phase = "origin"
                    return await self.async_step_trip_search()

                return await self.async_step_stop_search()

        entry_type_options = {
            "departures": "Abfahrtsanzeige / Departure Monitor",
            "trip": "Verbindungssuche / Trip Planner (A → B)",
            "multi_stop": "Multi-Stop / Mehrere Haltestellen kombinieren",
        }

        entry_type_default = (user_input or {}).get("entry_type", "departures")
        provider_default = (user_input or {}).get(CONF_PROVIDER, PROVIDER_VRR)

        schema = vol.Schema(
            {
                vol.Required("entry_type", default=entry_type_default): vol.In(entry_type_options),
                vol.Required(CONF_PROVIDER, default=provider_default): self._provider_selector(),
            }
        )

        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    def _find_credentials_from_application_credentials(self, provider: str) -> dict:
        """Return API key for a provider from HA's Application Credentials store."""
        try:
            from homeassistant.components.application_credentials import DATA_COMPONENT

            storage = self.hass.data.get(DATA_COMPONENT)
            if not storage:
                return {}
            all_creds = storage.async_client_credentials(DOMAIN)
            auth_domain = f"{DOMAIN}.{provider}"
            if auth_domain not in all_creds:
                return {}
            credential = all_creds[auth_domain]
            api_key = credential.client_id
            secondary_key = credential.client_secret
            if not api_key:
                return {}
            if provider in GENERIC_API_KEY_PROVIDERS:
                result = {CONF_API_KEY: api_key}
                if provider in SECONDARY_API_KEY_PROVIDERS and secondary_key:
                    result[CONF_API_KEY_SECONDARY] = secondary_key
                return result
            if provider == PROVIDER_OTP_CUSTOM:
                return {CONF_OTP_CUSTOM_API_KEY: api_key}
            if provider == PROVIDER_TRAFIKLAB_SE:
                return {CONF_TRAFIKLAB_API_KEY: api_key}
            if provider == PROVIDER_RMV:
                return {CONF_RMV_API_KEY: api_key}
            if provider == PROVIDER_NATIONAL_RAIL:
                return {CONF_NATIONAL_RAIL_API_KEY: api_key}
            if provider == PROVIDER_REJSEPLANEN:
                return {CONF_REJSEPLANEN_API_KEY: api_key}
            if provider in (PROVIDER_VBN_OTP, PROVIDER_VBN_TRIAS):
                return {CONF_VBN_API_KEY: api_key}
            if provider == PROVIDER_NTA_IE:
                result = {CONF_NTA_API_KEY: api_key}
                if secondary_key:
                    result[CONF_NTA_API_KEY_SECONDARY] = secondary_key
                return result
            if provider == PROVIDER_HVV_GTI:
                # GTI needs both halves; without the password nothing can be signed.
                if not secondary_key:
                    return {}
                return {CONF_HVV_GTI_USER: api_key, CONF_HVV_GTI_PASSWORD: secondary_key}
        except Exception as exc:
            _LOGGER.debug("Could not read from application_credentials: %s", exc)
        return {}

    def _find_existing_credentials(self, provider: str) -> dict:
        """Return stored credentials — checks Application Credentials store first, then config entries."""
        # Prefer central Application Credentials store
        result = self._find_credentials_from_application_credentials(provider)

        # For otp_custom also grab the URL from existing config entries (URLs are not credentials)
        if provider == PROVIDER_OTP_CUSTOM and CONF_OTP_BASE_URL not in result:
            for entry in self.hass.config_entries.async_entries(DOMAIN):
                ep = entry.data.get(CONF_PROVIDER) or entry.data.get("trip_provider")
                if ep == provider and CONF_OTP_BASE_URL in entry.data:
                    result[CONF_OTP_BASE_URL] = entry.data[CONF_OTP_BASE_URL]
                    break

        if result:
            return result

        # Fall back to searching existing config entries (legacy / first-run)
        key_map: Dict[str, list] = {
            PROVIDER_OTP_CUSTOM: [CONF_OTP_CUSTOM_API_KEY, CONF_OTP_BASE_URL],
            **{
                provider: (
                    [CONF_API_KEY, CONF_API_KEY_SECONDARY]
                    if provider in SECONDARY_API_KEY_PROVIDERS
                    else [CONF_API_KEY]
                )
                for provider in GENERIC_API_KEY_PROVIDERS
            },
            PROVIDER_VBN_OTP: [CONF_VBN_API_KEY],
            PROVIDER_VBN_TRIAS: [CONF_VBN_API_KEY],
            PROVIDER_TRAFIKLAB_SE: [CONF_TRAFIKLAB_API_KEY],
            PROVIDER_NTA_IE: [CONF_NTA_API_KEY, CONF_NTA_API_KEY_SECONDARY],
            PROVIDER_RMV: [CONF_RMV_API_KEY],
            PROVIDER_NATIONAL_RAIL: [CONF_NATIONAL_RAIL_API_KEY],
            PROVIDER_REJSEPLANEN: [CONF_REJSEPLANEN_API_KEY],
            PROVIDER_HVV_GTI: [CONF_HVV_GTI_USER, CONF_HVV_GTI_PASSWORD],
        }
        keys = key_map.get(provider, [])
        if not keys:
            return {}
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            ep = entry.data.get(CONF_PROVIDER) or entry.data.get("trip_provider")
            if ep == provider:
                found = {k: entry.data[k] for k in keys if k in entry.data}
                if found:
                    return found
        return {}

    _PROVIDER_CREDENTIAL_NAMES: Dict[str, str] = {
        PROVIDER_OTP_CUSTOM: "OTP2 Eigene Instanz",
        PROVIDER_TRAFIKLAB_SE: "Trafiklab (Schweden)",
        PROVIDER_RMV: "RMV (Rhein-Main)",
        PROVIDER_VBN_OTP: "VBN (Bremen/Niedersachsen) — OTP",
        PROVIDER_VBN_TRIAS: "VBN (Bremen/Niedersachsen) — TRIAS",
        PROVIDER_NTA_IE: "NTA (Irland)",
        PROVIDER_NATIONAL_RAIL: "National Rail (Großbritannien)",
        PROVIDER_REJSEPLANEN: "Rejseplanen (Dänemark)",
        PROVIDER_HVV_GTI: "HVV Geofox GTI (Hamburg)",
    }

    async def _async_store_credential(self, provider: str) -> None:
        """Persist the current API key in HA's Application Credentials store."""
        if not self._api_key and provider != PROVIDER_OTP_CUSTOM:
            return
        secondary = ""
        key = self._api_key or ""
        if provider in (PROVIDER_NTA_IE, PROVIDER_HVV_GTI):
            secondary = self._api_key_secondary or ""
        if not key:
            return
        name = self._PROVIDER_CREDENTIAL_NAMES.get(provider, f"{provider.upper()} API Key")
        try:
            await async_import_client_credential(
                self.hass,
                DOMAIN,
                ClientCredential(
                    client_id=key,
                    client_secret=secondary,
                    name=name,
                ),
                auth_domain=f"{DOMAIN}.{provider}",
            )
        except Exception as exc:
            _LOGGER.debug("Could not store credential in application_credentials: %s", exc)

    async def async_step_otp_custom_url(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """URL + optional API key for a user-provided OTP2 instance."""
        # Auto-reuse URL + key from an existing entry
        if user_input is None and not self._otp_custom_url:
            creds = self._find_existing_credentials(PROVIDER_OTP_CUSTOM)
            if creds.get(CONF_OTP_BASE_URL):
                self._otp_custom_url = creds[CONF_OTP_BASE_URL]
                self._api_key = creds.get(CONF_OTP_CUSTOM_API_KEY) or None
                if self._entry_type == "trip":
                    self._trip_search_phase = "origin"
                    return await self.async_step_trip_search()
                return await self.async_step_stop_search()

        errors: Dict[str, str] = {}
        if user_input is not None:
            url = user_input.get(CONF_OTP_BASE_URL, "").strip()
            if not _is_http_url(url):
                errors[CONF_OTP_BASE_URL] = "otp_url_required"
            else:
                api_key = user_input.get(CONF_OTP_CUSTOM_API_KEY, "").strip() or None
                # Health-check: verify the OTP instance is reachable before proceeding
                try:
                    session = async_get_clientsession(self.hass)
                    headers = {"Accept": "application/json"}
                    if api_key:
                        headers["X-API-Key"] = api_key
                    health_url = f"{url.rstrip('/')}/index"
                    async with session.get(
                        health_url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)
                    ) as resp:
                        if resp.status not in (200, 204):
                            errors[CONF_OTP_BASE_URL] = "cannot_connect"
                except Exception:
                    errors[CONF_OTP_BASE_URL] = "cannot_connect"

                if not errors:
                    self._otp_custom_url = url
                    self._api_key = api_key
                    if self._entry_type == "trip":
                        self._trip_search_phase = "origin"
                        return await self.async_step_trip_search()
                    return await self.async_step_stop_search()

        # A plain string with a URL-typed selector, not cv.url: HA cannot
        # serialize a bare validator function into a form schema, which made
        # this whole step fail to render.
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_OTP_BASE_URL,
                    description={"suggested_value": "http://192.168.1.10:8080/otp/routers/default"},
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(CONF_OTP_CUSTOM_API_KEY): str,
            }
        )
        return self.async_show_form(
            step_id="otp_custom_url",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "info": (
                    "Base URL of your OTP2 instance up to and including the router path, "
                    "e.g. http://192.168.1.10:8080/otp/routers/default. "
                    "Leave API key empty if your server runs without auth."
                )
            },
        )

    async def async_step_api_key(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Handle API key input for providers that require it."""
        errors = {}

        provider_class = get_provider_class(self._provider)
        if not provider_class or not provider_class(None).requires_api_key:  # type: ignore[arg-type]
            # Should not happen, but handle gracefully
            return await self.async_step_stop_search()

        # Auto-reuse credentials from an existing entry for this provider
        if user_input is None and not self._api_key:
            creds = self._find_existing_credentials(self._provider or "")
            if self._provider in GENERIC_API_KEY_PROVIDERS and (
                creds.get(CONF_API_KEY) or creds.get(CONF_API_KEY_SECONDARY)
            ):
                self._api_key = creds.get(CONF_API_KEY) or None
                self._api_key_secondary = creds.get(CONF_API_KEY_SECONDARY) or None
                return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_TRAFIKLAB_SE and creds.get(CONF_TRAFIKLAB_API_KEY):
                self._api_key = creds[CONF_TRAFIKLAB_API_KEY]
                return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_RMV and creds.get(CONF_RMV_API_KEY):
                self._api_key = creds[CONF_RMV_API_KEY]
                return await self._async_next_step_after_api_key()
            elif self._provider in (PROVIDER_VBN_OTP, PROVIDER_VBN_TRIAS) and creds.get(CONF_VBN_API_KEY):
                self._api_key = creds[CONF_VBN_API_KEY]
                return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_NTA_IE and creds.get(CONF_NTA_API_KEY):
                self._api_key = creds[CONF_NTA_API_KEY]
                self._api_key_secondary = creds.get(CONF_NTA_API_KEY_SECONDARY)
                return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_NATIONAL_RAIL and creds.get(CONF_NATIONAL_RAIL_API_KEY):
                self._api_key = creds[CONF_NATIONAL_RAIL_API_KEY]
                return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_REJSEPLANEN and creds.get(CONF_REJSEPLANEN_API_KEY):
                self._api_key = creds[CONF_REJSEPLANEN_API_KEY]
                return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_HVV_GTI and creds.get(CONF_HVV_GTI_USER):
                self._api_key = creds[CONF_HVV_GTI_USER]
                self._api_key_secondary = creds.get(CONF_HVV_GTI_PASSWORD)
                return await self._async_next_step_after_api_key()

        if user_input is not None:
            if self._provider in SECONDARY_API_KEY_PROVIDERS:
                api_key = user_input.get(CONF_API_KEY, "").strip()
                secondary = user_input.get(CONF_API_KEY_SECONDARY, "").strip()
                if not api_key and not secondary:
                    errors["base"] = "api_key_required"
                else:
                    self._api_key = api_key or None
                    self._api_key_secondary = secondary or None
                    return await self._async_next_step_after_api_key()
            elif self._provider in GENERIC_API_KEY_PROVIDERS:
                api_key = user_input.get(CONF_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_API_KEY] = "api_key_required"
                else:
                    self._api_key = api_key
                    return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_TRAFIKLAB_SE:
                api_key = user_input.get(CONF_TRAFIKLAB_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_TRAFIKLAB_API_KEY] = "trafiklab_api_key_required"
                else:
                    self._api_key = api_key
                    return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_NTA_IE:
                api_key = user_input.get(CONF_NTA_API_KEY, "").strip()
                api_key_secondary = user_input.get(CONF_NTA_API_KEY_SECONDARY, "").strip()
                if not api_key:
                    errors[CONF_NTA_API_KEY] = "nta_api_key_required"
                else:
                    self._api_key = api_key
                    self._api_key_secondary = api_key_secondary if api_key_secondary else None
                    return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_RMV:
                api_key = user_input.get(CONF_RMV_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_RMV_API_KEY] = "rmv_api_key_required"
                else:
                    self._api_key = api_key
                    return await self._async_next_step_after_api_key()
            elif self._provider in (PROVIDER_VBN_OTP, PROVIDER_VBN_TRIAS):
                api_key = user_input.get(CONF_VBN_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_VBN_API_KEY] = "vbn_api_key_required"
                else:
                    self._api_key = api_key
                    return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_NATIONAL_RAIL:
                api_key = user_input.get(CONF_NATIONAL_RAIL_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_NATIONAL_RAIL_API_KEY] = "national_rail_api_key_required"
                else:
                    self._api_key = api_key
                    return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_REJSEPLANEN:
                api_key = user_input.get(CONF_REJSEPLANEN_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_REJSEPLANEN_API_KEY] = "rejseplanen_api_key_required"
                else:
                    self._api_key = api_key
                    return await self._async_next_step_after_api_key()
            elif self._provider == PROVIDER_HVV_GTI:
                # GTI signs every request, so both halves are mandatory: the
                # username identifies the app, the password is the HMAC key.
                user = user_input.get(CONF_HVV_GTI_USER, "").strip()
                password = user_input.get(CONF_HVV_GTI_PASSWORD, "").strip()
                if not user or not password:
                    errors["base"] = "hvv_gti_credentials_required"
                else:
                    self._api_key = user
                    self._api_key_secondary = password
                    return await self._async_next_step_after_api_key()

        # Show appropriate schema based on provider
        if self._provider in SECONDARY_API_KEY_PROVIDERS:
            schema = vol.Schema({vol.Optional(CONF_API_KEY): str, vol.Optional(CONF_API_KEY_SECONDARY): str})
            description = GENERIC_API_KEY_PROVIDERS[self._provider]
        elif self._provider in GENERIC_API_KEY_PROVIDERS:
            schema = vol.Schema({vol.Required(CONF_API_KEY): str})
            description = GENERIC_API_KEY_PROVIDERS[self._provider]
        elif self._provider == PROVIDER_TRAFIKLAB_SE:
            schema = vol.Schema(
                {
                    vol.Required(CONF_TRAFIKLAB_API_KEY): str,
                }
            )
            description = "Trafiklab API key is required. Get one at trafiklab.se"
        elif self._provider == PROVIDER_RMV:
            schema = vol.Schema(
                {
                    vol.Required(CONF_RMV_API_KEY): str,
                }
            )
            description = "RMV API key is required. Request one at opendata.rmv.de"
        elif self._provider in (PROVIDER_VBN_OTP, PROVIDER_VBN_TRIAS):
            schema = vol.Schema(
                {
                    vol.Required(CONF_VBN_API_KEY): str,
                }
            )
            description = "VBN API key is required. Request a free key at api@vbn.de"
        elif self._provider == PROVIDER_NATIONAL_RAIL:
            schema = vol.Schema({vol.Required(CONF_NATIONAL_RAIL_API_KEY): str})
            description = (
                "National Rail API key required. Register for free at opendata.nationalrail.co.uk (100k calls/month)."
            )
        elif self._provider == PROVIDER_REJSEPLANEN:
            schema = vol.Schema({vol.Required(CONF_REJSEPLANEN_API_KEY): str})
            description = "Rejseplanen API key required. Register for free at labs.rejseplanen.dk (50k calls/month, non-commercial)."
        elif self._provider == PROVIDER_HVV_GTI:
            schema = vol.Schema(
                {
                    vol.Required(CONF_HVV_GTI_USER): str,
                    vol.Required(CONF_HVV_GTI_PASSWORD): str,
                }
            )
            description = (
                "HVV Geofox GTI credentials required (username + password). "
                "Request them for free by email at api@hochbahn.de, see hvv.de/de/fahrplaene/"
                "abruf-fahrplaninfos/datenabruf. Free for non-commercial travel information only."
            )
        else:  # NTA
            schema = vol.Schema(
                {
                    vol.Required(CONF_NTA_API_KEY): str,
                    vol.Optional(CONF_NTA_API_KEY_SECONDARY): str,
                }
            )
            description = "NTA Primary API key is required. Secondary key is optional (used as fallback if Primary fails). Get both keys at developer.nationaltransport.ie"

        return self.async_show_form(
            step_id="api_key",
            data_schema=schema,
            errors=errors,
            description_placeholders={"info": description},
        )

    async def _async_next_step_after_api_key(self) -> FlowResult:
        """Route to trip search or stop search depending on entry_type."""
        if self._entry_type == "trip":
            self._trip_search_phase = "origin"
            return await self.async_step_trip_search()
        if self._provider == PROVIDER_NTA_IE:
            return await self.async_step_nta_stop_id()
        return await self.async_step_stop_search()

    async def async_step_nta_stop_id(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """NTA: accept manual stop ID and validate connectivity before proceeding."""
        errors: Dict[str, str] = {}

        if user_input is not None:
            station_id = user_input.get(CONF_STATION_ID, "").strip()
            if not station_id:
                errors[CONF_STATION_ID] = "station_id_required"
            else:
                # Validate: attempt a minimal GTFS-RT fetch to confirm key + reachability
                try:
                    session = async_get_clientsession(self.hass)
                    provider_instance = get_provider(
                        PROVIDER_NTA_IE,
                        session,
                        api_key=self._api_key,
                        api_key_secondary=self._api_key_secondary,
                    )
                    if provider_instance:
                        await provider_instance.fetch_departures(station_id, "", station_id, 1)
                except AuthenticationError as exc:
                    _LOGGER.error("NTA rejected the API key: %s", exc)
                    errors["base"] = "invalid_auth"
                except Exception as exc:  # noqa: BLE001 — any failure means "not usable yet"
                    _LOGGER.error("NTA connectivity check failed: %s", exc)
                    errors["base"] = "cannot_connect"

                if not errors:
                    self._selected_stop = {"id": station_id, "name": station_id, "place": ""}
                    return await self.async_step_settings()

        schema = vol.Schema({vol.Required(CONF_STATION_ID): str})
        return self.async_show_form(
            step_id="nta_stop_id",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "info": (
                    "NTA stop IDs look like 8250DB002011. "
                    "Find your stop ID at developer.nationaltransport.ie or in the GTFS Static feed."
                )
            },
        )

    async def async_step_stop_search(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Handle combined stop search and selection step.

        Shows a search field. After searching, shows the results as a dropdown
        together with the search field so the user can refine or select.
        """
        # Validate API key for providers that need it
        if (
            self._provider in (PROVIDER_TRAFIKLAB_SE, PROVIDER_RMV, PROVIDER_VBN_OTP, PROVIDER_VBN_TRIAS)
            and not self._api_key
        ):
            return await self.async_step_api_key()
        if self._provider == PROVIDER_NTA_IE and not self._api_key:
            return self.async_show_form(
                step_id="api_key",
                data_schema=vol.Schema(
                    {
                        vol.Required(CONF_NTA_API_KEY): str,
                        vol.Optional(CONF_NTA_API_KEY_SECONDARY): str,
                    }
                ),
                errors={"base": "api_key_required"},
            )
        errors = {}
        status_placeholder: Dict[str, str] = {"status": ""}

        if user_input is not None:
            # User selected a stop from dropdown
            selected_id = user_input.get("stop")
            if selected_id:
                for stop in self._found_stops:
                    if isinstance(stop, dict) and stop.get("id") == selected_id:
                        self._selected_stop = stop
                        return await self.async_step_settings()

            # User entered a search term
            search_term = user_input.get("stop_search", "").strip()
            if not search_term:
                errors["stop_search"] = "empty_search"
            else:
                try:
                    stops = await self._search_stops(search_term)
                except Exception as exc:  # noqa: BLE001 — mapped to a user-facing error below
                    self._forget_search(search_term)
                    self._found_stops = []
                    errors["stop_search"] = self._search_error_key(exc, status_placeholder)
                else:
                    if not isinstance(stops, list):
                        self._forget_search(search_term)
                        self._found_stops = []
                        errors["stop_search"] = "api_error"
                    elif not stops:
                        errors["stop_search"] = "no_results"
                    elif len(stops) == 1:
                        self._selected_stop = stops[0]
                        return await self.async_step_settings()
                    else:
                        # Store results and show selection step
                        self._found_stops = stops
                        self._last_search_term = search_term
                        return await self.async_step_stop_select()

        schema = vol.Schema(
            {
                vol.Required("stop_search"): str,
            }
        )

        return self.async_show_form(
            step_id="stop_search",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "provider": self._provider.upper() if self._provider else "",
                **status_placeholder,
            },
        )

    async def async_step_stop_select(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Let user select from search results or refine the search."""
        if user_input is not None:
            # User selected a stop
            selected_id = user_input.get("stop")
            if selected_id == "__search_again__":
                # User wants to search again
                self._found_stops = []
                return await self.async_step_stop_search()

            if selected_id:
                for stop in self._found_stops:
                    if isinstance(stop, dict) and stop.get("id") == selected_id:
                        self._selected_stop = stop
                        return await self.async_step_settings()

            return await self.async_step_settings()

        # Load stops from temporary storage
        stops = self._found_stops

        if not isinstance(stops, list) or not stops:
            self._found_stops = []
            return await self.async_step_stop_search()

        # Build dropdown: "Haltestellenname, Ort" format
        stop_options = {"__search_again__": "🔍 Neue Suche / New search..."}
        for stop in stops:
            if isinstance(stop, dict) and "id" in stop and "name" in stop:
                name = stop["name"]
                place = stop.get("place", "")
                if place and place not in name:
                    stop_options[stop["id"]] = f"{name}, {place}"
                else:
                    stop_options[stop["id"]] = name

        schema = vol.Schema(
            {
                vol.Required("stop"): vol.In(stop_options),
            }
        )

        search_term = getattr(self, "_last_search_term", "")
        return self.async_show_form(
            step_id="stop_select",
            data_schema=schema,
            description_placeholders={
                "count": str(len(stops)),
                "search_term": search_term,
            },
        )

    def _settings_default(self, key: str, fallback: Any) -> Any:
        """Return what the settings form should offer for one field.

        Reconfigure exists to move an entry to a different stop, but it reuses
        this step and writes the whole form back into ``entry.data``. Offering
        hardcoded defaults there would silently reset every other setting on
        submit, so the current value is offered instead. A fresh setup has no
        entry to read and gets the plain default.
        """
        entry = self._reconfigure_entry if self._reconfiguring else None
        if entry is None:
            return fallback
        return entry.options.get(key, entry.data.get(key, fallback))

    async def async_step_settings(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Handle settings step - departures, transport types, scan interval."""
        if user_input is not None:
            user_input = _with_cleared_text_fields(user_input)
        # Define schema first (needed for error handling)
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_DEPARTURES, default=self._settings_default(CONF_DEPARTURES, DEFAULT_DEPARTURES)
                ): vol.All(int, vol.Range(min=1, max=20)),
                vol.Optional(
                    CONF_TRANSPORTATION_TYPES,
                    default=self._settings_default(CONF_TRANSPORTATION_TYPES, list(TRANSPORTATION_TYPES.keys())),
                ): cv.multi_select(TRANSPORTATION_TYPES),
                vol.Optional(
                    CONF_SCAN_INTERVAL, default=self._settings_default(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                ): vol.All(int, vol.Range(min=10, max=3600)),
                vol.Optional(
                    CONF_USE_PROVIDER_LOGO, default=self._settings_default(CONF_USE_PROVIDER_LOGO, False)
                ): bool,
                vol.Optional(
                    CONF_DELAY_THRESHOLD, default=self._settings_default(CONF_DELAY_THRESHOLD, DEFAULT_DELAY_THRESHOLD)
                ): vol.All(int, vol.Range(min=1, max=30)),
                _text_field(CONF_LINE_FILTER, self._settings_default(CONF_LINE_FILTER, "")): str,
                _text_field(CONF_DESTINATION_FILTER, self._settings_default(CONF_DESTINATION_FILTER, "")): str,
                _text_field(CONF_PLATFORM_FILTER, self._settings_default(CONF_PLATFORM_FILTER, "")): str,
                _text_field(CONF_FAVORITE_LINES, self._settings_default(CONF_FAVORITE_LINES, "")): str,
                vol.Optional(
                    CONF_WALKING_TIME, default=self._settings_default(CONF_WALKING_TIME, DEFAULT_WALKING_TIME)
                ): vol.All(int, vol.Range(min=0, max=30)),
            }
        )

        if user_input is not None:
            # Validate that we have a selected stop
            if self._selected_stop is None:
                return self.async_abort(reason="no_stop_selected")

            # Combine all collected data
            data = {
                CONF_PROVIDER: self._provider,
                CONF_STATION_ID: self._selected_stop.get("id"),
                "place_dm": self._selected_stop.get("place", ""),
                "name_dm": self._selected_stop.get("name", ""),
                "agency_name": self._selected_stop.get("agency", ""),
                CONF_DEPARTURES: user_input[CONF_DEPARTURES],
                CONF_TRANSPORTATION_TYPES: user_input[CONF_TRANSPORTATION_TYPES],
                CONF_SCAN_INTERVAL: user_input[CONF_SCAN_INTERVAL],
                CONF_USE_PROVIDER_LOGO: user_input.get(CONF_USE_PROVIDER_LOGO, False),
                # These are offered by the settings form but used to be dropped
                # on save, so a filter set during setup silently did nothing
                # until it was entered again under Options.
                CONF_DELAY_THRESHOLD: user_input.get(CONF_DELAY_THRESHOLD, DEFAULT_DELAY_THRESHOLD),
                CONF_LINE_FILTER: user_input.get(CONF_LINE_FILTER, "").strip(),
                CONF_DESTINATION_FILTER: user_input.get(CONF_DESTINATION_FILTER, "").strip(),
                CONF_PLATFORM_FILTER: user_input.get(CONF_PLATFORM_FILTER, "").strip(),
                CONF_FAVORITE_LINES: user_input.get(CONF_FAVORITE_LINES, "").strip(),
                CONF_WALKING_TIME: user_input.get(CONF_WALKING_TIME, DEFAULT_WALKING_TIME),
            }
            # Add API key for Trafiklab or NTA (required)
            if self._provider == PROVIDER_TRAFIKLAB_SE:
                if not self._api_key:
                    # This shouldn't happen if flow is correct, but validate anyway
                    return self.async_show_form(
                        step_id="settings",
                        data_schema=schema,
                        errors={"base": "trafiklab_api_key_required"},
                    )
                data[CONF_TRAFIKLAB_API_KEY] = self._api_key
            elif self._provider == PROVIDER_NTA_IE:
                if not self._api_key:
                    # This shouldn't happen if flow is correct, but validate anyway
                    return self.async_show_form(
                        step_id="settings",
                        data_schema=schema,
                        errors={"base": "nta_api_key_required"},
                    )
                data[CONF_NTA_API_KEY] = self._api_key
                if self._api_key_secondary:
                    data[CONF_NTA_API_KEY_SECONDARY] = self._api_key_secondary
            elif self._provider == PROVIDER_HVV_GTI:
                if not self._api_key or not self._api_key_secondary:
                    return self.async_show_form(
                        step_id="settings",
                        data_schema=schema,
                        errors={"base": "hvv_gti_credentials_required"},
                    )
                data[CONF_HVV_GTI_USER] = self._api_key
                data[CONF_HVV_GTI_PASSWORD] = self._api_key_secondary
            elif self._provider == PROVIDER_RMV:
                if not self._api_key:
                    return self.async_show_form(
                        step_id="settings",
                        data_schema=schema,
                        errors={"base": "rmv_api_key_required"},
                    )
                data[CONF_RMV_API_KEY] = self._api_key
            elif self._provider in (PROVIDER_VBN_OTP, PROVIDER_VBN_TRIAS):
                if not self._api_key:
                    return self.async_show_form(
                        step_id="settings",
                        data_schema=schema,
                        errors={"base": "vbn_api_key_required"},
                    )
                data[CONF_VBN_API_KEY] = self._api_key
            elif self._provider == PROVIDER_NATIONAL_RAIL:
                if not self._api_key:
                    return self.async_show_form(
                        step_id="settings",
                        data_schema=schema,
                        errors={"base": "national_rail_api_key_required"},
                    )
                data[CONF_NATIONAL_RAIL_API_KEY] = self._api_key
            elif self._provider == PROVIDER_REJSEPLANEN:
                if not self._api_key:
                    return self.async_show_form(
                        step_id="settings",
                        data_schema=schema,
                        errors={"base": "rejseplanen_api_key_required"},
                    )
                data[CONF_REJSEPLANEN_API_KEY] = self._api_key
            elif self._provider == PROVIDER_OTP_CUSTOM:
                if self._otp_custom_url:
                    data[CONF_OTP_BASE_URL] = self._otp_custom_url
                if self._api_key:
                    data[CONF_OTP_CUSTOM_API_KEY] = self._api_key

            if self._provider in GENERIC_API_KEY_PROVIDERS:
                if self._api_key:
                    data[CONF_API_KEY] = self._api_key
                if self._api_key_secondary and self._provider in SECONDARY_API_KEY_PROVIDERS:
                    data[CONF_API_KEY_SECONDARY] = self._api_key_secondary

            # Persist API key in Application Credentials store
            if self._provider:
                await self._async_store_credential(self._provider)

            # Create title (self._selected_stop validated above)
            place = self._selected_stop.get("place", "")
            name = self._selected_stop.get("name", "")
            title = f"{' '.join(part for part in (_provider_short_name(self._provider), place) if part)} - {name}"

            # A filtered entry says what it is filtered to, both in its title and
            # in the device name, so two entries for one station are tellable
            # apart at a glance (issue #55).
            label = filter_label(user_input)
            if label:
                title = f"{title} ({label})"

            self._found_stops = []

            if self._reconfiguring and self._reconfigure_entry:
                # Reconfigure only moves the entry to a different stop. Carry the
                # existing discriminator over untouched — regenerating it here
                # would rename every entity of the entry.
                for key in (CONF_ENTRY_SUFFIX, CONF_ENTRY_LABEL):
                    existing = self._reconfigure_entry.data.get(key)
                    if existing:
                        data[key] = existing
                return self.async_update_reload_and_abort(
                    self._reconfigure_entry,
                    title=title,
                    data=data,
                    reason="reconfigure_successful",
                )

            # Create unique ID (self._selected_stop validated above).
            #
            # An unfiltered entry keeps the historical f"{provider}_{stop_id}",
            # so nothing that already exists is renamed. A filtered entry gets a
            # stable suffix derived from its filters, which is what allows the
            # same station to be added twice for two directions — and still
            # aborts as already_configured when the filters are identical.
            unique_id = f"{self._provider}_{self._selected_stop['id']}"
            suffix = filter_discriminator(user_input)
            if suffix:
                unique_id = f"{unique_id}_{suffix}"
                data[CONF_ENTRY_SUFFIX] = suffix
                data[CONF_ENTRY_LABEL] = label

            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()

            return self.async_create_entry(title=title, data=data)

        stop_name = self._selected_stop.get("name", "Unknown") if self._selected_stop else "Unknown"

        return self.async_show_form(
            step_id="settings", data_schema=schema, description_placeholders={"stop": stop_name}
        )

    def _forget_search(self, search_term: str) -> None:
        """Drop a cached search so a failure is never served again from cache."""
        cache_key = self._get_cache_key(self._provider, search_term, "stop")
        self._search_cache.pop(cache_key, None)

    def _search_error_key(self, exc: Exception, placeholders: Dict[str, str]) -> str:
        """Map a failed stop search onto a translated config-flow error key.

        Before the library raised (issue #88), every one of these cases ended up
        as "no results found", which sent users hunting for a better search term
        during a provider outage.
        """
        if isinstance(exc, AuthenticationError):
            _LOGGER.error("Stop search authentication failed: %s", exc)
            return "invalid_auth"
        if isinstance(exc, (ApiTimeoutError, ApiConnectionError)):
            _LOGGER.error("Stop search could not reach the provider: %s", exc)
            return "cannot_connect"
        if isinstance(exc, ApiError):
            _LOGGER.error("Stop search failed: %s", exc)
            placeholders["status"] = str(exc.status)
            return "api_error"
        if isinstance(exc, ApiResponseError):
            # A 200 the provider's own parser could not use — there is no status
            # to show, so it must not fall into the "(HTTP {status})" message.
            _LOGGER.error("Stop search got an unusable response: %s", exc)
            return "invalid_response"
        _LOGGER.error("Stop search raised exception: %s", exc, exc_info=True)
        return "unknown"

    async def _search_stops(self, search_term: str) -> List[Dict[str, Any]]:
        """Search for stops/stations using STOPFINDER API with caching.

        Args:
            search_term: Search term for stops

        Returns:
            List of stop dictionaries
        """
        # Check cache first
        cache_key = self._get_cache_key(self._provider, search_term, "stop")
        cached_results = self._get_from_cache(cache_key)

        if cached_results is not None:
            # Double-check that cached results is a list (defensive programming)
            if not isinstance(cached_results, list):
                _LOGGER.warning(
                    "Cache returned invalid type %s, expected list. Clearing cache entry.", type(cached_results)
                )
                self._search_cache.pop(cache_key, None)
            else:
                _LOGGER.debug("Returning %d cached results for: %s", len(cached_results), search_term)
                return cached_results

        # Cache miss - fetch from API
        _LOGGER.debug("Cache miss, fetching from API for: %s", search_term)

        # Use provider instance for stop search if available
        provider_instance = get_provider(
            self._provider,
            async_get_clientsession(self.hass),
            api_key=self._api_key,
            api_key_secondary=self._api_key_secondary,
            custom_url=self._otp_custom_url,
        )
        if provider_instance:
            try:
                results = await provider_instance.search_stops(search_term)
            except OpenPublicTransportError:
                # Let API failures reach the flow step: it has to tell the user
                # "the provider is down" instead of "no results found" (#88).
                raise
            except Exception as e:  # noqa: BLE001 — unexpected provider bug, not an API failure
                # The library reports API failures as OpenPublicTransportError
                # (handled above). Anything else is unexpected, so the legacy
                # inline implementation below still gets its chance.
                _LOGGER.error("Error searching stops with provider: %s", e, exc_info=True)
            else:
                # Only successful searches are cached; a failure must not stick.
                self._store_in_cache(cache_key, results)
                return results

        # Fallback to old implementation
        if self._provider == PROVIDER_TRAFIKLAB_SE:
            return await self._search_stops_trafiklab(search_term)
        if self._provider == PROVIDER_NTA_IE:
            return await self._search_stops_nta(search_term)

        api_url = self._get_stopfinder_url()

        # URL-encode the search term to handle special characters (spaces, umlauts, etc.)
        encoded_search = quote(search_term, safe="")

        params = (
            f"outputFormat=rapidJSON&"
            f"locationServerActive=1&"
            f"type_sf=stop&"
            f"name_sf={encoded_search}&"
            f"SpEncId=0"
        )

        url = f"{api_url}?{params}"
        _LOGGER.debug("VRR/KVV/HVV stop search URL: %s", url)
        session = async_get_clientsession(self.hass)

        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as response:
                if response.status in (401, 403):
                    raise AuthenticationError(self._provider, response.status)
                if response.status != 200:
                    raise ApiError(self._provider, response.status)

                try:
                    # content_type=None: some EFA hosts send RapidJSON with a
                    # text/xml header (issue #79).
                    data = await response.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError) as e:
                    raise ApiResponseError(f"{self._provider}: invalid JSON response ({e})") from e
        except asyncio.TimeoutError as e:
            raise ApiTimeoutError(f"{self._provider}: stop search timed out after 10s") from e
        except aiohttp.ClientError as e:
            raise ApiConnectionError(f"{self._provider}: stop search connection failed ({e})") from e

        if not isinstance(data, dict):
            raise ApiResponseError(f"{self._provider}: API returned {type(data).__name__} instead of an object")

        _LOGGER.debug("API response type: %s, locations count: %s", type(data), len(data.get("locations", [])))

        result = self._parse_stopfinder_response(data, search_type="stop", search_term=search_term)

        if not isinstance(result, list):
            raise ApiResponseError(f"{self._provider}: stop search parser returned {type(result).__name__}")

        # Store in cache before returning
        self._store_in_cache(cache_key, result)

        return result

    async def _search_stops_nta(self, search_term: str) -> List[Dict[str, Any]]:
        """Search for stops - NTA requires direct stop_id input.

        Args:
            search_term: Search term (treated as stop_id for NTA)

        Returns:
            List with single stop if valid stop_id format
        """
        # NTA doesn't have a stop search API without GTFS Static
        # User needs to enter the stop_id directly
        # If the search term looks like a stop_id, return it as a result
        search_term = search_term.strip()
        if search_term:
            # Return the search term as a potential stop_id
            return [
                {
                    "id": search_term,
                    "name": f"Stop {search_term}",
                    "place": "Ireland",
                    "area_type": "",
                    "transport_modes": [],
                }
            ]
        return []

    def _get_stopfinder_url(self) -> str:
        """Get the STOPFINDER API URL based on provider."""
        if self._provider == PROVIDER_VRR:
            return "https://openservice.vrr.de/static03/XML_STOPFINDER_REQUEST"
        elif self._provider == PROVIDER_KVV:
            return "https://projekte.kvv-efa.de/sl3-alone/XML_STOPFINDER_REQUEST"
        elif self._provider == PROVIDER_HVV:
            # HVV uses the same efa.de domain as the departure API
            return "https://hvv.efa.de/efa/XML_STOPFINDER_REQUEST"
        else:
            return "https://openservice.vrr.de/static03/XML_STOPFINDER_REQUEST"

    async def _search_stops_trafiklab(self, search_term: str) -> List[Dict[str, Any]]:
        """Search for stops using Trafiklab Stop Lookup API.

        Args:
            search_term: Search term for stops

        Returns:
            List of stop dictionaries
        """
        if not self._api_key:
            raise AuthenticationError(self._provider, 401, "Trafiklab: an API key is required")

        # URL encode the search term to handle special characters
        encoded_search = quote(search_term, safe="")
        url = f"https://realtime-api.trafiklab.se/v1/stops/name/{encoded_search}"
        params = {"key": self._api_key}
        session = async_get_clientsession(self.hass)

        max_retries = 3
        last_error: Optional[OpenPublicTransportError] = None
        for attempt in range(1, max_retries + 1):
            try:
                async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10)) as response:
                    if response.status == 200:
                        try:
                            data = await response.json()
                        except (ValueError, aiohttp.ContentTypeError) as e:
                            last_error = ApiResponseError(f"Trafiklab: invalid JSON response ({e})")
                            if attempt < max_retries:
                                await asyncio.sleep(2**attempt)
                                continue
                            raise last_error

                        # Validate response type
                        if not isinstance(data, dict):
                            last_error = ApiResponseError(
                                f"Trafiklab: API returned {type(data).__name__} instead of an object"
                            )
                            if attempt < max_retries:
                                await asyncio.sleep(2**attempt)
                                continue
                            raise last_error

                        # Parse Trafiklab response
                        stop_groups = data.get("stop_groups", [])
                        results = []

                        for stop_group in stop_groups:
                            if not isinstance(stop_group, dict):
                                continue

                            # Get the first stop's place if available
                            stops = stop_group.get("stops", [])
                            place = None
                            if stops and isinstance(stops[0], dict):
                                # Try to extract place from stop name or use area name
                                stop_name = stop_group.get("name", "")
                                place = stop_name.split(",")[-1].strip() if "," in stop_name else None

                            result = {
                                "id": stop_group.get("id", ""),
                                "name": stop_group.get("name", ""),
                                "place": place or "",
                                "area_type": stop_group.get("area_type", ""),
                                "transport_modes": stop_group.get("transport_modes", []),
                            }
                            results.append(result)

                        # Store in cache only on success
                        cache_key = self._get_cache_key(self._provider, search_term, "stop")
                        self._store_in_cache(cache_key, results)

                        return results
                    elif response.status in (401, 403):
                        # Never retry a rejected key — it will stay rejected.
                        raise AuthenticationError(self._provider, response.status)
                    elif response.status == 404:
                        # Never retry a dead endpoint either.
                        raise ApiError(self._provider, 404)
                    else:
                        _LOGGER.warning(
                            "Trafiklab API returned status %s on attempt %d/%d", response.status, attempt, max_retries
                        )
                        last_error = ApiError(self._provider, response.status)
                        if attempt < max_retries:
                            await asyncio.sleep(2**attempt)
                            continue
            except asyncio.TimeoutError as e:
                _LOGGER.warning("Trafiklab API request timeout on attempt %d/%d", attempt, max_retries)
                last_error = ApiTimeoutError("Trafiklab: stop search timed out after 10s")
                last_error.__cause__ = e
                if attempt < max_retries:
                    await asyncio.sleep(2**attempt)
                    continue
            except ClientConnectorError as e:
                _LOGGER.warning("Trafiklab API connection error on attempt %d/%d: %s", attempt, max_retries, e)
                last_error = ApiConnectionError(f"Trafiklab: stop search connection failed ({e})")
                last_error.__cause__ = e
                if attempt < max_retries:
                    await asyncio.sleep(2**attempt)
                    continue

        raise last_error if last_error else ApiConnectionError("Trafiklab: stop search failed")

    def _parse_stopfinder_response(
        self, data: Dict[str, Any], search_type: str = "stop", search_term: str = ""
    ) -> List[Dict[str, Any]]:
        """Parse STOPFINDER API response."""
        results = []

        try:
            # Validate that data is a dictionary
            if not isinstance(data, dict):
                _LOGGER.error("Invalid API response: expected dict, got %s", type(data))
                return []

            locations = data.get("locations", [])

            # Validate that locations is a list
            if not isinstance(locations, list):
                _LOGGER.error("Invalid locations in API response: expected list, got %s", type(locations))
                return []

            _LOGGER.debug("STOPFINDER returned %d locations for '%s'", len(locations), search_term)

            # Extract potential city/place names from search term for filtering
            search_lower = search_term.lower()

            for location in locations:
                # Skip non-dict entries
                if not isinstance(location, dict):
                    _LOGGER.debug("Skipping non-dict location entry: %s", location)
                    continue
                # Get basic info with validation
                loc_type = location.get("type", "unknown")
                if not isinstance(loc_type, str):
                    loc_type = "unknown"

                # Debug log all locations and their types
                _LOGGER.debug(
                    "Location: name='%s', type='%s', parent='%s'",
                    location.get("name", "?"),
                    loc_type,
                    location.get("parent", {}).get("name", "?") if isinstance(location.get("parent"), dict) else "?",
                )

                name = location.get("name", "")
                if not isinstance(name, str):
                    _LOGGER.debug("Skipping location with invalid name: %s", location)
                    continue

                # Skip entries with empty names
                if not name.strip():
                    _LOGGER.debug("Skipping location with empty name")
                    continue

                # For VRR/KVV/HVV, the ID might be in different fields
                properties = location.get("properties", {})
                if not isinstance(properties, dict):
                    properties = {}

                ref = location.get("ref", {})
                if not isinstance(ref, dict):
                    ref = {}

                loc_id = (
                    location.get("id")
                    or location.get("stateless")
                    or properties.get("stopId")
                    or str(ref.get("id", ""))
                )

                # Validate that we have an ID
                if not loc_id:
                    _LOGGER.debug("Skipping location without valid ID: %s", name)
                    continue

                # Get place/city info with validation
                parent = location.get("parent", {})
                if not isinstance(parent, dict):
                    parent = {}
                place = parent.get("name", "")

                if not place:
                    # Try to extract from disassembledName
                    disassembled = location.get("disassembledName", "")
                    if isinstance(disassembled, str) and disassembled:
                        place = disassembled.split(",")[0] if "," in disassembled else ""

                # Filter based on search type
                if search_type == "location":
                    # For location search, prefer localities and places
                    if loc_type in ["locality", "place", "poi"]:
                        results.append(
                            {
                                "id": loc_id,
                                "name": name,
                                "type": loc_type,
                                "place": place,
                                "relevance": self._calculate_relevance(search_lower, name.lower(), place.lower()),
                            }
                        )
                elif search_type == "stop":
                    # For stop search, accept stops, stations, platforms, and any type
                    # Some APIs use different type names, so be permissive
                    if loc_type in ["stop", "station", "platform", "poi", "any", "unknown"]:
                        results.append(
                            {
                                "id": loc_id,
                                "name": name,
                                "type": loc_type,
                                "place": place,
                                "relevance": self._calculate_relevance(search_lower, name.lower(), place.lower()),
                            }
                        )
                    else:
                        _LOGGER.debug("Skipping location with type '%s': %s", loc_type, name)

            # Sort by relevance (higher is better)
            results.sort(key=lambda x: x.get("relevance", 0), reverse=True)

            # Remove relevance score before returning (not needed in UI)
            for result in results:
                result.pop("relevance", None)

            # Limit results to top 10
            results = results[:10]

        except Exception as e:
            _LOGGER.error("Error parsing stopfinder response: %s", e, exc_info=True)

        return results

    def _get_cache_key(self, provider: Optional[str], search_term: str, search_type: str = "stop") -> str:
        """Generate cache key for search request.

        Args:
            provider: Provider name (vrr, kvv, hvv)
            search_term: Search term
            search_type: Type of search (stop, location)

        Returns:
            Cache key string
        """
        # Normalize search term for consistent caching
        normalized_term = self._normalize_umlauts(search_term.lower().strip())
        return f"{provider or ''}:{search_type}:{normalized_term}"

    def _get_from_cache(self, cache_key: str) -> Optional[List[Dict[str, Any]]]:
        """Get cached search results if still valid.

        Args:
            cache_key: Cache key

        Returns:
            Cached results or None if expired/not found
        """
        if cache_key not in self._search_cache:
            return None

        cache_entry = self._search_cache[cache_key]
        cached_time = cache_entry.get("timestamp")
        cached_results = cache_entry.get("results")

        # Check if cache is still valid
        if cached_time and cached_results is not None:
            # Validate that cached results is a list
            if not isinstance(cached_results, list):
                _LOGGER.warning(
                    "Invalid cache entry: expected list, got %s. Removing from cache.", type(cached_results)
                )
                del self._search_cache[cache_key]
                return None

            age = (datetime.now() - cached_time).total_seconds()
            if age < self._cache_ttl:
                _LOGGER.debug("Cache hit for key: %s (age: %.1fs)", cache_key, age)
                return cached_results
            else:
                _LOGGER.debug("Cache expired for key: %s (age: %.1fs)", cache_key, age)
                # Remove expired entry
                del self._search_cache[cache_key]

        return None

    def _store_in_cache(self, cache_key: str, results: List[Dict[str, Any]]) -> None:
        """Store search results in cache.

        Args:
            cache_key: Cache key
            results: Search results to cache
        """
        self._search_cache[cache_key] = {
            "timestamp": datetime.now(),
            "results": results,
        }
        _LOGGER.debug("Stored %d results in cache for key: %s", len(results), cache_key)

        # Limit cache size (keep only last 20 searches)
        if len(self._search_cache) > 20:
            # Remove oldest entry
            oldest_key = min(self._search_cache.keys(), key=lambda k: self._search_cache[k]["timestamp"])
            del self._search_cache[oldest_key]
            _LOGGER.debug("Cache size limit reached, removed oldest entry: %s", oldest_key)

    def _normalize_umlauts(self, text: str) -> str:
        """Normalize German umlauts for better matching.

        Converts: ä→ae, ö→oe, ü→ue, ß→ss
        """
        replacements = {
            "ä": "ae",
            "ö": "oe",
            "ü": "ue",
            "ß": "ss",
            "Ä": "Ae",
            "Ö": "Oe",
            "Ü": "Ue",
        }
        for umlaut, replacement in replacements.items():
            text = text.replace(umlaut, replacement)
        return text

    def _fuzzy_match_ratio(self, str1: str, str2: str) -> float:
        """Calculate fuzzy match ratio between two strings.

        Uses SequenceMatcher to calculate similarity ratio (0.0 to 1.0).
        Higher values indicate better matches.

        Args:
            str1: First string to compare
            str2: Second string to compare

        Returns:
            Similarity ratio between 0.0 (no match) and 1.0 (perfect match)
        """
        # Convert to lowercase for case-insensitive matching
        str1_lower = str1.lower()
        str2_lower = str2.lower()

        # Use SequenceMatcher for similarity
        return SequenceMatcher(None, str1_lower, str2_lower).ratio()

    def _levenshtein_distance(self, str1: str, str2: str) -> int:
        """Calculate Levenshtein distance between two strings.

        The Levenshtein distance is the minimum number of single-character edits
        (insertions, deletions, or substitutions) required to change one string
        into the other.

        Args:
            str1: First string
            str2: Second string

        Returns:
            Edit distance as integer (0 = identical strings)
        """
        if len(str1) < len(str2):
            return self._levenshtein_distance(str2, str1)

        if len(str2) == 0:
            return len(str1)

        # Create array with distances
        previous_row: list[int] = list(range(len(str2) + 1))
        for i, c1 in enumerate(str1):
            current_row = [i + 1]
            for j, c2 in enumerate(str2):
                # Cost of insertions, deletions, or substitutions
                insertions = previous_row[j + 1] + 1
                deletions = current_row[j] + 1
                substitutions = previous_row[j] + (c1 != c2)
                current_row.append(min(insertions, deletions, substitutions))
            previous_row = current_row

        return previous_row[-1]

    def _calculate_relevance(self, search_term: str, name: str, place: str) -> int:
        """Calculate relevance score for a search result.

        Higher score = more relevant result. Includes fuzzy matching for typo tolerance.

        Args:
            search_term: User's search input
            name: Name of the location/stop
            place: City/place name

        Returns:
            Relevance score (higher = more relevant)
        """
        score = 0
        search_words = search_term.split()

        # Normalize umlauts for better matching
        search_term_norm = self._normalize_umlauts(search_term)
        name_norm = self._normalize_umlauts(name)
        place_norm = self._normalize_umlauts(place)
        search_words_norm = search_term_norm.split()

        # === Exact matching bonuses ===

        # Bonus if place name is in search term (with umlaut normalization)
        if place:
            # Check both original and normalized versions
            place_match = any(word in place for word in search_words)
            place_norm_match = any(word in place_norm for word in search_words_norm)
            if place_match or place_norm_match:
                score += 100
            # Check if place is a word in search
            if place in search_words or place_norm in search_words_norm:
                score += 200

        # Bonus for exact name match (both versions)
        if name == search_term or name_norm == search_term_norm:
            score += 300

        # Bonus for name starting with search term (both versions)
        if name.startswith(search_term) or name_norm.startswith(search_term_norm):
            score += 150

        # Bonus for each matching word in name
        name_words = name.split()
        name_words_norm = name_norm.split()
        for i, search_word in enumerate(search_words):
            if len(search_word) > 2:  # Only consider words longer than 2 chars
                search_word_norm = search_words_norm[i] if i < len(search_words_norm) else search_word
                for j, name_word in enumerate(name_words):
                    name_word_norm = name_words_norm[j] if j < len(name_words_norm) else name_word
                    # Check both original and normalized
                    if search_word in name_word or search_word_norm in name_word_norm:
                        score += 50

        # === Fuzzy matching bonuses ===

        # Fuzzy match on full strings (for typos)
        fuzzy_ratio = self._fuzzy_match_ratio(search_term_norm, name_norm)
        if fuzzy_ratio > 0.8:  # High similarity (e.g., "Dusseldorf" vs "Düsseldorf")
            score += int(fuzzy_ratio * 200)  # Up to +200 points
        elif fuzzy_ratio > 0.6:  # Medium similarity (e.g., minor typos)
            score += int(fuzzy_ratio * 100)  # Up to +100 points

        # Fuzzy match on individual words (better for multi-word searches)
        for search_word in search_words:
            if len(search_word) > 3:  # Only for meaningful words
                search_word_norm = self._normalize_umlauts(search_word.lower())
                best_word_match = 0.0

                # Find best matching word in name
                for name_word in name_words:
                    name_word_norm = self._normalize_umlauts(name_word.lower())
                    word_ratio = self._fuzzy_match_ratio(search_word_norm, name_word_norm)

                    if word_ratio > best_word_match:
                        best_word_match = word_ratio

                # Bonus for good word matches (typo tolerance)
                if best_word_match > 0.8:
                    score += int(best_word_match * 75)  # Up to +75 per word
                elif best_word_match > 0.7:
                    score += int(best_word_match * 40)  # Up to +40 per word

        # Levenshtein distance bonus for very similar strings (catches small typos)
        if len(search_term_norm) > 3 and len(name_norm) > 3:
            distance = self._levenshtein_distance(search_term_norm, name_norm)
            max_len = max(len(search_term_norm), len(name_norm))

            # If distance is small relative to string length, give bonus
            if distance <= 2 and max_len > 5:  # 1-2 character difference
                score += 120
            elif distance <= 3 and max_len > 8:  # 2-3 character difference
                score += 80

        # === Penalties ===

        # Penalty for very long place names (likely less specific)
        if place and len(place) > 20:
            score -= 10

        return score

    async def async_step_trip_search(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Handle trip stop search (used for both origin and destination)."""
        errors = {}
        status_placeholder: Dict[str, str] = {"status": ""}
        phase = self._trip_search_phase  # "origin" or "destination"

        if user_input is not None:
            search_term = user_input.get("stop_search", "").strip()
            if not search_term:
                errors["stop_search"] = "empty_search"
            else:
                try:
                    stops = await self._search_stops(search_term)
                except Exception as exc:  # noqa: BLE001 — mapped to a user-facing error below
                    self._forget_search(search_term)
                    errors["stop_search"] = self._search_error_key(exc, status_placeholder)
                else:
                    if not stops:
                        errors["stop_search"] = "no_results"
                    elif len(stops) == 1:
                        if phase == "origin":
                            self._trip_origin = stops[0]
                            self._trip_search_phase = "destination"
                            return await self.async_step_trip_search()
                        else:
                            self._trip_destination = stops[0]
                            return await self.async_step_trip_via()
                    else:
                        self._found_stops = stops
                        self._last_search_term = search_term
                        return await self.async_step_trip_select()

        if phase == "origin":
            title = "Starthaltestelle / Origin"
            desc = "Gib die Starthaltestelle ein.\nFormat: **Haltestelle, Ort**"
        else:
            origin_name = self._trip_origin.get("name", "") if self._trip_origin else ""
            title = "Zielhaltestelle / Destination"
            desc = f"Start: **{origin_name}**\nGib die Zielhaltestelle ein.\nFormat: **Haltestelle, Ort**"

        schema = vol.Schema({vol.Required("stop_search"): str})
        return self.async_show_form(
            step_id="trip_search",
            data_schema=schema,
            errors=errors,
            description_placeholders={"title": title, "desc": desc, **status_placeholder},
        )

    async def async_step_trip_select(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Select a stop for trip planning."""
        if user_input is not None:
            selected_id = user_input.get("stop")
            if selected_id == "__search_again__":
                self._found_stops = []
                if self._trip_search_phase == "via":
                    return await self.async_step_trip_via()
                return await self.async_step_trip_search()

            if selected_id:
                for stop in self._found_stops:
                    if isinstance(stop, dict) and stop.get("id") == selected_id:
                        if self._trip_search_phase == "origin":
                            self._trip_origin = stop
                            self._trip_search_phase = "destination"
                            self._found_stops = []
                            return await self.async_step_trip_search()
                        elif self._trip_search_phase == "via":
                            self._trip_via = stop
                            self._found_stops = []
                            return await self.async_step_trip_settings()
                        else:
                            self._trip_destination = stop
                            self._found_stops = []
                            return await self.async_step_trip_via()

            if self._trip_search_phase == "via":
                return await self.async_step_trip_via()
            return await self.async_step_trip_search()

        stops = self._found_stops
        if not isinstance(stops, list) or not stops:
            if self._trip_search_phase == "via":
                return await self.async_step_trip_via()
            return await self.async_step_trip_search()

        stop_options = {"__search_again__": "🔍 Neue Suche / New search..."}
        for stop in stops:
            if isinstance(stop, dict) and "id" in stop and "name" in stop:
                name = stop["name"]
                place = stop.get("place", "")
                if place and place not in name:
                    stop_options[stop["id"]] = f"{name}, {place}"
                else:
                    stop_options[stop["id"]] = name

        schema = vol.Schema({vol.Required("stop"): vol.In(stop_options)})
        search_term = getattr(self, "_last_search_term", "")
        phase_label = {"origin": "Start", "via": "Via"}.get(self._trip_search_phase, "Ziel")
        return self.async_show_form(
            step_id="trip_select",
            data_schema=schema,
            description_placeholders={"count": str(len(stops)), "search_term": search_term, "phase": phase_label},
        )

    async def async_step_trip_via(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Ask for an optional via stop and a minimum stay there (issue #110).

        Skipped for a provider that cannot route through a via stop, so nobody
        sets one up only to have it ignored.
        """
        can_via, can_dwell = via_support(self._provider)
        if not can_via:
            return await self.async_step_trip_settings()

        errors: Dict[str, str] = {}
        status_placeholder: Dict[str, str] = {"status": ""}
        if user_input is not None:
            search_term = str(user_input.get("via_search") or "").strip()
            dwell = int(user_input.get("via_dwell_minutes") or 0)
            if dwell and not search_term:
                errors["via_dwell_minutes"] = "via_dwell_needs_via"
            elif dwell and not can_dwell:
                errors["via_dwell_minutes"] = "via_dwell_not_supported"
            elif not search_term:
                self._trip_via = None
                self._trip_via_dwell = 0
                return await self.async_step_trip_settings()
            else:
                self._trip_via_dwell = dwell
                try:
                    stops = await self._search_stops(search_term)
                except Exception as exc:  # noqa: BLE001 — mapped to a user-facing error below
                    self._forget_search(search_term)
                    errors["via_search"] = self._search_error_key(exc, status_placeholder)
                else:
                    if not stops:
                        errors["via_search"] = "no_results"
                    elif len(stops) == 1:
                        self._trip_via = stops[0]
                        return await self.async_step_trip_settings()
                    else:
                        self._trip_search_phase = "via"
                        self._found_stops = stops
                        self._last_search_term = search_term
                        return await self.async_step_trip_select()

        schema = vol.Schema(
            {
                vol.Optional("via_search", default=""): str,
                vol.Optional("via_dwell_minutes", default=self._trip_via_dwell): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=720)
                ),
            }
        )
        return self.async_show_form(
            step_id="trip_via",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "origin": self._trip_origin.get("name", "") if self._trip_origin else "",
                "destination": self._trip_destination.get("name", "") if self._trip_destination else "",
                **status_placeholder,
            },
        )

    async def async_step_trip_settings(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Handle trip settings."""
        from .trip_sensor import (
            CONF_IS_TRIP,
            CONF_TRIP_DESTINATION,
            CONF_TRIP_DESTINATION_CITY,
            CONF_TRIP_ORIGIN,
            CONF_TRIP_ORIGIN_CITY,
            CONF_TRIP_PROVIDER,
            CONF_TRIP_VIA,
            CONF_TRIP_VIA_CITY,
            CONF_TRIP_VIA_DWELL,
            CONF_TRIP_VIA_ID,
        )

        schema = vol.Schema(
            {
                vol.Optional(CONF_SCAN_INTERVAL, default=120): vol.All(int, vol.Range(min=60, max=3600)),
                vol.Optional(CONF_ARRIVAL_TIME, default=""): str,
                vol.Optional(CONF_ARRIVAL_TIME_ENTITY): EntitySelector(
                    EntitySelectorConfig(domain=["input_datetime", "sensor"])
                ),
                vol.Optional(CONF_ARRIVAL_OFFSET, default=DEFAULT_ARRIVAL_OFFSET): vol.All(
                    int, vol.Range(min=0, max=120)
                ),
                # Dynamic trip (issue #119): both optional.
                vol.Optional(CONF_TRIP_DESTINATION_ENTITY): EntitySelector(
                    EntitySelectorConfig(domain=TRIP_DESTINATION_ENTITY_DOMAINS)
                ),
                vol.Optional(CONF_TRIP_ACTIVE_ENTITY): EntitySelector(
                    EntitySelectorConfig(domain=TRIP_ACTIVE_ENTITY_DOMAINS)
                ),
            }
        )

        if user_input is not None:
            arrival_time = user_input.get(CONF_ARRIVAL_TIME, "").strip()
            if arrival_time and not _is_valid_hhmm(arrival_time):
                return self.async_show_form(
                    step_id="trip_settings",
                    data_schema=schema,
                    errors={CONF_ARRIVAL_TIME: "invalid_arrival_time"},
                    description_placeholders={
                        "origin": self._trip_origin.get("name", "") if self._trip_origin else "",
                        "destination": self._trip_destination.get("name", "") if self._trip_destination else "",
                    },
                )

            origin = self._trip_origin or {}
            dest = self._trip_destination or {}

            data = {
                CONF_IS_TRIP: True,
                CONF_TRIP_PROVIDER: self._provider,
                CONF_TRIP_ORIGIN: origin.get("name", ""),
                CONF_TRIP_ORIGIN_CITY: origin.get("place", ""),
                "trip_origin_id": origin.get("id", ""),
                CONF_TRIP_DESTINATION: dest.get("name", ""),
                CONF_TRIP_DESTINATION_CITY: dest.get("place", ""),
                "trip_destination_id": dest.get("id", ""),
                CONF_SCAN_INTERVAL: user_input.get(CONF_SCAN_INTERVAL, 120),
            }
            via = self._trip_via or {}
            if via:
                data[CONF_TRIP_VIA] = via.get("name", "")
                data[CONF_TRIP_VIA_CITY] = via.get("place", "")
                data[CONF_TRIP_VIA_ID] = via.get("id", "")
                data[CONF_TRIP_VIA_DWELL] = self._trip_via_dwell
            if arrival_time:
                data[CONF_ARRIVAL_TIME] = arrival_time
            arrival_time_entity = user_input.get(CONF_ARRIVAL_TIME_ENTITY)
            if arrival_time_entity:
                data[CONF_ARRIVAL_TIME_ENTITY] = arrival_time_entity
                data[CONF_ARRIVAL_OFFSET] = user_input.get(CONF_ARRIVAL_OFFSET, DEFAULT_ARRIVAL_OFFSET)
            for key in (CONF_TRIP_DESTINATION_ENTITY, CONF_TRIP_ACTIVE_ENTITY):
                if user_input.get(key):
                    data[key] = user_input[key]

            # Persist API key for providers that require one
            if self._api_key:
                if self._provider in (PROVIDER_VBN_OTP, PROVIDER_VBN_TRIAS):
                    data[CONF_VBN_API_KEY] = self._api_key
                elif self._provider == PROVIDER_OTP_CUSTOM:
                    data[CONF_OTP_CUSTOM_API_KEY] = self._api_key
                    if self._otp_custom_url:
                        data[CONF_OTP_BASE_URL] = self._otp_custom_url

            if self._provider in GENERIC_API_KEY_PROVIDERS:
                if self._api_key:
                    data[CONF_API_KEY] = self._api_key
                if self._api_key_secondary and self._provider in SECONDARY_API_KEY_PROVIDERS:
                    data[CONF_API_KEY_SECONDARY] = self._api_key_secondary

            # Persist API key in Application Credentials store
            if self._provider:
                await self._async_store_credential(self._provider)

            # An unfiltered entry keeps the historical unique_id, so nothing that
            # already exists is renamed. A trip with a target arrival gets a
            # stable suffix derived from that config — this is what allows the
            # same route to be added twice with a different arrival time (e.g.
            # one entry per child) and still aborts as already_configured when
            # the arrival config is identical too.
            unique_id = f"{self._provider}_trip_{origin.get('id', '')}_{dest.get('id', '')}"
            # A via stop and its stay make a different trip, so the same route
            # can be set up direct and via a stop side by side (issue #110).
            # A dynamic destination/active entity makes it a different trip too (#119).
            suffix = "_".join(
                p
                for p in (
                    trip_via_discriminator(data),
                    trip_arrival_discriminator(data),
                    trip_dynamic_discriminator(data),
                )
                if p
            )
            if suffix:
                unique_id = f"{unique_id}_{suffix}"
                data[CONF_ENTRY_SUFFIX] = suffix

            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()

            title = f"{_provider_short_name(self._provider)} {origin.get('name', '')} → {dest.get('name', '')}"
            if via:
                title = f"{title} via {via.get('name', '')}"
                if self._trip_via_dwell:
                    title = f"{title} ({self._trip_via_dwell} min)"
            label = ", ".join(p for p in (trip_dynamic_label(data), trip_arrival_label(data)) if p)
            if label:
                title = f"{title} ({label})"
                data[CONF_ENTRY_LABEL] = label

            self._found_stops = []
            return self.async_create_entry(title=title, data=data)

        origin_name = self._trip_origin.get("name", "") if self._trip_origin else ""
        dest_name = self._trip_destination.get("name", "") if self._trip_destination else ""

        return self.async_show_form(
            step_id="trip_settings",
            data_schema=schema,
            description_placeholders={"origin": origin_name, "destination": dest_name},
        )

    async def async_step_multi_stop(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Configure a multi-stop sensor by selecting existing entities."""
        from .multi_stop import CONF_IS_MULTI_STOP, CONF_MULTI_STOP_NAME, CONF_SOURCE_ENTITIES

        if user_input is not None:
            name = user_input.get("name", "Multi-Stop")
            entities_str = user_input.get("entities", "")
            entities = [e.strip() for e in entities_str.split(",") if e.strip()]

            if len(entities) < 2:
                return self.async_show_form(
                    step_id="multi_stop",
                    data_schema=vol.Schema(
                        {
                            vol.Required("name", default=name): str,
                            vol.Required("entities", default=entities_str): str,
                        }
                    ),
                    errors={"entities": "min_two_entities"},
                )

            data = {
                CONF_IS_MULTI_STOP: True,
                CONF_MULTI_STOP_NAME: name,
                CONF_SOURCE_ENTITIES: entities,
            }

            unique_id = f"multi_stop_{'_'.join(sorted(entities))}"
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()

            return self.async_create_entry(title=f"Multi-Stop: {name}", data=data)

        # Get existing departure sensors for hint
        existing = [
            eid
            for eid in self.hass.states.async_entity_ids("sensor")
            if self.hass.states.get(eid) and self.hass.states.get(eid).attributes.get("departures") is not None
        ]
        hint = ", ".join(existing[:3]) if existing else "sensor.vrr_..."

        schema = vol.Schema(
            {
                vol.Required("name"): str,
                vol.Required("entities"): str,
            }
        )

        return self.async_show_form(
            step_id="multi_stop",
            data_schema=schema,
            description_placeholders={"hint": hint},
        )

    async def async_step_reconfigure(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Handle reconfiguration — let the user change the monitored stop."""
        self._reconfiguring = True
        self._reconfigure_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if self._reconfigure_entry:
            self._provider = self._reconfigure_entry.data.get(CONF_PROVIDER)
        return await self.async_step_stop_search(user_input)

    async def async_step_reauth(self, entry_data: dict) -> FlowResult:
        """Handle re-authentication when an API key expires or is rotated."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        self._provider = entry_data.get(CONF_PROVIDER) or entry_data.get("trip_provider")
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Show re-authentication form and update credentials on submit."""
        errors: Dict[str, str] = {}
        entry = self._reauth_entry

        if user_input is not None:
            new_data = dict(entry.data)

            if self._provider in SECONDARY_API_KEY_PROVIDERS:
                api_key = user_input.get(CONF_API_KEY, "").strip()
                secondary = user_input.get(CONF_API_KEY_SECONDARY, "").strip()
                if not api_key and not secondary:
                    errors["base"] = "api_key_required"
                else:
                    new_data[CONF_API_KEY] = api_key
                    new_data[CONF_API_KEY_SECONDARY] = secondary
                    self._api_key = api_key or None
                    self._api_key_secondary = secondary or None
            elif self._provider in GENERIC_API_KEY_PROVIDERS:
                api_key = user_input.get(CONF_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_API_KEY] = "api_key_required"
                else:
                    new_data[CONF_API_KEY] = api_key
                    self._api_key = api_key
            elif self._provider == PROVIDER_TRAFIKLAB_SE:
                api_key = user_input.get(CONF_TRAFIKLAB_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_TRAFIKLAB_API_KEY] = "trafiklab_api_key_required"
                else:
                    new_data[CONF_TRAFIKLAB_API_KEY] = api_key
                    self._api_key = api_key
            elif self._provider == PROVIDER_RMV:
                api_key = user_input.get(CONF_RMV_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_RMV_API_KEY] = "rmv_api_key_required"
                else:
                    new_data[CONF_RMV_API_KEY] = api_key
                    self._api_key = api_key
            elif self._provider in (PROVIDER_VBN_OTP, PROVIDER_VBN_TRIAS):
                api_key = user_input.get(CONF_VBN_API_KEY, "").strip()
                if not api_key:
                    errors[CONF_VBN_API_KEY] = "vbn_api_key_required"
                else:
                    new_data[CONF_VBN_API_KEY] = api_key
                    self._api_key = api_key
            elif self._provider == PROVIDER_NTA_IE:
                api_key = user_input.get(CONF_NTA_API_KEY, "").strip()
                secondary = user_input.get(CONF_NTA_API_KEY_SECONDARY, "").strip()
                if not api_key:
                    errors[CONF_NTA_API_KEY] = "nta_api_key_required"
                else:
                    new_data[CONF_NTA_API_KEY] = api_key
                    if secondary:
                        new_data[CONF_NTA_API_KEY_SECONDARY] = secondary
                    self._api_key = api_key
                    self._api_key_secondary = secondary or None
            elif self._provider == PROVIDER_OTP_CUSTOM:
                api_key = user_input.get(CONF_OTP_CUSTOM_API_KEY, "").strip()
                base_url = user_input.get(CONF_OTP_BASE_URL, "").strip()
                if base_url:
                    new_data[CONF_OTP_BASE_URL] = base_url
                if api_key:
                    new_data[CONF_OTP_CUSTOM_API_KEY] = api_key
                self._api_key = api_key or None

            if not errors:
                if self._api_key:
                    await self._async_store_credential(self._provider)
                return self.async_update_reload_and_abort(
                    entry,
                    data=new_data,
                    reason="reauth_successful",
                )

        # Build provider-specific schema pre-filled with current key
        if self._provider in SECONDARY_API_KEY_PROVIDERS:
            schema = vol.Schema(
                {
                    vol.Optional(CONF_API_KEY, description={"suggested_value": entry.data.get(CONF_API_KEY, "")}): str,
                    vol.Optional(
                        CONF_API_KEY_SECONDARY,
                        description={"suggested_value": entry.data.get(CONF_API_KEY_SECONDARY, "")},
                    ): str,
                }
            )
            description = GENERIC_API_KEY_PROVIDERS[self._provider]
        elif self._provider in GENERIC_API_KEY_PROVIDERS:
            schema = vol.Schema({vol.Required(CONF_API_KEY, default=entry.data.get(CONF_API_KEY, "")): str})
            description = GENERIC_API_KEY_PROVIDERS[self._provider]
        elif self._provider == PROVIDER_TRAFIKLAB_SE:
            schema = vol.Schema(
                {vol.Required(CONF_TRAFIKLAB_API_KEY, default=entry.data.get(CONF_TRAFIKLAB_API_KEY, "")): str}
            )
            description = "Trafiklab API key expired or invalid. Get a new one at trafiklab.se."
        elif self._provider == PROVIDER_RMV:
            schema = vol.Schema({vol.Required(CONF_RMV_API_KEY, default=entry.data.get(CONF_RMV_API_KEY, "")): str})
            description = "RMV API key expired or invalid. Request a new one at opendata.rmv.de."
        elif self._provider in (PROVIDER_VBN_OTP, PROVIDER_VBN_TRIAS):
            schema = vol.Schema({vol.Required(CONF_VBN_API_KEY, default=entry.data.get(CONF_VBN_API_KEY, "")): str})
            description = "VBN API key expired or invalid. Request a new key at api@vbn.de."
        elif self._provider == PROVIDER_NTA_IE:
            schema = vol.Schema(
                {
                    vol.Required(CONF_NTA_API_KEY, default=entry.data.get(CONF_NTA_API_KEY, "")): str,
                    vol.Optional(
                        CONF_NTA_API_KEY_SECONDARY, default=entry.data.get(CONF_NTA_API_KEY_SECONDARY, "")
                    ): str,
                }
            )
            description = "NTA API key expired or invalid. Get new keys at developer.nationaltransport.ie."
        elif self._provider == PROVIDER_OTP_CUSTOM:
            schema = vol.Schema(
                {
                    vol.Required(CONF_OTP_BASE_URL, default=entry.data.get(CONF_OTP_BASE_URL, "")): str,
                    vol.Optional(CONF_OTP_CUSTOM_API_KEY, default=entry.data.get(CONF_OTP_CUSTOM_API_KEY, "")): str,
                }
            )
            description = "OTP2 server URL or API key changed. Enter the new values."
        else:
            return self.async_abort(reason="no_reauth_needed")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={"info": description},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Get the options flow for this handler."""
        return OpenPublicTransportOptionsFlowHandler(config_entry)


class OpenPublicTransportOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle VRR options."""

    def __init__(self, config_entry=None):
        """Initialize options flow.

        Note: In Home Assistant 2025.12+, config_entry is a read-only property
        set automatically by the framework. For older versions, we need to
        set it manually.
        """
        # Try to set config_entry for older HA versions (pre-2025.12)
        # In newer versions this will be ignored as it's a read-only property
        try:
            self.config_entry = config_entry
        except AttributeError:
            # HA 2025.12+ - config_entry is set automatically by the framework
            pass

    async def async_step_init(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Manage the options."""
        from .trip_sensor import CONF_IS_TRIP

        if self.config_entry.data.get(CONF_IS_TRIP):
            return await self._async_step_trip_options(user_input)

        if user_input is not None:
            return self.async_create_entry(title="", data=_with_cleared_text_fields(user_input))

        # Get current values from options or fall back to data
        current_departures = self.config_entry.options.get(
            CONF_DEPARTURES, self.config_entry.data.get(CONF_DEPARTURES, DEFAULT_DEPARTURES)
        )
        current_scan_interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL,
            self.config_entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
        current_transport_types = self.config_entry.options.get(
            CONF_TRANSPORTATION_TYPES,
            self.config_entry.data.get(CONF_TRANSPORTATION_TYPES, list(TRANSPORTATION_TYPES.keys())),
        )
        current_use_logo = self.config_entry.options.get(
            CONF_USE_PROVIDER_LOGO,
            self.config_entry.data.get(CONF_USE_PROVIDER_LOGO, False),
        )
        current_delay_threshold = self.config_entry.options.get(
            CONF_DELAY_THRESHOLD,
            self.config_entry.data.get(CONF_DELAY_THRESHOLD, DEFAULT_DELAY_THRESHOLD),
        )
        current_line_filter = self.config_entry.options.get(
            CONF_LINE_FILTER,
            self.config_entry.data.get(CONF_LINE_FILTER, ""),
        )
        current_destination_filter = self.config_entry.options.get(
            CONF_DESTINATION_FILTER,
            self.config_entry.data.get(CONF_DESTINATION_FILTER, ""),
        )
        current_platform_filter = self.config_entry.options.get(
            CONF_PLATFORM_FILTER,
            self.config_entry.data.get(CONF_PLATFORM_FILTER, ""),
        )
        current_walking_time = self.config_entry.options.get(
            CONF_WALKING_TIME,
            self.config_entry.data.get(CONF_WALKING_TIME, 0),
        )

        schema = vol.Schema(
            {
                vol.Optional(CONF_DEPARTURES, default=current_departures): vol.All(int, vol.Range(min=1, max=20)),
                vol.Optional(CONF_SCAN_INTERVAL, default=current_scan_interval): vol.All(
                    int, vol.Range(min=30, max=3600)
                ),
                vol.Optional(CONF_TRANSPORTATION_TYPES, default=current_transport_types): cv.multi_select(
                    TRANSPORTATION_TYPES
                ),
                vol.Optional(CONF_USE_PROVIDER_LOGO, default=current_use_logo): bool,
                vol.Optional(CONF_DELAY_THRESHOLD, default=current_delay_threshold): vol.All(
                    int, vol.Range(min=1, max=30)
                ),
                _text_field(CONF_LINE_FILTER, current_line_filter): str,
                _text_field(CONF_DESTINATION_FILTER, current_destination_filter): str,
                _text_field(CONF_PLATFORM_FILTER, current_platform_filter): str,
                _text_field(
                    CONF_FAVORITE_LINES,
                    self.config_entry.options.get(
                        CONF_FAVORITE_LINES, self.config_entry.data.get(CONF_FAVORITE_LINES, "")
                    ),
                ): str,
                vol.Optional(CONF_WALKING_TIME, default=current_walking_time): vol.All(int, vol.Range(min=0, max=30)),
            }
        )

        return self.async_show_form(step_id="init", data_schema=schema)

    async def _async_step_trip_options(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Options for a trip-planning entry: scan interval, walking time, filters, arrival time.

        A trip entry has no departures/logo/platform settings — those belong to
        departure-monitor entries — so it gets its own, shorter form. The line
        filter and transport types do apply to trips (issue #87).
        """
        current_scan_interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL,
            self.config_entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
        current_walking_time = self.config_entry.options.get(
            CONF_WALKING_TIME,
            self.config_entry.data.get(CONF_WALKING_TIME, DEFAULT_WALKING_TIME),
        )
        current_arrival_time = self.config_entry.options.get(
            CONF_ARRIVAL_TIME,
            self.config_entry.data.get(CONF_ARRIVAL_TIME, ""),
        )
        current_arrival_time_entity = self.config_entry.options.get(
            CONF_ARRIVAL_TIME_ENTITY,
            self.config_entry.data.get(CONF_ARRIVAL_TIME_ENTITY),
        )
        current_arrival_offset = self.config_entry.options.get(
            CONF_ARRIVAL_OFFSET,
            self.config_entry.data.get(CONF_ARRIVAL_OFFSET, DEFAULT_ARRIVAL_OFFSET),
        )
        current_transport_types = self.config_entry.options.get(
            CONF_TRANSPORTATION_TYPES,
            self.config_entry.data.get(CONF_TRANSPORTATION_TYPES, list(TRANSPORTATION_TYPES.keys())),
        )
        current_line_filter = self.config_entry.options.get(
            CONF_LINE_FILTER, self.config_entry.data.get(CONF_LINE_FILTER, "")
        )
        current_destination_entity = self.config_entry.options.get(
            CONF_TRIP_DESTINATION_ENTITY, self.config_entry.data.get(CONF_TRIP_DESTINATION_ENTITY)
        )
        current_active_entity = self.config_entry.options.get(
            CONF_TRIP_ACTIVE_ENTITY, self.config_entry.data.get(CONF_TRIP_ACTIVE_ENTITY)
        )

        schema = vol.Schema(
            {
                vol.Optional(CONF_SCAN_INTERVAL, default=current_scan_interval): vol.All(
                    int, vol.Range(min=30, max=3600)
                ),
                vol.Optional(CONF_WALKING_TIME, default=current_walking_time): vol.All(int, vol.Range(min=0, max=30)),
                vol.Optional(CONF_TRANSPORTATION_TYPES, default=current_transport_types): cv.multi_select(
                    TRANSPORTATION_TYPES
                ),
                _text_field(CONF_LINE_FILTER, current_line_filter): str,
                # Suggested, not default: an emptied field must clear the setting (issue #98)
                _text_field(CONF_ARRIVAL_TIME, current_arrival_time): str,
                vol.Optional(
                    CONF_ARRIVAL_TIME_ENTITY, description={"suggested_value": current_arrival_time_entity}
                ): EntitySelector(EntitySelectorConfig(domain=["input_datetime", "sensor"])),
                vol.Optional(CONF_ARRIVAL_OFFSET, default=current_arrival_offset): vol.All(
                    int, vol.Range(min=0, max=120)
                ),
                vol.Optional(
                    CONF_TRIP_DESTINATION_ENTITY, description={"suggested_value": current_destination_entity}
                ): EntitySelector(EntitySelectorConfig(domain=TRIP_DESTINATION_ENTITY_DOMAINS)),
                vol.Optional(
                    CONF_TRIP_ACTIVE_ENTITY, description={"suggested_value": current_active_entity}
                ): EntitySelector(EntitySelectorConfig(domain=TRIP_ACTIVE_ENTITY_DOMAINS)),
            }
        )

        if user_input is not None:
            arrival_time = user_input.get(CONF_ARRIVAL_TIME, "").strip()
            if arrival_time and not _is_valid_hhmm(arrival_time):
                return self.async_show_form(
                    step_id="init",
                    data_schema=schema,
                    errors={CONF_ARRIVAL_TIME: "invalid_arrival_time"},
                )
            # An emptied selector is simply missing from user_input; "" clears it.
            data = {
                CONF_LINE_FILTER: "",
                CONF_ARRIVAL_TIME_ENTITY: "",
                CONF_TRIP_DESTINATION_ENTITY: "",
                CONF_TRIP_ACTIVE_ENTITY: "",
                **user_input,
            }
            data[CONF_ARRIVAL_TIME] = arrival_time
            return self.async_create_entry(title="", data=data)

        return self.async_show_form(step_id="init", data_schema=schema)
