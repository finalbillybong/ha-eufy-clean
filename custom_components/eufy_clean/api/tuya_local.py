"""Local Tuya client for controlling Eufy vacuums over LAN.

Uses tinytuya to communicate directly with the device on the local network.
This provides reliable, fast command delivery without depending on Tuya Cloud servers.

Requires the device's local_key (obtained from Tuya Cloud during setup).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from typing import Any

import tinytuya

_LOGGER = logging.getLogger(__name__)

# Default Tuya local protocol version for Eufy devices
DEFAULT_VERSION = "3.3"


def is_local_ip(ip: str) -> bool:
    """Check if an IP address is a private/local network address."""
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
        return addr.is_private
    except ValueError:
        return False


class TuyaLocalClient:
    """Local Tuya client for a single device."""

    def __init__(
        self,
        device_id: str,
        ip_address: str,
        local_key: str,
        version: str = DEFAULT_VERSION,
    ) -> None:
        """Initialize the local Tuya client.

        Args:
            device_id: Tuya device ID (same as Eufy device serial)
            ip_address: Device IP address on the local network
            local_key: Tuya local encryption key (from Tuya Cloud)
            version: Tuya protocol version (usually "3.3" or "3.4")
        """
        self.device_id = device_id
        self.ip_address = ip_address
        self.local_key = local_key
        self.version = version
        self._device: tinytuya.Device | None = None
        self._connected = False

    @property
    def is_connected(self) -> bool:
        """Return whether the client is connected."""
        return self._connected

    def _create_device(self) -> tinytuya.Device:
        """Create a tinytuya Device instance."""
        device = tinytuya.Device(
            dev_id=self.device_id,
            address=self.ip_address,
            local_key=self.local_key,
            version=self.version,
        )
        device.set_socketPersistent(True)
        device.set_socketTimeout(5)
        return device

    async def connect(self, hass_loop: asyncio.AbstractEventLoop | None = None) -> bool:
        """Connect to the device.

        Args:
            hass_loop: Event loop for running blocking calls in executor.

        Returns:
            True if connection was successful.
        """
        loop = hass_loop or asyncio.get_running_loop()

        try:
            self._device = await loop.run_in_executor(None, self._create_device)
            # Test connection by getting status
            status = await loop.run_in_executor(None, self._device.status)

            if isinstance(status, dict) and "dps" in status:
                self._connected = True
                _LOGGER.info(
                    "Connected to Tuya device locally: %s at %s (version %s)",
                    self.device_id,
                    self.ip_address,
                    self.version,
                )
                return True
            elif isinstance(status, dict) and "Error" in status:
                _LOGGER.error(
                    "Tuya local connection error for %s: %s",
                    self.device_id,
                    status.get("Error"),
                )
                self._connected = False
                return False
            else:
                _LOGGER.warning(
                    "Unexpected Tuya local status for %s: %s",
                    self.device_id,
                    status,
                )
                # Might still be connected, try anyway
                self._connected = True
                return True

        except Exception:
            _LOGGER.exception("Failed to connect to Tuya device %s at %s", self.device_id, self.ip_address)
            self._connected = False
            return False

    async def disconnect(self) -> None:
        """Disconnect from the device."""
        if self._device:
            loop = asyncio.get_running_loop()
            try:
                await loop.run_in_executor(None, self._device.close)
            except Exception:
                pass
        self._device = None
        self._connected = False

    async def get_status(self) -> dict[str, Any]:
        """Get the current DPS status from the device.

        Returns:
            Dict of DPS key-value pairs, or empty dict on failure.
        """
        if not self._device:
            _LOGGER.error("Cannot get status: not connected")
            return {}

        loop = asyncio.get_running_loop()
        try:
            result = await loop.run_in_executor(None, self._device.status)

            if isinstance(result, dict):
                if "Error" in result:
                    _LOGGER.error(
                        "Tuya local status error for %s: %s",
                        self.device_id,
                        result.get("Error"),
                    )
                    self._connected = False
                    return {}

                dps = result.get("dps", {})
                if isinstance(dps, dict):
                    _LOGGER.debug("Tuya local status for %s: %s", self.device_id, dps)
                    return dps

            return {}

        except Exception:
            _LOGGER.exception("Error getting Tuya local status for %s", self.device_id)
            self._connected = False
            return {}

    async def send_command(self, dps: dict[str, Any]) -> bool:
        """Send a DPS command to the device.

        Args:
            dps: Dict of DPS key-value pairs to set.

        Returns:
            True if the command was sent successfully.
        """
        if not self._device:
            _LOGGER.error("Cannot send command: not connected")
            return False

        loop = asyncio.get_running_loop()
        _LOGGER.debug("Tuya local send to %s: %s", self.device_id, dps)

        try:
            # tinytuya set_multiple_values takes the dps dict directly
            result = await loop.run_in_executor(
                None, self._device.set_multiple_values, dps
            )

            if isinstance(result, dict) and "Error" in result:
                _LOGGER.error(
                    "Tuya local command error for %s: %s",
                    self.device_id,
                    result.get("Error"),
                )
                return False

            _LOGGER.debug("Tuya local command sent to %s: success", self.device_id)
            return True

        except Exception:
            _LOGGER.exception("Error sending Tuya local command to %s", self.device_id)
            return False

    async def send_single(self, dps_key: str, value: Any) -> bool:
        """Send a single DPS value.

        Args:
            dps_key: DPS key (e.g., "2")
            value: Value to set

        Returns:
            True if successful.
        """
        if not self._device:
            _LOGGER.error("Cannot send command: not connected")
            return False

        loop = asyncio.get_running_loop()
        _LOGGER.debug("Tuya local send to %s: DPS %s = %s", self.device_id, dps_key, value)

        try:
            # Use set_value for single DPS updates
            result = await loop.run_in_executor(
                None, self._device.set_value, dps_key, value
            )

            if isinstance(result, dict) and "Error" in result:
                _LOGGER.error(
                    "Tuya local command error for %s: %s",
                    self.device_id,
                    result.get("Error"),
                )
                return False

            return True

        except Exception:
            _LOGGER.exception("Error sending Tuya local command to %s", self.device_id)
            return False

    async def reconnect(self) -> bool:
        """Attempt to reconnect to the device."""
        await self.disconnect()
        return await self.connect()


async def discover_device_ip(device_id: str, timeout: float = 10.0) -> str | None:
    """Try to discover a Tuya device's IP address on the local network.

    Args:
        device_id: The device ID to look for.
        timeout: How long to scan (seconds).

    Returns:
        The device IP address, or None if not found.
    """
    loop = asyncio.get_running_loop()

    def _scan() -> str | None:
        try:
            devices = tinytuya.deviceScan(maxretry=2, timeout=int(timeout))
            for ip, info in devices.items():
                if isinstance(info, dict) and info.get("gwId") == device_id:
                    _LOGGER.info("Discovered Tuya device %s at %s", device_id, ip)
                    return ip
        except Exception:
            _LOGGER.debug("Tuya device scan failed", exc_info=True)
        return None

    return await loop.run_in_executor(None, _scan)
