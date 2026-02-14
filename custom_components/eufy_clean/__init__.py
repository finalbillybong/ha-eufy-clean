"""Eufy Clean integration for Home Assistant.

Provides vacuum and sensor entities for Eufy Clean app-based vacuums.
Supports three communication backends (in priority order):
1. Tuya Local: Direct LAN communication (fastest, most reliable)
2. Eufy MQTT: For devices in the MQTT device list
3. Tuya Cloud: Fallback for state reading (commands unreliable via cloud)
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api.eufy_api import EufyCleanApi
from .api.mqtt_client import EufyMqttClient
from .api.tuya_cloud import TuyaCloudApi, create_tuya_client
from .api.tuya_local import TuyaLocalClient, discover_device_ip, is_local_ip
from .const import (
    CONF_LOCAL_IP,
    CONF_OPENUDID,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import EufyCleanDataCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Eufy Clean from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    openudid = entry.data[CONF_OPENUDID]

    # Re-authenticate to get fresh credentials
    session = async_get_clientsession(hass)
    api = EufyCleanApi(
        username=username,
        password=password,
        openudid=openudid,
        session=session,
    )

    try:
        result = await api.init()
    except Exception:
        _LOGGER.exception("Failed to initialize Eufy Clean API")
        return False

    mqtt_credentials = result.get("mqtt_credentials", {})
    devices = result.get("devices", [])

    if not devices:
        _LOGGER.warning("No devices found for Eufy Clean account")
        return False

    # Determine if we need Tuya Cloud for any cloud-only devices
    has_cloud_only = any(not d.get("mqtt", True) for d in devices)
    tuya_client: TuyaCloudApi | None = None

    if has_cloud_only and api.user_id:
        _LOGGER.info(
            "Cloud-only devices detected - setting up Tuya Cloud connection"
        )
        tuya_client = await create_tuya_client(
            session=session,
            username=username,
            password=password,
            user_id=str(api.user_id),
        )
        if not tuya_client:
            _LOGGER.warning(
                "Tuya Cloud login failed. Cloud-only devices will not be controllable."
            )

    # Create a coordinator for each device
    coordinators: dict[str, EufyCleanDataCoordinator] = {}

    for device in devices:
        device_id = device.get("device_id", "")
        device_model = device.get("device_model", "")
        device_name = device.get("device_name", "Eufy Vacuum")
        api_type = device.get("api_type", "legacy")
        is_mqtt = device.get("mqtt", True)

        if not device_id:
            continue

        device_info = {
            "device_id": device_id,
            "device_model": device_model,
            "device_name": device_name,
            "api_type": api_type,
        }

        if is_mqtt and mqtt_credentials:
            # MQTT-based device
            user_id = mqtt_credentials.get("user_id", "")
            member = device.get("member", {})
            admin_user_id = member.get("admin_user_id") or member.get("member_user_id")
            if admin_user_id and admin_user_id != user_id:
                _LOGGER.debug(
                    "Device %s admin user %s differs from login user %s",
                    device_id, admin_user_id, user_id,
                )
                user_id = admin_user_id

            mqtt_client = EufyMqttClient(
                device_id=device_id,
                device_model=device_model,
                mqtt_credentials=mqtt_credentials,
                user_id=user_id,
                openudid=openudid,
                api_type=api_type,
            )

            coordinator = EufyCleanDataCoordinator(
                hass=hass,
                device_info=device_info,
                mqtt_client=mqtt_client,
            )

            try:
                await coordinator.async_connect()
                _LOGGER.info("Connected to Eufy vacuum via MQTT: %s (%s)", device_name, device_id)
            except Exception:
                _LOGGER.exception(
                    "Failed to connect MQTT for device %s (%s)", device_name, device_id
                )
                continue

        elif tuya_client:
            # Cloud-only device - try local Tuya first, cloud as fallback
            tuya_local: TuyaLocalClient | None = None

            # Get local connection info from Tuya Cloud
            try:
                local_info = await tuya_client.get_device_local_info(device_id)
                if local_info and local_info.get("local_key"):
                    local_key = local_info["local_key"]
                    cloud_ip = local_info.get("ip", "")
                    version = local_info.get("version", "3.3")

                    # Resolve the local IP address in priority order:
                    # 1. User-provided IP from config entry
                    # 2. Cloud IP (if it's a private/local address)
                    # 3. LAN broadcast scan
                    user_ip = entry.data.get(CONF_LOCAL_IP, "").strip()
                    ip_address = ""

                    if user_ip and is_local_ip(user_ip):
                        ip_address = user_ip
                        _LOGGER.info(
                            "Using user-provided local IP %s for %s",
                            ip_address, device_id,
                        )
                    elif cloud_ip and is_local_ip(cloud_ip):
                        ip_address = cloud_ip
                        _LOGGER.info(
                            "Got local IP %s for %s from Tuya Cloud",
                            ip_address, device_id,
                        )
                    else:
                        if cloud_ip:
                            _LOGGER.info(
                                "IP %s for %s is a WAN address, scanning LAN for local IP...",
                                cloud_ip, device_id,
                            )
                        else:
                            _LOGGER.info("No IP for %s from cloud, scanning LAN...", device_id)

                        # Try LAN broadcast discovery
                        ip_address = await discover_device_ip(device_id, timeout=8) or ""

                    if ip_address:
                        _LOGGER.info(
                            "Setting up local Tuya for %s at %s (key=%s...)",
                            device_id,
                            ip_address,
                            local_key[:8],
                        )
                        tuya_local = TuyaLocalClient(
                            device_id=device_id,
                            ip_address=ip_address,
                            local_key=local_key,
                            version=version,
                        )
                    else:
                        _LOGGER.warning(
                            "Could not find local IP for device %s - using cloud only",
                            device_id,
                        )
                else:
                    _LOGGER.warning(
                        "No local_key for device %s - local control unavailable, using cloud",
                        device_id,
                    )
            except Exception:
                _LOGGER.debug("Failed to get local info for %s", device_id, exc_info=True)

            coordinator = EufyCleanDataCoordinator(
                hass=hass,
                device_info=device_info,
                tuya_client=tuya_client,
                tuya_local_client=tuya_local,
                tuya_device_id=device_id,
            )

            try:
                await coordinator.async_connect()
                conn_type = coordinator.connection_type
                _LOGGER.info(
                    "Connected to Eufy vacuum via %s: %s (%s)",
                    conn_type,
                    device_name,
                    device_id,
                )
            except Exception:
                _LOGGER.exception(
                    "Failed to set up Tuya for device %s (%s)",
                    device_name, device_id,
                )
                continue
        else:
            _LOGGER.error(
                "Device %s (%s) is cloud-only but Tuya Cloud is not available",
                device_name, device_id,
            )
            continue

        # Process any initial DPS data that came with the device list
        initial_dps = device.get("dps")
        if initial_dps and isinstance(initial_dps, dict):
            str_dps = {str(k): v for k, v in initial_dps.items()}
            coordinator._process_dps(str_dps)

        coordinators[device_id] = coordinator

    if not coordinators:
        _LOGGER.error("No Eufy Clean devices could be connected")
        return False

    hass.data[DOMAIN][entry.entry_id] = coordinators

    # Forward to platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        coordinators: dict[str, EufyCleanDataCoordinator] = hass.data[DOMAIN].pop(
            entry.entry_id, {}
        )
        for coordinator in coordinators.values():
            await coordinator.async_disconnect()

    return unload_ok
