"""Vacuum entity for Eufy Clean integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.vacuum import (
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    EUFY_CLEAN_DEVICES,
    FAN_SPEEDS,
    NOVEL_FAN_SPEED_TO_INDEX,
)
from .coordinator import EufyCleanDataCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Eufy Clean vacuum entities from a config entry."""
    coordinators: dict[str, EufyCleanDataCoordinator] = hass.data[DOMAIN][entry.entry_id]

    entities = []
    for device_id, coordinator in coordinators.items():
        entities.append(EufyCleanVacuumEntity(coordinator, entry))

    async_add_entities(entities)


class EufyCleanVacuumEntity(StateVacuumEntity):
    """Representation of a Eufy Clean vacuum."""

    _attr_has_entity_name = True
    _attr_name = None  # Use device name
    _attr_supported_features = (
        VacuumEntityFeature.START
        | VacuumEntityFeature.STOP
        | VacuumEntityFeature.PAUSE
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.FAN_SPEED
        | VacuumEntityFeature.STATE
        | VacuumEntityFeature.LOCATE
    )
    _attr_fan_speed_list = FAN_SPEEDS

    def __init__(
        self,
        coordinator: EufyCleanDataCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the vacuum entity."""
        self.coordinator = coordinator
        self._entry = entry

        device_info = coordinator.device_info
        self._device_id = device_info.get("device_id", "")
        self._device_model = device_info.get("device_model", "")
        self._device_name = device_info.get("device_name", "Eufy Vacuum")

        # Entity IDs
        self._attr_unique_id = f"{DOMAIN}_{self._device_id}"

        # Device info for HA device registry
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
        """Register for coordinator updates when added to HA."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_listener(self._handle_coordinator_update)
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()

    # -- State properties --

    @property
    def activity(self) -> VacuumActivity | None:
        """Return the current vacuum activity."""
        if self.coordinator.is_error:
            return VacuumActivity.ERROR
        if self.coordinator.is_cleaning:
            return VacuumActivity.CLEANING
        if self.coordinator.is_paused:
            return VacuumActivity.PAUSED
        if self.coordinator.is_returning:
            return VacuumActivity.RETURNING
        if self.coordinator.is_charging:
            return VacuumActivity.DOCKED

        # Map string states for legacy and novel
        state_str = self.coordinator.work_state_str
        if state_str:
            state_lower = state_str.lower()
            if state_lower in ("standby", "sleep", "sleeping"):
                return VacuumActivity.IDLE
            if state_lower in ("cleaning", "running", "fast_mapping", "remote_ctrl"):
                return VacuumActivity.CLEANING
            if state_lower in ("charging", "completed", "docked"):
                return VacuumActivity.DOCKED
            if state_lower in ("go_home", "returning", "recharge"):
                return VacuumActivity.RETURNING
            if state_lower in ("fault", "error"):
                return VacuumActivity.ERROR
            if state_lower in ("cruisiing", "cruising"):
                return VacuumActivity.CLEANING

        return VacuumActivity.IDLE

    @property
    def fan_speed(self) -> str | None:
        """Return the current fan speed."""
        return self.coordinator.fan_speed

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes."""
        attrs: dict[str, Any] = {}

        if self.coordinator.cleaning_area is not None:
            attrs["cleaning_area"] = self.coordinator.cleaning_area
        if self.coordinator.cleaning_time is not None:
            attrs["cleaning_time"] = self.coordinator.cleaning_time
        if self.coordinator.error_code:
            attrs["error_code"] = self.coordinator.error_code
        if self.coordinator.error_message:
            attrs["error_message"] = self.coordinator.error_message
        if self.coordinator.cleaning_params:
            attrs["cleaning_params"] = self.coordinator.cleaning_params
        if self.coordinator.work_state_str:
            attrs["work_state"] = self.coordinator.work_state_str

        # Show which backend is being used
        attrs["connection_type"] = self.coordinator.connection_type

        return attrs

    # -- Commands (routed through coordinator for transport-agnostic operation) --

    async def async_start(self) -> None:
        """Start or resume cleaning."""
        if self.coordinator.is_paused:
            await self.coordinator.async_resume()
        else:
            await self.coordinator.async_play()

    async def async_stop(self, **kwargs: Any) -> None:
        """Stop cleaning."""
        await self.coordinator.async_stop()

    async def async_pause(self) -> None:
        """Pause cleaning."""
        await self.coordinator.async_pause()

    async def async_return_to_base(self, **kwargs: Any) -> None:
        """Return the vacuum to the dock."""
        await self.coordinator.async_go_home()

    async def async_locate(self, **kwargs: Any) -> None:
        """Locate the vacuum."""
        await self.coordinator.async_find_robot()

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        """Set the fan speed."""
        speed_index = NOVEL_FAN_SPEED_TO_INDEX.get(fan_speed)
        if speed_index is not None:
            await self.coordinator.async_set_fan_speed(speed_index)
        else:
            _LOGGER.warning("Unknown fan speed: %s", fan_speed)

    async def async_send_command(
        self,
        command: str,
        params: dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Send a custom command to the vacuum.

        Supported commands:
        - spot_clean: Start spot cleaning
        - room_clean: Start room cleaning
        - set_clean_param: Set cleaning parameters
            params: {clean_type, mop_mode, clean_extent}
        """
        if command == "spot_clean":
            await self.coordinator.async_spot_clean()
        elif command == "room_clean":
            await self.coordinator.async_room_clean()
        elif command == "set_clean_param" and isinstance(params, dict):
            await self.coordinator.async_set_clean_param(
                clean_type=params.get("clean_type"),
                mop_mode=params.get("mop_mode"),
                clean_extent=params.get("clean_extent"),
            )
        else:
            _LOGGER.warning("Unknown command: %s", command)
