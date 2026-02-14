"""MQTT client for communicating with Eufy Clean vacuum devices.

Ported from martijnpoppen/eufy-clean src/controllers/MqttConnect.ts.
Connects to Eufy's MQTT broker using TLS client certificate auth and
communicates via DPS (Data Points) over MQTT topics.
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import tempfile
import time
import os
from typing import Any, Callable

import aiomqtt

from .proto_utils import proto_decode, proto_encode
from ..const import (
    LEGACY_DPS_MAP,
    NOVEL_DPS_MAP,
    MQTT_TOPIC_CMD_REQ,
    MQTT_TOPIC_CMD_RES,
    MQTT_TOPIC_SMART_IN,
    MQTT_TOPIC_SMART_OUT,
)

_LOGGER = logging.getLogger(__name__)

# Callback type for DPS updates
DpsUpdateCallback = Callable[[str, dict[str, Any]], None]


class EufyMqttClient:
    """MQTT client for a single Eufy Clean vacuum device."""

    def __init__(
        self,
        device_id: str,
        device_model: str,
        mqtt_credentials: dict[str, Any],
        user_id: str,
        openudid: str,
        api_type: str = "novel",
        debug: bool = False,
    ) -> None:
        """Initialize the MQTT client.

        Args:
            device_id: Device serial number
            device_model: Device model code (e.g., "T2273")
            mqtt_credentials: MQTT credentials from Eufy API
            user_id: Eufy user ID (may be overridden by device admin)
            openudid: Random device identifier
            api_type: "novel" or "legacy" DPS mapping
            debug: Enable verbose logging
        """
        self.device_id = device_id
        self.device_model = device_model
        self.mqtt_credentials = mqtt_credentials
        self.user_id = user_id
        self.openudid = openudid
        self.api_type = api_type
        self.debug = debug

        # DPS map selection
        self.dps_map = NOVEL_DPS_MAP if api_type == "novel" else LEGACY_DPS_MAP

        # State
        self._client: aiomqtt.Client | None = None
        self._connected = False
        self._listen_task: asyncio.Task | None = None
        self._update_callbacks: list[DpsUpdateCallback] = []
        self._raw_dps: dict[str, Any] = {}

        # Temp files for TLS certs (cleaned up on disconnect)
        self._cert_file: str | None = None
        self._key_file: str | None = None

    @property
    def is_connected(self) -> bool:
        """Return whether the MQTT client is connected."""
        return self._connected

    @property
    def novel_api(self) -> bool:
        """Return whether this device uses the novel (protobuf) API."""
        return self.api_type == "novel"

    def register_callback(self, callback: DpsUpdateCallback) -> Callable[[], None]:
        """Register a callback for DPS updates. Returns unregister function."""
        self._update_callbacks.append(callback)

        def _unregister() -> None:
            if callback in self._update_callbacks:
                self._update_callbacks.remove(callback)

        return _unregister

    def _fire_callbacks(self, dps: dict[str, Any]) -> None:
        """Notify all registered callbacks of DPS updates."""
        for cb in self._update_callbacks:
            try:
                cb(self.device_id, dps)
            except Exception:
                _LOGGER.exception("Error in DPS update callback")

    async def _create_ssl_context(self) -> ssl.SSLContext:
        """Create an SSL context using the MQTT credentials' TLS certificates.

        Runs cert loading in executor to avoid blocking the event loop.
        """
        cert_pem = self.mqtt_credentials.get("certificate_pem", "")
        private_key = self.mqtt_credentials.get("private_key", "")

        # Write certs to temp files (required by ssl module)
        cert_fd, self._cert_file = tempfile.mkstemp(suffix=".pem")
        with os.fdopen(cert_fd, "w") as f:
            f.write(cert_pem)

        key_fd, self._key_file = tempfile.mkstemp(suffix=".pem")
        with os.fdopen(key_fd, "w") as f:
            f.write(private_key)

        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        # load_cert_chain is a blocking call - run in executor
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None, ctx.load_cert_chain, self._cert_file, self._key_file
        )

        return ctx

    def _cleanup_temp_files(self) -> None:
        """Remove temporary certificate files."""
        for path in (self._cert_file, self._key_file):
            if path and os.path.exists(path):
                try:
                    os.unlink(path)
                except OSError:
                    pass
        self._cert_file = None
        self._key_file = None

    def _mqtt_client_id(self) -> str:
        """Generate the MQTT client ID matching the Android app format."""
        app_name = self.mqtt_credentials.get("app_name", "eufy_home")
        return (
            f"android-{app_name}-eufy_android_{self.openudid}"
            f"_{self.user_id}-{int(time.time() * 1000)}"
        )

    def _topics(self) -> list[str]:
        """Return the MQTT topics to subscribe to."""
        return [
            MQTT_TOPIC_CMD_RES.format(
                model=self.device_model, device_id=self.device_id
            ),
            MQTT_TOPIC_SMART_IN.format(device_id=self.device_id),
        ]

    def _publish_topics(self) -> list[str]:
        """Return the MQTT topics to publish commands to."""
        return [
            MQTT_TOPIC_CMD_REQ.format(
                model=self.device_model, device_id=self.device_id
            ),
            MQTT_TOPIC_SMART_OUT.format(device_id=self.device_id),
        ]

    async def connect(self) -> None:
        """Connect to the Eufy MQTT broker and start listening."""
        endpoint = self.mqtt_credentials.get("endpoint_addr", "")
        thing_name = self.mqtt_credentials.get("thing_name", "")

        if not endpoint or not thing_name:
            raise ValueError("Missing MQTT endpoint or thing_name in credentials")

        _LOGGER.info(
            "Connecting to Eufy MQTT broker at %s for device %s",
            endpoint,
            self.device_id,
        )

        ssl_ctx = await self._create_ssl_context()

        try:
            self._client = aiomqtt.Client(
                hostname=endpoint,
                port=8883,
                username=thing_name,
                identifier=self._mqtt_client_id(),
                tls_context=ssl_ctx,
                keepalive=60,
            )

            await self._client.__aenter__()
            self._connected = True

            # Subscribe to device topics
            for topic in self._topics():
                await self._client.subscribe(topic)
                _LOGGER.debug("Subscribed to %s", topic)

            # Start message listener
            self._listen_task = asyncio.create_task(self._message_loop())

            _LOGGER.info("Connected to Eufy MQTT for device %s", self.device_id)

        except Exception as err:
            self._connected = False
            self._cleanup_temp_files()
            _LOGGER.error("MQTT connection failed: %s", err)
            raise

    async def disconnect(self) -> None:
        """Disconnect from the MQTT broker."""
        self._connected = False

        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
            try:
                await self._listen_task
            except asyncio.CancelledError:
                pass

        if self._client:
            try:
                await self._client.__aexit__(None, None, None)
            except Exception:
                pass
            self._client = None

        self._cleanup_temp_files()
        _LOGGER.info("Disconnected from Eufy MQTT for device %s", self.device_id)

    async def _message_loop(self) -> None:
        """Listen for incoming MQTT messages."""
        if not self._client:
            return

        try:
            async for message in self._client.messages:
                try:
                    payload = json.loads(message.payload.decode("utf-8"))
                    if self.debug:
                        _LOGGER.debug(
                            "MQTT message on %s: %s",
                            message.topic,
                            json.dumps(payload, indent=2),
                        )

                    # Extract DPS data from the message
                    dps = None
                    if "payload" in payload:
                        inner = payload["payload"]
                        if isinstance(inner, str):
                            try:
                                inner = json.loads(inner)
                            except json.JSONDecodeError:
                                pass
                        if isinstance(inner, dict):
                            dps = inner.get("data")
                    elif "data" in payload:
                        dps = payload["data"]

                    if dps and isinstance(dps, dict):
                        self._raw_dps.update(dps)
                        self._fire_callbacks(dps)
                    elif dps is not None:
                        _LOGGER.debug("Unexpected DPS format: %s", type(dps))

                except json.JSONDecodeError:
                    _LOGGER.debug("Non-JSON MQTT message on %s", message.topic)
                except Exception:
                    _LOGGER.exception("Error processing MQTT message")

        except asyncio.CancelledError:
            pass
        except Exception:
            _LOGGER.exception("MQTT message loop error")
            self._connected = False

    async def send_command(self, dps: dict[str, Any]) -> None:
        """Send a DPS command to the device.

        Args:
            dps: Dictionary of DPS key-value pairs to send.
                 Keys should be DPS numbers as strings (e.g., "152").
        """
        if not self._client or not self._connected:
            _LOGGER.error("Cannot send command: not connected")
            return

        app_name = self.mqtt_credentials.get("app_name", "eufy_home")

        data_payload = json.dumps({
            "account_id": self.user_id,
            "data": dps,
            "device_sn": self.device_id,
            "protocol": 2,
            "t": int(time.time() * 1000),
        })

        mqtt_msg = {
            "head": {
                "client_id": (
                    f"android-{app_name}-eufy_android_{self.openudid}"
                    f"_{self.user_id}"
                ),
                "cmd": 65537,
                "cmd_status": 1,
                "msg_seq": 2,
                "seed": "",
                "sess_id": (
                    f"android-{app_name}-eufy_android_{self.openudid}"
                    f"_{self.user_id}"
                ),
                "sign_code": 0,
                "timestamp": int(time.time() * 1000),
                "version": "1.0.0.1",
            },
            "payload": data_payload,
        }

        payload_str = json.dumps(mqtt_msg)

        for topic in self._publish_topics():
            try:
                await self._client.publish(topic, payload_str.encode("utf-8"))
                _LOGGER.debug("Published command to %s: %s", topic, dps)
            except Exception:
                _LOGGER.exception("Failed to publish to %s", topic)

    # -- High-level command helpers --

    async def play(self) -> None:
        """Start/resume cleaning."""
        if self.novel_api:
            value = proto_encode(
                "ModeCtrlRequest",
                {"method": "START_AUTO_CLEAN", "auto_clean": {"clean_times": 1}},
            )
            await self.send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            await self.send_command({self.dps_map["PLAY_PAUSE"]: True})

    async def pause(self) -> None:
        """Pause cleaning."""
        if self.novel_api:
            value = proto_encode(
                "ModeCtrlRequest", {"method": "PAUSE_TASK"}
            )
            await self.send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            await self.send_command({self.dps_map["PLAY_PAUSE"]: False})

    async def stop(self) -> None:
        """Stop cleaning."""
        if self.novel_api:
            value = proto_encode(
                "ModeCtrlRequest", {"method": "STOP_TASK"}
            )
            await self.send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            await self.send_command({self.dps_map["PLAY_PAUSE"]: False})

    async def go_home(self) -> None:
        """Send the vacuum home."""
        if self.novel_api:
            value = proto_encode(
                "ModeCtrlRequest", {"method": "START_GOHOME"}
            )
            await self.send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            await self.send_command({self.dps_map["GO_HOME"]: True})

    async def resume(self) -> None:
        """Resume a paused task."""
        if self.novel_api:
            value = proto_encode(
                "ModeCtrlRequest", {"method": "RESUME_TASK"}
            )
            await self.send_command({self.dps_map["PLAY_PAUSE"]: value})
        else:
            await self.send_command({self.dps_map["PLAY_PAUSE"]: True})

    async def spot_clean(self) -> None:
        """Start spot cleaning."""
        if self.novel_api:
            value = proto_encode(
                "ModeCtrlRequest", {"method": "START_SPOT_CLEAN"}
            )
            await self.send_command({self.dps_map["PLAY_PAUSE"]: value})

    async def room_clean(self) -> None:
        """Start room cleaning."""
        if self.novel_api:
            value = proto_encode(
                "ModeCtrlRequest", {"method": "START_SELECT_ROOMS_CLEAN"}
            )
            await self.send_command({self.dps_map["PLAY_PAUSE"]: value})

    async def find_robot(self) -> None:
        """Trigger the robot's locate sound."""
        await self.send_command({self.dps_map["FIND_ROBOT"]: True})

    async def set_clean_speed(self, speed_index: int) -> None:
        """Set the fan/suction speed.

        Args:
            speed_index: 0=Quiet, 1=Standard, 2=Turbo, 3=Max
        """
        await self.send_command({self.dps_map["CLEAN_SPEED"]: speed_index})

    async def set_clean_param(
        self,
        clean_type: str | None = None,
        mop_mode: str | None = None,
        clean_extent: str | None = None,
    ) -> None:
        """Set cleaning parameters (novel API only).

        Args:
            clean_type: "SWEEP_ONLY", "MOP_ONLY", "SWEEP_AND_MOP"
            mop_mode: "LOW", "MIDDLE", "HIGH"
            clean_extent: "NORMAL", "NARROW", "QUICK"
        """
        if not self.novel_api:
            return

        clean_param: dict[str, Any] = {}
        if clean_type:
            clean_param["clean_type"] = {"value": clean_type}
        if clean_extent:
            clean_param["clean_extent"] = {"value": clean_extent}
        if mop_mode and clean_type in ("SWEEP_AND_MOP", "MOP_ONLY"):
            clean_param["mop_mode"] = {"level": mop_mode}

        clean_param["clean_times"] = 1

        value = proto_encode(
            "CleanParamRequest", {"clean_param": clean_param}
        )
        await self.send_command({self.dps_map["CLEANING_PARAMETERS"]: value})

    # -- State reading helpers --

    def get_raw_dps(self) -> dict[str, Any]:
        """Return the current raw DPS state."""
        return dict(self._raw_dps)

    def get_battery_level(self) -> int | None:
        """Get battery level from DPS."""
        key = self.dps_map["BATTERY_LEVEL"]
        val = self._raw_dps.get(key)
        if val is not None:
            try:
                return int(val)
            except (ValueError, TypeError):
                pass
        return None

    def get_work_status(self) -> dict[str, Any] | str | None:
        """Get the current work status.

        For novel API: decodes protobuf to a dict.
        For legacy API: returns the raw string value.
        """
        key = self.dps_map["WORK_STATUS"]
        val = self._raw_dps.get(key)
        if val is None:
            return None

        if self.novel_api and isinstance(val, str):
            try:
                return proto_decode("WorkStatus", val)
            except Exception:
                _LOGGER.debug("Failed to decode WorkStatus: %s", val)
                return None
        return val

    def get_clean_speed(self) -> int | str | None:
        """Get the current fan speed."""
        key = self.dps_map["CLEAN_SPEED"]
        val = self._raw_dps.get(key)
        if val is not None:
            if self.novel_api:
                try:
                    return int(val)
                except (ValueError, TypeError):
                    return val
            return val
        return None

    def get_error_code(self) -> int | dict | None:
        """Get the current error code.

        For novel API: decodes protobuf ErrorCode message.
        For legacy API: returns the raw integer.
        """
        key = self.dps_map["ERROR_CODE"]
        val = self._raw_dps.get(key)
        if val is None:
            return None

        if self.novel_api and isinstance(val, str):
            try:
                return proto_decode("ErrorCode", val)
            except Exception:
                return None
        return val

    def get_cleaning_statistics(self) -> dict[str, Any] | None:
        """Get cleaning statistics (novel API: decoded protobuf)."""
        key = self.dps_map["CLEANING_STATISTICS"]
        val = self._raw_dps.get(key)
        if val is None:
            return None

        if self.novel_api and isinstance(val, str):
            try:
                return proto_decode("CleanStatistics", val)
            except Exception:
                return None
        return val

    def get_consumables(self) -> dict[str, Any] | None:
        """Get consumable status (novel API: decoded protobuf)."""
        key = self.dps_map["ACCESSORIES_STATUS"]
        val = self._raw_dps.get(key)
        if val is None:
            return None

        if self.novel_api and isinstance(val, str):
            try:
                return proto_decode("ConsumableResponse", val)
            except Exception:
                return None
        return val

    def get_cleaning_parameters(self) -> dict[str, Any] | None:
        """Get current cleaning parameters (novel API: decoded protobuf)."""
        key = self.dps_map["CLEANING_PARAMETERS"]
        val = self._raw_dps.get(key)
        if val is None:
            return None

        if self.novel_api and isinstance(val, str):
            try:
                return proto_decode("CleanParamResponse", val)
            except Exception:
                return None
        return val
