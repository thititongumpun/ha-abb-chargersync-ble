"""ABB ChargerSync wallchargers over Bluetooth."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import ChargerCoordinator, session_store

PLATFORMS = [Platform.NUMBER, Platform.SENSOR]

type ChargerConfigEntry = ConfigEntry[ChargerCoordinator]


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
