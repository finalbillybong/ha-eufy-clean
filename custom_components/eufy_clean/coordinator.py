"""DataUpdateCoordinator for Eufy Clean devices.

Supports three communication backends (in priority order):
1. Tuya Local: Direct LAN communication via tinytuya (fastest, most reliable)
2. MQTT: Eufy MQTT broker (push-based updates)
3. Tuya Cloud: Tuya Cloud API (poll-based, command delivery unreliable)

Provides a unified interface for entities regardless of backend.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api.mqtt_client import EufyMqttClient
from .api.proto_utils import proto_decode
from .api.tuya_cloud import TuyaCloudApi
from .api.tuya_local import TuyaLocalClient
from .const import (
    DOMAIN,
    LEGACY_DPS_MAP,
    LEGACY_DPS_TO_FAN_SPEED,
    LEGACY_FAN_SPEED_TO_DPS,
    LEGACY_WORK_MODE_AUTO,
    NOVEL_DPS_MAP,
    NOVEL_INDEX_TO_FAN_SPEED,
)

_LOGGER = logging.getLogger(__name__)

# Polling intervals
TUYA_LOCAL_POLL_INTERVAL = timedelta(seconds=15)   # Local LAN polls (fast, ~10ms)
TUYA_CLOUD_POLL_INTERVAL = timedelta(seconds=60)   # Cloud-only polls (rate-limit friendly)


class EufyCleanDataCoordinator(DataUpdateCoordinator):
    """Coordinator that manages device connection and state.

    Works with Tuya Local (preferred), MQTT, or Tuya Cloud as the backend.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        device_info: dict[str, Any],
        mqtt_client: EufyMqttClient | None = None,
        tuya_client: TuyaCloudApi | None = None,
        tuya_local_client: TuyaLocalClient | None = None,
        tuya_device_id: str | None = None,
    ) -> None:
        """Initialize the coordinator.

        Args:
            hass: Home Assistant instance
            device_info: Device metadata (device_id, device_model, device_name, etc.)
            mqtt_client: MQTT client (for MQTT devices)
            tuya_client: Tuya Cloud client (fallback for state reading)
            tuya_local_client: Tuya local client (preferred for commands + state)
            tuya_device_id: The Tuya device ID
        """
        # Set poll interval based on connection type:
        # - Local Tuya: 15s (fast LAN polls, ~10ms each)
        # - Cloud-only: 60s (rate-limit friendly, ~2 API calls each)
        # - MQTT: no polling needed (push-based)
        if mqtt_client:
            update_interval = None
        elif tuya_local_client:
            update_interval = TUYA_LOCAL_POLL_INTERVAL
        elif tuya_client:
            update_interval = TUYA_CLOUD_POLL_INTERVAL
        else:
            update_interval = None

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{device_info.get('device_id', 'unknown')}",
            update_interval=update_interval,
        )

        self.mqtt_client = mqtt_client
        self.tuya_client = tuya_client
        self.tuya_local = tuya_local_client
        self.tuya_device_id = tuya_device_id or device_info.get("device_id", "")
        self.device_info = device_info
        self._unregister_callback: Any = None

        # API type and DPS map
        api_type = device_info.get("api_type", "legacy")
        self.api_type = api_type
        self.dps_map = NOVEL_DPS_MAP if api_type == "novel" else LEGACY_DPS_MAP
        self.novel_api = api_type == "novel"

        # Raw DPS state
        self._raw_dps: dict[str, Any] = {}

        # Parsed state
        self._battery_level: int | None = None
        self._work_status: dict[str, Any] | str | None = None
        self._work_state_str: str | None = None
        self._fan_speed: str | None = None
        self._fan_speed_index: int | None = None
        self._error_code: int = 0
        self._error_message: str | None = None
        self._cleaning_area: int | None = None
        self._cleaning_time: int | None = None
        self._cleaning_count: int | None = None
        self._consumables: dict[str, int] = {}
        self._cleaning_params: dict[str, Any] = {}
        self._is_cleaning: bool = False
        self._is_paused: bool = False
        self._is_charging: bool = False
        self._is_returning: bool = False
        self._is_error: bool = False

        # Cloud supplement: local Tuya returns partial DPS (missing consumables, etc.)
        # Periodically poll cloud for the full DPS to fill gaps.
        self._poll_count: int = 0
        self._cloud_supplement_interval: int = 20  # Every 20 local polls (~5 min at 15s interval)

        # Register for MQTT updates if using MQTT
        if mqtt_client:
            self._unregister_callback = mqtt_client.register_callback(
                self._on_dps_update
            )

    @property
    def is_mqtt(self) -> bool:
        """Return whether this coordinator uses MQTT."""
        return self.mqtt_client is not None

    @property
    def is_tuya_local(self) -> bool:
        """Return whether this coordinator uses Tuya Local."""
        return self.tuya_local is not None

    @property
    def is_tuya(self) -> bool:
        """Return whether this coordinator uses Tuya (local or cloud)."""
        return (self.tuya_local is not None or self.tuya_client is not None) and self.mqtt_client is None

    @property
    def connection_type(self) -> str:
        """Return a string describing the current connection method."""
        if self.tuya_local and self.tuya_local.is_connected:
            return "tuya_local"
        if self.mqtt_client:
            return "mqtt"
        if self.tuya_client:
            return "tuya_cloud"
        return "none"

    @property
    def battery_level(self) -> int | None:
        return self._battery_level

    @property
    def work_state_str(self) -> str | None:
        return self._work_state_str

    @property
    def fan_speed(self) -> str | None:
        return self._fan_speed

    @property
    def fan_speed_index(self) -> int | None:
        return self._fan_speed_index

    @property
    def error_code(self) -> int:
        return self._error_code

    @property
    def error_message(self) -> str | None:
        return self._error_message

    @property
    def cleaning_area(self) -> int | None:
        return self._cleaning_area

    @property
    def cleaning_time(self) -> int | None:
        return self._cleaning_time

    @property
    def cleaning_count(self) -> int | None:
        return self._cleaning_count

    @property
    def consumables(self) -> dict[str, int]:
        return self._consumables

    @property
    def cleaning_params(self) -> dict[str, Any]:
        return self._cleaning_params

    @property
    def is_cleaning(self) -> bool:
        return self._is_cleaning

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def is_charging(self) -> bool:
        return self._is_charging

    @property
    def is_returning(self) -> bool:
        return self._is_returning

    @property
    def is_error(self) -> bool:
        return self._is_error

    # -- MQTT callback --

    @callback
    def _on_dps_update(self, device_id: str, dps: dict[str, Any]) -> None:
        """Handle incoming DPS data from MQTT."""
        if device_id != self.device_info.get("device_id"):
            return

        _LOGGER.debug("DPS update for %s: %s", device_id, dps)
        self._raw_dps.update(dps)
        self._process_dps(dps)
        self.async_set_updated_data(dict(self._raw_dps))

    # -- Polling (Tuya Cloud) --

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from device.

        Priority: Tuya Local > Tuya Cloud > MQTT (cached).
        """
        self._poll_count += 1

        # Try local Tuya first (fastest, most reliable)
        if self.tuya_local and self.tuya_local.is_connected:
            try:
                dps = await self.tuya_local.get_status()
                if dps:
                    str_dps = {str(k): v for k, v in dps.items()}
                    self._raw_dps.update(str_dps)
                    self._process_dps(str_dps)
                else:
                    _LOGGER.debug("Tuya local poll for %s returned empty", self.tuya_device_id)
            except Exception:
                _LOGGER.debug("Tuya local poll failed for %s", self.tuya_device_id, exc_info=True)

            # Periodically supplement with cloud poll for consumables and other
            # DPS keys that local doesn't provide
            if (
                self.tuya_client
                and self._poll_count % self._cloud_supplement_interval == 0
            ):
                try:
                    cloud_dps = await self.tuya_client.poll_device(self.tuya_device_id)
                    if cloud_dps:
                        cloud_str_dps = {str(k): v for k, v in cloud_dps.items()}
                        self._raw_dps.update(cloud_str_dps)
                        self._process_dps(cloud_str_dps)
                        _LOGGER.debug(
                            "Cloud supplement poll for %s: %d keys",
                            self.tuya_device_id,
                            len(cloud_str_dps),
                        )
                except Exception:
                    _LOGGER.debug(
                        "Cloud supplement poll failed for %s (non-critical)",
                        self.tuya_device_id,
                        exc_info=True,
                    )

            return dict(self._raw_dps)

        # Fall back to Tuya Cloud (if local is not connected)
        if self.tuya_client and not self.mqtt_client:
            try:
                dps = await self.tuya_client.poll_device(self.tuya_device_id)
                if dps:
                    _LOGGER.debug(
                        "Tuya cloud poll for %s returned DPS: %s",
                        self.tuya_device_id,
                        dps,
                    )
                    str_dps = {str(k): v for k, v in dps.items()}
                    self._raw_dps.update(str_dps)
                    self._process_dps(str_dps)
                else:
                    _LOGGER.debug("Tuya cloud poll for %s returned empty", self.tuya_device_id)
            except Exception:
                _LOGGER.exception("Error polling Tuya cloud device %s", self.tuya_device_id)

        return dict(self._raw_dps)

    # -- DPS processing --

    def _process_dps(self, dps: dict[str, Any]) -> None:
        """Process raw DPS values into parsed state."""
        # Battery level
        battery_key = self.dps_map.get("BATTERY_LEVEL")
        if battery_key and battery_key in dps:
            try:
                self._battery_level = int(dps[battery_key])
            except (ValueError, TypeError):
                pass

        # Work status
        status_key = self.dps_map.get("WORK_STATUS")
        if status_key and status_key in dps:
            raw_status = dps[status_key]
            self._parse_work_status(raw_status, self.novel_api)

        # Fan speed
        speed_key = self.dps_map.get("CLEAN_SPEED")
        if speed_key and speed_key in dps:
            raw_speed = dps[speed_key]
            if self.novel_api:
                try:
                    idx = int(raw_speed)
                    self._fan_speed_index = idx
                    self._fan_speed = NOVEL_INDEX_TO_FAN_SPEED.get(idx, f"Level {idx}")
                except (ValueError, TypeError):
                    self._fan_speed = str(raw_speed)
            else:
                # Legacy: map known string/int values
                self._parse_legacy_fan_speed(raw_speed)

        # Error code
        error_key = self.dps_map.get("ERROR_CODE")
        if error_key and error_key in dps:
            raw_error = dps[error_key]
            self._parse_error_code(raw_error, self.novel_api)

        # Cleaning statistics
        stats_key = self.dps_map.get("CLEANING_STATISTICS")
        if stats_key and stats_key in dps:
            raw_stats = dps[stats_key]
            self._parse_cleaning_stats(raw_stats, self.novel_api)

        # Legacy cleaning stats (individual DPS keys used by G40+ and similar)
        if not self.novel_api:
            # DPS 109: current session cleaning time (seconds or minutes)
            if "109" in dps:
                try:
                    self._cleaning_time = int(dps["109"])
                except (ValueError, TypeError):
                    pass
            # DPS 110: current session cleaning area (sq meters)
            if "110" in dps:
                try:
                    self._cleaning_area = int(dps["110"])
                except (ValueError, TypeError):
                    pass
            # If current session stats are 0 (idle/docked), use last session totals
            if (self._cleaning_time is None or self._cleaning_time == 0) and "132" in dps:
                try:
                    self._cleaning_time = int(dps["132"])
                except (ValueError, TypeError):
                    pass
            if (self._cleaning_area is None or self._cleaning_area == 0) and "134" in dps:
                try:
                    self._cleaning_area = int(dps["134"])
                except (ValueError, TypeError):
                    pass
            # DPS 133: cleaning count
            if "133" in dps:
                try:
                    self._cleaning_count = int(dps["133"])
                except (ValueError, TypeError):
                    pass

        # Consumables (novel uses DPS 168, legacy G40+ uses DPS 142)
        consumable_key = self.dps_map.get("ACCESSORIES_STATUS")
        if consumable_key and consumable_key in dps:
            raw_cons = dps[consumable_key]
            self._parse_consumables(raw_cons, self.novel_api)
        elif "142" in dps:
            # Legacy G40+ sends consumables as base64 JSON in DPS 142
            self._parse_consumables(dps["142"], False)

        # Cleaning parameters
        param_key = self.dps_map.get("CLEANING_PARAMETERS")
        if param_key and param_key in dps:
            raw_params = dps[param_key]
            self._parse_cleaning_params(raw_params, self.novel_api)

        # Legacy cross-reference: DPS 2 (play/pause) and DPS 15 (work status)
        # Tuya Cloud can return stale DPS 15 values. Use DPS 2 as ground truth.
        if not self.novel_api:
            play_key = self.dps_map.get("PLAY_PAUSE")
            play_val = self._raw_dps.get(play_key)
            if play_val is False and self._is_cleaning:
                # DPS 2 says not playing, but status says cleaning - trust DPS 2
                _LOGGER.debug(
                    "State conflict: DPS 2=False but status=%s - overriding to not cleaning",
                    self._work_state_str,
                )
                self._is_cleaning = False
                # Check if we should be charging or idle
                status_str = self._work_state_str or ""
                if status_str in ("charging", "completed", "docked"):
                    self._is_charging = True
                else:
                    self._is_charging = False

    def _parse_legacy_fan_speed(self, raw: Any) -> None:
        """Parse legacy fan speed value.

        The G40+ and similar devices use string values like "Max", "Standard", etc.
        Older devices may use integer indexes.
        """
        if isinstance(raw, str):
            # String value from Tuya DPS (e.g., "Max", "Standard", "Quiet", "Turbo")
            mapped = LEGACY_DPS_TO_FAN_SPEED.get(raw.lower())
            if mapped:
                self._fan_speed = mapped
            else:
                self._fan_speed = raw.title()
            # Also set a numeric index for compatibility
            speed_to_idx = {"quiet": 0, "standard": 1, "turbo": 2, "max": 3}
            self._fan_speed_index = speed_to_idx.get(raw.lower())
        else:
            try:
                idx = int(raw)
                self._fan_speed_index = idx
                self._fan_speed = NOVEL_INDEX_TO_FAN_SPEED.get(idx, f"Level {idx}")
            except (ValueError, TypeError):
                self._fan_speed = str(raw)

    def _parse_work_status(self, raw: Any, novel: bool) -> None:
        """Parse work status from DPS value."""
        if novel and isinstance(raw, str):
            try:
                decoded = proto_decode("WorkStatus", raw)
                self._work_status = decoded

                state_str = decoded.get("state", "STANDBY")
                self._work_state_str = state_str

                self._is_cleaning = state_str == "CLEANING"
                self._is_charging = state_str == "CHARGING"
                self._is_returning = state_str == "GO_HOME"
                self._is_error = state_str == "FAULT"

                self._is_paused = False
                cleaning_info = decoded.get("cleaning", {})
                if isinstance(cleaning_info, dict) and cleaning_info.get("state") == "PAUSED":
                    self._is_paused = True
                    self._is_cleaning = False

                go_home_info = decoded.get("go_home", {})
                if isinstance(go_home_info, dict) and go_home_info.get("state") == "PAUSED":
                    self._is_paused = True
                    self._is_returning = False

                if state_str == "STANDBY":
                    self._is_paused = False
                    self._is_cleaning = False

            except Exception:
                _LOGGER.debug("Failed to decode novel work status: %s", raw)
        else:
            # Legacy: string or enum status
            status_str = str(raw).lower() if raw is not None else ""
            self._work_state_str = status_str

            status_map = {
                "running": ("cleaning", True, False, False, False),
                "cleaning": ("cleaning", True, False, False, False),
                "charging": ("charging", False, False, True, False),
                "completed": ("docked", False, False, True, False),
                "standby": ("standby", False, False, False, False),
                "sleeping": ("sleeping", False, False, False, False),
                "sleep": ("sleeping", False, False, False, False),
                "recharge": ("returning", False, False, False, True),
                "go home": ("returning", False, False, False, True),
                "go_home": ("returning", False, False, False, True),
                "recharge_needed": ("returning", False, False, False, True),
                "fault": ("fault", False, False, False, False),
            }

            mapped = status_map.get(status_str)
            if mapped:
                self._work_state_str = mapped[0]
                self._is_cleaning = mapped[1]
                self._is_paused = mapped[2]
                self._is_charging = mapped[3]
                self._is_returning = mapped[4]
                self._is_error = status_str == "fault"

    def _parse_error_code(self, raw: Any, novel: bool) -> None:
        """Parse error code from DPS value."""
        if novel and isinstance(raw, str):
            try:
                decoded = proto_decode("ErrorCode", raw)
                warns = decoded.get("warn", [])
                errors = decoded.get("error", [])
                if errors:
                    self._error_code = errors[0] if isinstance(errors[0], int) else 0
                elif warns:
                    self._error_code = warns[0] if isinstance(warns[0], int) else 0
                else:
                    self._error_code = 0
            except Exception:
                self._error_code = 0
        else:
            try:
                self._error_code = int(raw)
            except (ValueError, TypeError):
                self._error_code = 0

        from .const import ERROR_CODES
        self._error_message = ERROR_CODES.get(self._error_code) if self._error_code else None

    def _parse_cleaning_stats(self, raw: Any, novel: bool) -> None:
        """Parse cleaning statistics from DPS value."""
        if novel and isinstance(raw, str):
            try:
                decoded = proto_decode("CleanStatistics", raw)
                single = decoded.get("single", {})
                if isinstance(single, dict):
                    self._cleaning_area = single.get("clean_area")
                    self._cleaning_time = single.get("clean_duration")
            except Exception:
                pass
        elif isinstance(raw, dict):
            self._cleaning_area = raw.get("clean_area")
            self._cleaning_time = raw.get("clean_duration")

    def _parse_consumables(self, raw: Any, novel: bool) -> None:
        """Parse consumable data from DPS value."""
        if novel and isinstance(raw, str):
            try:
                decoded = proto_decode("ConsumableResponse", raw)
                runtime = decoded.get("runtime", {})
                if isinstance(runtime, dict):
                    for key in (
                        "side_brush",
                        "rolling_brush",
                        "filter_mesh",
                        "mop",
                        "dustbag",
                        "scrape",
                    ):
                        val = runtime.get(key)
                        if isinstance(val, dict):
                            self._consumables[key] = val.get("duration", 0)
                        elif isinstance(val, (int, float)):
                            self._consumables[key] = int(val)
            except Exception:
                pass
        elif isinstance(raw, str):
            # Legacy: DPS 142 is base64-encoded JSON consumable data
            try:
                import base64
                import json as _json
                decoded_str = base64.b64decode(raw).decode("utf-8")
                decoded_json = _json.loads(decoded_str)
                consumable = decoded_json.get("consumable", {})
                duration = consumable.get("duration", {})
                if isinstance(duration, dict):
                    # Map short keys to full names
                    key_map = {
                        "SB": "side_brush",
                        "RB": "rolling_brush",
                        "FM": "filter_mesh",
                        "SP": "mop",       # Sponge/mop
                        "DB": "dustbag",
                        "SS": "scrape",
                        "DF": "filter_mesh",  # Alternate key
                    }
                    for short, full in key_map.items():
                        val = duration.get(short)
                        if val is not None:
                            self._consumables[full] = int(val)
            except Exception:
                _LOGGER.debug("Failed to parse legacy consumable data: %s", raw[:40])

    def _parse_cleaning_params(self, raw: Any, novel: bool) -> None:
        """Parse cleaning parameters from DPS value."""
        if novel and isinstance(raw, str):
            try:
                decoded = proto_decode("CleanParamResponse", raw)
                self._cleaning_params = decoded
            except Exception:
                pass

    # -- Connection management --

    async def async_connect(self) -> None:
        """Connect the backend (Tuya Local > MQTT > Tuya Cloud)."""
        if self.mqtt_client:
            await self.mqtt_client.connect()

        # Try local Tuya connection
        if self.tuya_local:
            _LOGGER.info(
                "Connecting to device %s locally at %s",
                self.tuya_device_id,
                self.tuya_local.ip_address,
            )
            connected = await self.tuya_local.connect()
            if connected:
                _LOGGER.info("Tuya local connection established for %s", self.tuya_device_id)
                # Get initial state via local
                dps = await self.tuya_local.get_status()
                if dps:
                    str_dps = {str(k): v for k, v in dps.items()}
                    self._raw_dps.update(str_dps)
                    self._process_dps(str_dps)
                    _LOGGER.debug("Tuya local initial DPS: %s", str_dps)

                # Local Tuya returns partial DPS (missing consumables, encoded fields).
                # Supplement with a cloud poll for the complete dataset.
                if self.tuya_client:
                    try:
                        cloud_dps = await self.tuya_client.poll_device(self.tuya_device_id)
                        if cloud_dps:
                            cloud_str_dps = {str(k): v for k, v in cloud_dps.items()}
                            # Only fill in keys that local didn't provide
                            new_keys = {
                                k: v for k, v in cloud_str_dps.items()
                                if k not in self._raw_dps
                            }
                            if new_keys:
                                _LOGGER.debug(
                                    "Cloud supplement added %d missing DPS keys: %s",
                                    len(new_keys),
                                    list(new_keys.keys()),
                                )
                                self._raw_dps.update(new_keys)
                                self._process_dps(new_keys)
                            else:
                                _LOGGER.debug("Cloud supplement: no additional keys needed")
                    except Exception:
                        _LOGGER.debug(
                            "Cloud supplement poll failed for %s (non-critical)",
                            self.tuya_device_id,
                            exc_info=True,
                        )
                return
            else:
                _LOGGER.warning(
                    "Tuya local connection failed for %s, falling back to cloud",
                    self.tuya_device_id,
                )
                # Slow down polling since we're now cloud-only
                self.update_interval = TUYA_CLOUD_POLL_INTERVAL

        # Fall back to Tuya Cloud for initial state
        if self.tuya_client and not self.mqtt_client:
            _LOGGER.info(
                "Using Tuya Cloud for device %s - performing initial poll",
                self.tuya_device_id,
            )
            try:
                dps = await self.tuya_client.poll_device(self.tuya_device_id)
                if dps:
                    str_dps = {str(k): v for k, v in dps.items()}
                    self._raw_dps.update(str_dps)
                    self._process_dps(str_dps)
                    _LOGGER.debug("Tuya cloud initial DPS: %s", str_dps)
                else:
                    _LOGGER.warning(
                        "Tuya initial poll returned no DPS for %s",
                        self.tuya_device_id,
                    )
            except Exception:
                _LOGGER.exception("Tuya initial poll failed for %s", self.tuya_device_id)

    async def async_disconnect(self) -> None:
        """Disconnect all backends and clean up."""
        if self._unregister_callback:
            self._unregister_callback()
        if self.mqtt_client:
            await self.mqtt_client.disconnect()
        if self.tuya_local:
            await self.tuya_local.disconnect()

    # -- Unified command interface --

    async def async_send_command(self, dps: dict[str, Any]) -> None:
        """Send a DPS command via the appropriate backend.

        Priority: Tuya Local > MQTT > Tuya Cloud.
        """
        sent = False

        # Try local Tuya first (fastest, most reliable)
        if self.tuya_local and self.tuya_local.is_connected:
            _LOGGER.debug("Sending local Tuya command to %s: %s", self.tuya_device_id, dps)
            sent = await self.tuya_local.send_command(dps)
            if sent:
                # Poll after a short delay to get updated state
                self.hass.loop.call_later(
                    1, lambda: self.hass.async_create_task(self.async_request_refresh())
                )
                return

        # Fall back to MQTT
        if self.mqtt_client:
            await self.mqtt_client.send_command(dps)
            return

        # Fall back to Tuya Cloud
        if self.tuya_client:
            _LOGGER.debug("Sending Tuya Cloud command to %s: %s", self.tuya_device_id, dps)
            await self.tuya_client.send_command(self.tuya_device_id, dps)
            self.hass.loop.call_later(
                2, lambda: self.hass.async_create_task(self.async_request_refresh())
            )
            return

        _LOGGER.error("No backend available for sending commands")

    async def async_play(self) -> None:
        """Start/resume cleaning."""
        if self.novel_api and self.mqtt_client:
            from .api.proto_utils import proto_encode
            value = proto_encode(
                "ModeCtrlRequest",
                {"method": "START_AUTO_CLEAN", "auto_clean": {"clean_times": 1}},
            )
            await self.async_send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            # Legacy: must set work mode to 'auto' AND play=True together
            work_mode_key = self.dps_map.get("WORK_MODE")
            cmd: dict[str, Any] = {self.dps_map["PLAY_PAUSE"]: True}
            if work_mode_key:
                cmd[work_mode_key] = LEGACY_WORK_MODE_AUTO
            _LOGGER.debug("Legacy play command: %s", cmd)
            await self.async_send_command(cmd)

    async def async_pause(self) -> None:
        """Pause cleaning."""
        if self.novel_api and self.mqtt_client:
            from .api.proto_utils import proto_encode
            value = proto_encode("ModeCtrlRequest", {"method": "PAUSE_TASK"})
            await self.async_send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            await self.async_send_command({self.dps_map["PLAY_PAUSE"]: False})

    async def async_stop(self) -> None:
        """Stop cleaning."""
        if self.novel_api and self.mqtt_client:
            from .api.proto_utils import proto_encode
            value = proto_encode("ModeCtrlRequest", {"method": "STOP_TASK"})
            await self.async_send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            # Legacy: set play=False and work mode to Nosweep
            work_mode_key = self.dps_map.get("WORK_MODE")
            cmd: dict[str, Any] = {self.dps_map["PLAY_PAUSE"]: False}
            if work_mode_key:
                cmd[work_mode_key] = "Nosweep"
            await self.async_send_command(cmd)

    async def async_go_home(self) -> None:
        """Send the vacuum home."""
        if self.novel_api and self.mqtt_client:
            from .api.proto_utils import proto_encode
            value = proto_encode("ModeCtrlRequest", {"method": "START_GOHOME"})
            await self.async_send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            await self.async_send_command({self.dps_map["GO_HOME"]: True})

    async def async_resume(self) -> None:
        """Resume a paused task."""
        if self.novel_api and self.mqtt_client:
            from .api.proto_utils import proto_encode
            value = proto_encode("ModeCtrlRequest", {"method": "RESUME_TASK"})
            await self.async_send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            await self.async_send_command({self.dps_map["PLAY_PAUSE"]: True})

    async def async_find_robot(self) -> None:
        """Trigger the robot's locate sound."""
        await self.async_send_command({self.dps_map["FIND_ROBOT"]: True})

    async def async_set_fan_speed(self, speed_index: int) -> None:
        """Set the fan/suction speed.

        For novel API: sends integer index (0-3).
        For legacy API: sends string value ("Quiet", "Standard", "Turbo", "Max").
        """
        if self.novel_api:
            await self.async_send_command({self.dps_map["CLEAN_SPEED"]: speed_index})
        else:
            # Legacy devices expect string values for fan speed
            from .const import FAN_SPEEDS
            if 0 <= speed_index < len(FAN_SPEEDS):
                speed_str = LEGACY_FAN_SPEED_TO_DPS.get(FAN_SPEEDS[speed_index], FAN_SPEEDS[speed_index])
            else:
                speed_str = "Standard"
            _LOGGER.debug("Legacy set fan speed: %s (index %d)", speed_str, speed_index)
            await self.async_send_command({self.dps_map["CLEAN_SPEED"]: speed_str})

    async def async_spot_clean(self) -> None:
        """Start spot cleaning."""
        if self.novel_api and self.mqtt_client:
            from .api.proto_utils import proto_encode
            value = proto_encode("ModeCtrlRequest", {"method": "START_SPOT_CLEAN"})
            await self.async_send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            # Legacy: set work mode to Spot and play
            work_mode_key = self.dps_map.get("WORK_MODE")
            cmd: dict[str, Any] = {self.dps_map["PLAY_PAUSE"]: True}
            if work_mode_key:
                cmd[work_mode_key] = "Spot"
            await self.async_send_command(cmd)

    async def async_room_clean(self) -> None:
        """Start room cleaning."""
        if self.novel_api and self.mqtt_client:
            from .api.proto_utils import proto_encode
            value = proto_encode("ModeCtrlRequest", {"method": "START_SELECT_ROOMS_CLEAN"})
            await self.async_send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            # Legacy: set work mode to SmallRoom and play
            work_mode_key = self.dps_map.get("WORK_MODE")
            cmd: dict[str, Any] = {self.dps_map["PLAY_PAUSE"]: True}
            if work_mode_key:
                cmd[work_mode_key] = "SmallRoom"
            await self.async_send_command(cmd)

    async def async_set_clean_param(
        self,
        clean_type: str | None = None,
        mop_mode: str | None = None,
        clean_extent: str | None = None,
    ) -> None:
        """Set cleaning parameters (novel API only)."""
        if not self.novel_api:
            return

        from .api.proto_utils import proto_encode
        clean_param: dict[str, Any] = {}
        if clean_type:
            clean_param["clean_type"] = {"value": clean_type}
        if clean_extent:
            clean_param["clean_extent"] = {"value": clean_extent}
        if mop_mode and clean_type in ("SWEEP_AND_MOP", "MOP_ONLY"):
            clean_param["mop_mode"] = {"level": mop_mode}
        clean_param["clean_times"] = 1

        value = proto_encode("CleanParamRequest", {"clean_param": clean_param})
        await self.async_send_command({self.dps_map["CLEANING_PARAMETERS"]: value})
