"""Eufy Cloud API client for authentication, device discovery, and MQTT credentials."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import aiohttp

from ..const import (
    EUFY_CLIENT_ID,
    EUFY_CLIENT_ID_V1,
    EUFY_CLIENT_SECRET,
    EUFY_CLIENT_SECRET_V1,
    EUFY_CLOUD_DEVICE_LIST_URL,
    EUFY_DEVICE_LIST_URL,
    EUFY_LOGIN_URL,
    EUFY_LOGIN_URL_V1,
    EUFY_MQTT_CREDS_URL,
    EUFY_USER_CENTER_URL,
)

_LOGGER = logging.getLogger(__name__)


class EufyCleanApiError(Exception):
    """Base exception for Eufy API errors."""


class EufyAuthError(EufyCleanApiError):
    """Authentication failed."""


class EufyConnectionError(EufyCleanApiError):
    """Connection to Eufy servers failed."""


def _extract_nested(data: Any, key: str) -> Any:
    """Extract a value from data, checking both top-level and nested 'data' key."""
    if not isinstance(data, dict):
        return None
    # Check top-level first
    val = data.get(key)
    if val is not None:
        return val
    # Check nested under 'data'
    nested = data.get("data")
    if isinstance(nested, dict):
        return nested.get(key)
    return None


class EufyCleanApi:
    """Client for the Eufy Clean cloud API."""

    def __init__(
        self,
        username: str,
        password: str,
        openudid: str,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        """Initialize the API client."""
        self.username = username
        self.password = password
        self.openudid = openudid

        self._session = session
        self._own_session = session is None

        # Auth state
        self.access_token: str | None = None
        self.user_id: str | None = None
        self.user_center_token: str | None = None
        self.gtoken: str | None = None

        # MQTT credentials
        self.mqtt_credentials: dict[str, Any] | None = None

        # Device lists
        self.cloud_devices: list[dict[str, Any]] = []
        self.mqtt_devices: list[dict[str, Any]] = []

    @property
    def session(self) -> aiohttp.ClientSession:
        """Get or create the HTTP session."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
            self._own_session = True
        return self._session

    async def close(self) -> None:
        """Close the HTTP session if we own it."""
        if self._own_session and self._session and not self._session.closed:
            await self._session.close()

    def _common_headers(self) -> dict[str, str]:
        """Return common headers for Eufy API requests."""
        return {
            "category": "Home",
            "Accept": "*/*",
            "openudid": self.openudid,
            "Accept-Language": "en-US;q=1",
            "Content-Type": "application/json",
            "clientType": "1",
            "language": "en",
            "User-Agent": "EufyHome-iOS-2.14.0-6",
            "timezone": "America/New_York",
            "country": "US",
            "Connection": "keep-alive",
        }

    def _clean_api_headers(self) -> dict[str, str]:
        """Return headers for the Eufy Clean API endpoints."""
        return {
            "user-agent": "EufyHome-Android-3.1.3-753",
            "timezone": "America/New_York",
            "openudid": self.openudid,
            "language": "en",
            "country": "US",
            "os-version": "Android",
            "model-type": "PHONE",
            "app-name": "eufy_home",
            "x-auth-token": self.user_center_token or "",
            "gtoken": self.gtoken or "",
            "content-type": "application/json; charset=UTF-8",
        }

    async def _try_login(
        self, url: str, client_id: str, client_secret: str,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Attempt login against a single endpoint. Returns data or None."""
        async with self.session.post(
            url,
            headers=headers or self._common_headers(),
            json={
                "email": self.username,
                "password": self.password,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        ) as resp:
            try:
                data = await resp.json(content_type=None)
            except (json.JSONDecodeError, ValueError, Exception) as exc:
                text = await resp.text()
                _LOGGER.warning(
                    "Login response from %s is not valid JSON "
                    "(status=%s): %.500s (%s)",
                    url,
                    resp.status,
                    text,
                    exc,
                )
                return None

            _LOGGER.debug(
                "Login response from %s status=%s keys=%s",
                url,
                resp.status,
                list(data.keys()) if isinstance(data, dict) else type(data),
            )

            access_token = _extract_nested(data, "access_token")
            user_id = _extract_nested(data, "user_id")

            if resp.status != 200 or not access_token:
                msg = _extract_nested(data, "message") or "Unknown error"
                _LOGGER.warning(
                    "Login via %s failed (status=%s): %s", url, resp.status, msg
                )
                return None

            self.access_token = access_token
            self.user_id = user_id
            _LOGGER.debug("Login successful via %s, user_id=%s", url, self.user_id)
            return data

    async def login(self) -> dict[str, Any]:
        """Login to Eufy, trying the v2 endpoint first then falling back to v1."""
        _LOGGER.debug("Logging in to Eufy as %s", self.username)

        # v2 endpoint uses minimal headers per the current Eufy app API
        v2_headers = {
            "category": "Health",
            "Content-Type": "application/json",
        }

        endpoints = [
            (EUFY_LOGIN_URL, EUFY_CLIENT_ID, EUFY_CLIENT_SECRET, v2_headers),
            (EUFY_LOGIN_URL_V1, EUFY_CLIENT_ID_V1, EUFY_CLIENT_SECRET_V1, None),
        ]

        last_err: Exception | None = None
        for url, client_id, client_secret, headers in endpoints:
            try:
                data = await self._try_login(url, client_id, client_secret, headers)
                if data is not None:
                    return data
            except aiohttp.ClientError as err:
                _LOGGER.warning("Connection error during login via %s: %s", url, err)
                last_err = err

        if last_err is not None:
            raise EufyConnectionError(f"Connection failed: {last_err}") from last_err
        raise EufyAuthError(
            "Login failed on all endpoints. Check your email and password."
        )

    async def get_user_info(self) -> dict[str, Any]:
        """Get user center info (required for MQTT/Clean API auth)."""
        if not self.access_token:
            raise EufyCleanApiError("Not logged in")

        headers = {
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "user-agent": "EufyHome-Android-3.1.3-753",
            "timezone": "America/New_York",
            "category": "Home",
            "token": self.access_token,
            "openudid": self.openudid,
            "clienttype": "2",
            "language": "en",
            "country": "US",
        }

        try:
            async with self.session.get(
                EUFY_USER_CENTER_URL, headers=headers
            ) as resp:
                data = await resp.json(content_type=None)
                _LOGGER.debug(
                    "User center info response status=%s full_response=%s",
                    resp.status,
                    data,
                )

                # user_center_id and user_center_token may be top-level
                # or nested under a 'data' key
                user_center_id = _extract_nested(data, "user_center_id")
                user_center_token = _extract_nested(data, "user_center_token")

                if not user_center_id:
                    _LOGGER.error(
                        "No user_center_id found in response. "
                        "Keys at top level: %s",
                        list(data.keys()) if isinstance(data, dict) else "N/A",
                    )
                    raise EufyCleanApiError(
                        "Failed to get user center info - no user_center_id"
                    )

                self.user_center_token = user_center_token
                self.gtoken = hashlib.md5(
                    str(user_center_id).encode()
                ).hexdigest()

                _LOGGER.debug(
                    "User center info OK: user_center_id=%s, "
                    "user_center_token=%s, gtoken=%s",
                    user_center_id,
                    "SET" if self.user_center_token else "MISSING",
                    self.gtoken,
                )

                if not self.user_center_token:
                    _LOGGER.warning(
                        "user_center_token is missing from response! "
                        "Clean API calls will likely fail. Full response: %s",
                        data,
                    )

                return data

        except aiohttp.ClientError as err:
            raise EufyConnectionError(f"Connection failed: {err}") from err

    async def get_mqtt_credentials(self) -> dict[str, Any]:
        """Get MQTT broker credentials for device communication."""
        if not self.user_center_token:
            _LOGGER.warning(
                "Skipping MQTT credentials - no user_center_token available"
            )
            return {}

        try:
            async with self.session.post(
                EUFY_MQTT_CREDS_URL,
                headers=self._clean_api_headers(),
                json={},
            ) as resp:
                data = await resp.json(content_type=None)
                _LOGGER.debug(
                    "MQTT credentials response status=%s keys=%s",
                    resp.status,
                    list(data.keys()) if isinstance(data, dict) else type(data),
                )

                # Result may be at top level or nested under 'data'
                result = data
                if isinstance(data, dict) and "data" in data:
                    inner = data["data"]
                    if isinstance(inner, dict) and inner.get("endpoint_addr"):
                        result = inner

                if not isinstance(result, dict) or not result.get("endpoint_addr"):
                    _LOGGER.error(
                        "Invalid MQTT credentials response (no endpoint_addr): %s",
                        data,
                    )
                    return {}

                self.mqtt_credentials = result
                _LOGGER.debug(
                    "MQTT credentials OK: endpoint=%s",
                    result.get("endpoint_addr"),
                )
                return result

        except aiohttp.ClientError as err:
            raise EufyConnectionError(f"Connection failed: {err}") from err

    async def get_cloud_device_list(self) -> list[dict[str, Any]]:
        """Get general cloud device list (for model info and fallback discovery)."""
        if not self.access_token:
            raise EufyCleanApiError("Not logged in")

        headers = {
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "user-agent": "EufyHome-Android-3.1.3-753",
            "timezone": "America/New_York",
            "category": "Home",
            "token": self.access_token,
            "openudid": self.openudid,
            "clienttype": "2",
            "language": "en",
            "country": "US",
        }

        try:
            async with self.session.get(
                EUFY_CLOUD_DEVICE_LIST_URL, headers=headers
            ) as resp:
                data = await resp.json(content_type=None)
                _LOGGER.debug(
                    "Cloud device list response status=%s keys=%s",
                    resp.status,
                    list(data.keys()) if isinstance(data, dict) else type(data),
                )

                # Devices may be at top level or nested
                devices = _extract_nested(data, "devices")
                if not isinstance(devices, list):
                    # Try items/items_list as alternative keys
                    devices = _extract_nested(data, "items") or []

                devices = [d for d in devices if isinstance(d, dict)]

                _LOGGER.debug(
                    "Found %d cloud devices: %s",
                    len(devices),
                    [d.get("id", d.get("device_sn", "?")) for d in devices],
                )
                self.cloud_devices = devices
                return devices

        except aiohttp.ClientError as err:
            raise EufyConnectionError(f"Connection failed: {err}") from err

    async def get_mqtt_device_list(self) -> list[dict[str, Any]]:
        """Get MQTT-connected device list from Eufy Clean API."""
        if not self.user_center_token:
            _LOGGER.warning(
                "Skipping MQTT device list - no user_center_token available"
            )
            return []

        try:
            async with self.session.post(
                EUFY_DEVICE_LIST_URL,
                headers=self._clean_api_headers(),
                json={"attribute": 3},
            ) as resp:
                data = await resp.json(content_type=None)
                _LOGGER.debug(
                    "MQTT device list response status=%s full_response=%s",
                    resp.status,
                    data,
                )

                # Check for API-level error codes
                if isinstance(data, dict):
                    code = data.get("code")
                    if code is not None and code != 0:
                        _LOGGER.error(
                            "MQTT device list API error: code=%s msg=%s",
                            code,
                            data.get("msg", "unknown"),
                        )

                # Extract devices - may be nested
                result = data
                if isinstance(data, dict) and "data" in data:
                    inner = data["data"]
                    if isinstance(inner, dict):
                        result = inner

                device_array = []
                devices_list = result.get("devices") if isinstance(result, dict) else None

                if devices_list and isinstance(devices_list, list):
                    for device_obj in devices_list:
                        if isinstance(device_obj, dict):
                            # Device data may be nested under 'device' key
                            device = device_obj.get("device", device_obj)
                            if isinstance(device, dict):
                                device_array.append(device)

                _LOGGER.debug(
                    "Found %d MQTT devices: %s",
                    len(device_array),
                    [d.get("device_sn", "?") for d in device_array],
                )
                self.mqtt_devices = device_array
                return device_array

        except aiohttp.ClientError as err:
            raise EufyConnectionError(f"Connection failed: {err}") from err

    def _build_device_entry(self, device: dict[str, Any]) -> dict[str, Any]:
        """Build a normalized device entry from raw device data."""
        # Try multiple key names for device serial
        device_sn = (
            device.get("device_sn")
            or device.get("id")
            or device.get("devId")
            or device.get("device_id")
            or ""
        )

        # Try multiple key names for product code / model
        product_code = ""
        product = device.get("product", {})
        if isinstance(product, dict):
            product_code = product.get("product_code", "")[:5]
        if not product_code:
            product_code = (
                device.get("product_code", "")[:5]
                or device.get("device_model", "")[:5]
                or (device_sn[:5] if device_sn else "")
            )

        # Try multiple key names for device name
        device_name = (
            device.get("alias_name")
            or device.get("device_name")
            or device.get("name")
            or f"Eufy Vacuum {device_sn}"
        )

        # Determine API type from DPS keys (if available)
        dps = device.get("dps", {})
        if not isinstance(dps, dict):
            dps = {}
        novel_keys = {"152", "153", "154", "158", "160", "163", "167", "168", "173", "177"}
        api_type = "novel" if any(k in dps for k in novel_keys) else "legacy"

        # Check appliance type (for filtering non-vacuum devices from cloud list)
        appliance = ""
        if isinstance(product, dict):
            appliance = product.get("appliance", "")

        return {
            "device_id": device_sn,
            "device_model": product_code,
            "device_name": device_name,
            "api_type": api_type,
            "mqtt": True,
            "dps": dps,
            "member": device.get("member", {}),
            "appliance": appliance,
        }

    async def init(self) -> dict[str, Any]:
        """Full initialization: login, get user info, MQTT creds, and devices."""
        _LOGGER.debug("Starting Eufy Clean API init for %s", self.username)

        await self.login()
        await self.get_user_info()

        # Get MQTT credentials (may fail if user_center_token is missing)
        mqtt_credentials = await self.get_mqtt_credentials()

        # Get device lists from both sources
        cloud_devices: list[dict] = []
        mqtt_devices: list[dict] = []

        try:
            cloud_devices = await self.get_cloud_device_list()
        except Exception:
            _LOGGER.debug("Cloud device list fetch failed (non-critical)", exc_info=True)

        try:
            mqtt_devices = await self.get_mqtt_device_list()
        except Exception:
            _LOGGER.debug("MQTT device list fetch failed", exc_info=True)

        _LOGGER.debug(
            "Device discovery: %d cloud devices, %d MQTT devices",
            len(cloud_devices),
            len(mqtt_devices),
        )

        # Build enriched device list from MQTT devices (primary)
        enriched_devices: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for device in mqtt_devices:
            entry = self._build_device_entry(device)
            device_id = entry["device_id"]
            if not device_id or device_id in seen_ids:
                continue

            # Enrich with cloud device info if available
            for cloud_dev in cloud_devices:
                cloud_id = cloud_dev.get("id") or cloud_dev.get("device_sn", "")
                if cloud_id == device_id:
                    cloud_entry = self._build_device_entry(cloud_dev)
                    if not entry["device_model"] and cloud_entry["device_model"]:
                        entry["device_model"] = cloud_entry["device_model"]
                    if entry["device_name"].startswith("Eufy Vacuum") and cloud_entry["device_name"]:
                        entry["device_name"] = cloud_entry["device_name"]
                    break

            seen_ids.add(device_id)
            enriched_devices.append(entry)

        # Fallback: if no MQTT devices found, use cloud devices that are vacuums
        if not enriched_devices and cloud_devices:
            _LOGGER.warning(
                "No MQTT devices found - falling back to cloud device list. "
                "Your vacuum may only support limited cloud control."
            )
            for device in cloud_devices:
                entry = self._build_device_entry(device)
                device_id = entry["device_id"]
                if not device_id or device_id in seen_ids:
                    continue

                # Filter to cleaning appliances only
                appliance = entry.get("appliance", "")
                product = device.get("product", {})
                category = ""
                if isinstance(product, dict):
                    category = product.get("category", "")

                # Include if appliance is Cleaning, or product_code starts with T
                # (Eufy vacuum model codes start with T)
                is_vacuum = (
                    appliance == "Cleaning"
                    or category == "Cleaning"
                    or entry["device_model"].startswith("T")
                )

                if is_vacuum:
                    entry["mqtt"] = False  # Cloud-only device
                    seen_ids.add(device_id)
                    enriched_devices.append(entry)

        _LOGGER.debug(
            "Final device list: %d devices: %s",
            len(enriched_devices),
            [(d["device_id"], d["device_name"], d["device_model"]) for d in enriched_devices],
        )

        return {
            "mqtt_credentials": mqtt_credentials,
            "devices": enriched_devices,
        }
