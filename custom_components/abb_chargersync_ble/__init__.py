"""ABB ChargerSync wallchargers over Bluetooth."""
from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .const import DOMAIN
from .coordinator import LOOK_AGAIN, ChargerCoordinator, OutOfReach, session_store

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.NUMBER, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type ChargerConfigEntry = ConfigEntry[ChargerCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the dashboard card and load it in the frontend, so `custom:abb-charger-card` works without set-up."""
    await hass.http.async_register_static_paths([StaticPathConfig(
        url_path=f"/{DOMAIN}", path=str(Path(__file__).parent / "www"), cache_headers=False)])
    if "frontend" in hass.config.components:  # absent only in a Home Assistant without a user interface
        version = (await async_get_integration(hass, DOMAIN)).version
        add_extra_js_url(hass, f"/{DOMAIN}/abb-charger-card.js?v={version}")  # a new version reloads the card
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ChargerConfigEntry) -> bool:
    coordinator = ChargerCoordinator(hass, entry)
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        # A charger that is switched off or out of reach does not stop the set-up: Home Assistant would soon retry
        # only every ten minutes. Loaded, the coordinator looks for it much more often. Everything else (a reading
        # that fails, a stored log that cannot be read) keeps Home Assistant's retry, and so does an entry with
        # polling switched off, where nothing would look again.
        if not isinstance(coordinator.last_exception, OutOfReach) or entry.pref_disable_polling:
            raise
        _LOGGER.warning("The charger is not in Bluetooth range. Status, limit and live values are unavailable "
                        "until it is seen again; looking every %d seconds", LOOK_AGAIN.total_seconds())
    entry.runtime_data = coordinator
    entry.async_on_unload(async_track_time_change(hass, coordinator.async_new_day, hour=0, minute=0, second=0))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ChargerConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ChargerConfigEntry) -> None:
    await session_store(hass, entry).async_remove()
