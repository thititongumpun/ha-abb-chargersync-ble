"""ABB ChargerSync wallchargers over Bluetooth."""
from __future__ import annotations

from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .const import DOMAIN
from .coordinator import ChargerCoordinator, session_store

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
    # Out of range at start-up raises ConfigEntryNotReady, and Home Assistant retries by itself.
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ChargerConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ChargerConfigEntry) -> None:
    await session_store(hass, entry).async_remove()
