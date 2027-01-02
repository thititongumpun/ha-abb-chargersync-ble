"""Shared entity base."""
from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_DEVICE_NUMBER, DOMAIN
from .coordinator import ChargerCoordinator


class ChargerEntity(CoordinatorEntity[ChargerCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: ChargerCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        number = entry.data[CONF_DEVICE_NUMBER]
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{number}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, number)},
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name=entry.title,
            manufacturer="ABB",
            serial_number=number,
            # Nothing is read when the charger was out of reach at start-up: then keep what the registry knows.
            **({"model": coordinator.data.get("model"), "sw_version": coordinator.data.get("firmware")}
               if coordinator.last_update_success else {}),
        )

    @property
    def available(self) -> bool:
        """What comes from the stored log is shown without the charger; everything else needs a reading."""
        return self._key in self.coordinator.history or super().available
