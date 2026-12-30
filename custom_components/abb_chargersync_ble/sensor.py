"""Sensors. Session values exist only while a car is charging."""
from __future__ import annotations

from homeassistant.components.sensor import (SensorDeviceClass, SensorEntity, SensorEntityDescription,
                                             SensorStateClass)
from homeassistant.const import (EntityCategory, UnitOfElectricCurrent, UnitOfElectricPotential, UnitOfEnergy,
                                 UnitOfPower, UnitOfTime)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ChargerConfigEntry
from .entity import ChargerEntity
from .protocol import STATES

MEASUREMENT = SensorStateClass.MEASUREMENT
SENSORS = (
    SensorEntityDescription(key="state", device_class=SensorDeviceClass.ENUM, options=list(STATES.values())),
    SensorEntityDescription(key="max_current", device_class=SensorDeviceClass.CURRENT,
                            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
                            entity_category=EntityCategory.DIAGNOSTIC),
    SensorEntityDescription(key="voltage", device_class=SensorDeviceClass.VOLTAGE, state_class=MEASUREMENT,
                            native_unit_of_measurement=UnitOfElectricPotential.VOLT),
    SensorEntityDescription(key="current", device_class=SensorDeviceClass.CURRENT, state_class=MEASUREMENT,
                            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE),
    SensorEntityDescription(key="power", device_class=SensorDeviceClass.POWER, state_class=MEASUREMENT,
                            native_unit_of_measurement=UnitOfPower.WATT),
    SensorEntityDescription(key="energy", device_class=SensorDeviceClass.ENERGY,
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR),
    SensorEntityDescription(key="duration", device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.SECONDS),
)


async def async_setup_entry(hass: HomeAssistant, entry: ChargerConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities(ChargerSensor(entry.runtime_data, description) for description in SENSORS)


class ChargerSensor(ChargerEntity, SensorEntity):
    def __init__(self, coordinator, description: SensorEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.coordinator.data.get(self._key)
