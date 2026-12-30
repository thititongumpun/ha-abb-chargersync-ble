"""The charging current limit."""
from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity
from homeassistant.const import UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ChargerConfigEntry
from .entity import ChargerEntity
from .protocol import MAX_AMPS, MIN_AMPS


async def async_setup_entry(hass: HomeAssistant, entry: ChargerConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([CurrentLimit(entry.runtime_data, "limit")])


class CurrentLimit(ChargerEntity, NumberEntity):
    _attr_device_class = NumberDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_native_min_value = MIN_AMPS
    _attr_native_step = 1

    @property
    def native_max_value(self) -> float:
        return min(MAX_AMPS, self.coordinator.data.get("max_current") or MAX_AMPS)

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.get("limit")

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_limit(int(value))
