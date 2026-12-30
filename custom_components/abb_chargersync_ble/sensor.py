"""Sensors. Live session values exist only while a car is charging; the history sensors come from the stored log."""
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
    SensorEntityDescription(key="total_energy", device_class=SensorDeviceClass.ENERGY,
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR),
    # No state class on the three below: they are sums over the stored log, not meters.
    SensorEntityDescription(key="last_session_energy", device_class=SensorDeviceClass.ENERGY,
                            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR),
    SensorEntityDescription(key="month_energy", device_class=SensorDeviceClass.ENERGY,
                            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR),
    SensorEntityDescription(key="last_month_energy", device_class=SensorDeviceClass.ENERGY,
                            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR),
    # Energy times the price in the options; unknown without a price. The unit is Home Assistant's currency.
    SensorEntityDescription(key="last_session_cost", device_class=SensorDeviceClass.MONETARY,
                            suggested_display_precision=2),
    SensorEntityDescription(key="month_cost", device_class=SensorDeviceClass.MONETARY, suggested_display_precision=2),
    SensorEntityDescription(key="last_month_cost", device_class=SensorDeviceClass.MONETARY,
                            suggested_display_precision=2),
)
# Lists for dashboards, kept short in sessions.py so the recorder accepts them.
ATTRIBUTES = {"last_session_energy": ("last_session_end", "last_session_duration", "sessions"),
              "month_energy": ("month_sessions", "monthly")}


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

    @property
    def native_unit_of_measurement(self) -> str | None:
        if self.entity_description.device_class is SensorDeviceClass.MONETARY:
            return self.hass.config.currency  # read each time: the owner can change it in the settings
        return super().native_unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict | None:
        return {key: self.coordinator.data.get(key) for key in ATTRIBUTES.get(self._key, ())} or None
