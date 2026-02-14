"""Sensor entities for Eufy Clean integration.

Provides sensors for cleaning statistics, consumable wear, and error reporting.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfArea, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, EUFY_CLEAN_DEVICES, ERROR_CODES
from .coordinator import EufyCleanDataCoordinator

_LOGGER = logging.getLogger(__name__)

# Consumable max hours (approximate, based on typical Eufy recommendations)
CONSUMABLE_MAX_HOURS = {
    "side_brush": 200,
    "rolling_brush": 300,
    "filter_mesh": 200,
    "mop": 100,
    "dustbag": 60,
    "scrape": 200,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Eufy Clean sensor entities from a config entry."""
    coordinators: dict[str, EufyCleanDataCoordinator] = hass.data[DOMAIN][entry.entry_id]

    entities: list[SensorEntity] = []
    for device_id, coordinator in coordinators.items():
        # Battery sensor (replaces deprecated VacuumEntityFeature.BATTERY)
        entities.append(EufyCleanBatterySensor(coordinator, entry))

        # Cleaning statistics sensors
        entities.append(
            EufyCleanStatSensor(
                coordinator,
                entry,
                key="cleaning_area",
                name="Cleaning Area",
                icon="mdi:texture-box",
                unit=UnitOfArea.SQUARE_METERS,
                state_class=SensorStateClass.TOTAL_INCREASING,
            )
        )
        entities.append(
            EufyCleanStatSensor(
                coordinator,
                entry,
                key="cleaning_time",
                name="Cleaning Time",
                icon="mdi:timer-outline",
                unit=UnitOfTime.MINUTES,
                state_class=SensorStateClass.TOTAL_INCREASING,
                device_class=SensorDeviceClass.DURATION,
            )
        )
        entities.append(
            EufyCleanStatSensor(
                coordinator,
                entry,
                key="cleaning_count",
                name="Cleaning Count",
                icon="mdi:counter",
                unit=None,
                state_class=SensorStateClass.TOTAL_INCREASING,
            )
        )

        # Error sensor
        entities.append(EufyCleanErrorSensor(coordinator, entry))

        # Consumable sensors
        for consumable_key, max_hours in CONSUMABLE_MAX_HOURS.items():
            friendly_name = consumable_key.replace("_", " ").title()
            entities.append(
                EufyCleanConsumableSensor(
                    coordinator,
                    entry,
                    consumable_key=consumable_key,
                    name=f"{friendly_name} Life",
                    max_hours=max_hours,
                )
            )

        # Connection type sensor
        entities.append(EufyCleanConnectionSensor(coordinator, entry))

    async_add_entities(entities)


class EufyCleanBaseSensor(SensorEntity):
    """Base sensor for Eufy Clean devices."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EufyCleanDataCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the base sensor."""
        self.coordinator = coordinator
        self._entry = entry

        device_info = coordinator.device_info
        self._device_id = device_info.get("device_id", "")
        self._device_model = device_info.get("device_model", "")
        self._device_name = device_info.get("device_name", "Eufy Vacuum")

        model_name = EUFY_CLEAN_DEVICES.get(
            self._device_model, f"Eufy Vacuum ({self._device_model})"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=self._device_name,
            manufacturer="Eufy",
            model=model_name,
            model_id=self._device_model,
        )

    async def async_added_to_hass(self) -> None:
        """Register for coordinator updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_listener(self._handle_coordinator_update)
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()


class EufyCleanStatSensor(EufyCleanBaseSensor):
    """Sensor for cleaning statistics (area, time)."""

    def __init__(
        self,
        coordinator: EufyCleanDataCoordinator,
        entry: ConfigEntry,
        key: str,
        name: str,
        icon: str,
        unit: str,
        state_class: SensorStateClass,
        device_class: SensorDeviceClass | None = None,
    ) -> None:
        """Initialize the stat sensor."""
        super().__init__(coordinator, entry)
        self._key = key
        self._attr_name = name
        self._attr_icon = icon
        self._attr_native_unit_of_measurement = unit
        self._attr_state_class = state_class
        if device_class:
            self._attr_device_class = device_class
        self._attr_unique_id = f"{DOMAIN}_{self._device_id}_{key}"

    @property
    def native_value(self) -> int | None:
        """Return the sensor value."""
        if self._key == "cleaning_area":
            return self.coordinator.cleaning_area
        if self._key == "cleaning_time":
            return self.coordinator.cleaning_time
        if self._key == "cleaning_count":
            return self.coordinator.cleaning_count
        return None


class EufyCleanErrorSensor(EufyCleanBaseSensor):
    """Sensor for the current error code."""

    def __init__(
        self,
        coordinator: EufyCleanDataCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the error sensor."""
        super().__init__(coordinator, entry)
        self._attr_name = "Error"
        self._attr_icon = "mdi:alert-circle-outline"
        self._attr_unique_id = f"{DOMAIN}_{self._device_id}_error"

    @property
    def native_value(self) -> str:
        """Return the error description or 'None'."""
        code = self.coordinator.error_code
        if code and code != 0:
            return ERROR_CODES.get(code, f"Unknown error ({code})")
        return "No error"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra attributes with the raw error code."""
        return {"error_code": self.coordinator.error_code}


class EufyCleanConsumableSensor(EufyCleanBaseSensor):
    """Sensor for consumable wear (side brush, filter, etc.)."""

    def __init__(
        self,
        coordinator: EufyCleanDataCoordinator,
        entry: ConfigEntry,
        consumable_key: str,
        name: str,
        max_hours: int,
    ) -> None:
        """Initialize the consumable sensor."""
        super().__init__(coordinator, entry)
        self._consumable_key = consumable_key
        self._max_hours = max_hours
        self._attr_name = name
        self._attr_icon = "mdi:progress-wrench"
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_unique_id = f"{DOMAIN}_{self._device_id}_{consumable_key}"

    @property
    def native_value(self) -> int | None:
        """Return the remaining consumable life as a percentage."""
        used_hours = self.coordinator.consumables.get(self._consumable_key)
        if used_hours is None:
            return None

        remaining_pct = max(
            0, int(100 * (1 - used_hours / self._max_hours))
        )
        return remaining_pct

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra attributes with raw hour values."""
        used = self.coordinator.consumables.get(self._consumable_key)
        return {
            "used_hours": used,
            "max_hours": self._max_hours,
        }


class EufyCleanBatterySensor(EufyCleanBaseSensor):
    """Battery level sensor (replaces deprecated VacuumEntityFeature.BATTERY)."""

    def __init__(
        self,
        coordinator: EufyCleanDataCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the battery sensor."""
        super().__init__(coordinator, entry)
        self._attr_name = "Battery"
        self._attr_device_class = SensorDeviceClass.BATTERY
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_unique_id = f"{DOMAIN}_{self._device_id}_battery"

    @property
    def native_value(self) -> int | None:
        """Return the battery level."""
        return self.coordinator.battery_level


class EufyCleanConnectionSensor(EufyCleanBaseSensor):
    """Sensor showing the current connection method."""

    def __init__(
        self,
        coordinator: EufyCleanDataCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the connection sensor."""
        super().__init__(coordinator, entry)
        self._attr_name = "Connection Type"
        self._attr_icon = "mdi:connection"
        self._attr_unique_id = f"{DOMAIN}_{self._device_id}_connection"

    @property
    def native_value(self) -> str:
        """Return the current connection method."""
        return self.coordinator.connection_type
