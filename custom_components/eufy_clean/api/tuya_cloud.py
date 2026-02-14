"""Tuya Cloud API client for controlling Tuya-based Eufy vacuums.

Ported from martijnpoppen/eufy-clean src/lib/TuyaCloud.js and src/api/TuyaCloudApi.ts.
Used for devices that appear in the cloud device list but NOT in the MQTT device list
(i.e., Tuya-based devices like T2272, G30+, G40+, etc.).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import secrets
import time
import uuid
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

# Tuya API credentials (from Eufy's app configuration)
TUYA_KEY = "yx5v9uc3ef9wg3v9atje"
TUYA_SECRET = "s8x78u7xwymasd9kqa7a73pjhxqsedaj"
TUYA_SECRET2 = "cepev5pfnhua4dkqkdpmnrdxx378mpjr"
TUYA_CERT_SIGN = "A"
TUYA_API_ET_VERSION = "0.0.1"

# AES key and IV for loginEx UID encryption (hardcoded in the app)
_AES_KEY = bytes([36, 78, 109, 138, 86, 172, 135, 145, 36, 67, 45, 139, 108, 188, 162, 196])
_AES_IV = bytes([119, 36, 86, 242, 167, 102, 76, 243, 57, 44, 53, 151, 233, 62, 87, 71])

# Region to endpoint mapping
TUYA_ENDPOINTS = {
    "AZ": "https://a1.tuyaus.com/api.json",
    "US": "https://a1.tuyaus.com/api.json",
    "AY": "https://a1.tuyacn.com/api.json",
    "EU": "https://a1.tuyaeu.com/api.json",
    "IN": "https://a1.tuyain.com/api.json",
}

# Sign keys (order matters for signature generation)
_SIGN_KEYS = [
    "a", "v", "lat", "lon", "lang", "deviceId", "imei", "imsi",
    "appVersion", "ttid", "isH5", "h5Token", "os", "clientId",
    "postData", "time", "requestId", "n4h5", "sid", "sp", "et",
]


def _md5(data: str) -> str:
    """Return MD5 hex digest of a string."""
    return hashlib.md5(data.encode("utf-8")).hexdigest()


def _mobile_hash(data: str) -> str:
    """Tuya's custom MD5 hash with rearranged segments."""
    h = _md5(data)
    return h[8:16] + h[0:8] + h[24:32] + h[16:24]


def _aes_encrypt_uid(uid: str) -> str:
    """AES-128-CBC encrypt the UID for loginEx, return uppercase hex."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    padding_size = 16 * math.ceil(len(uid) / 16)
    filled_uid = uid.rjust(padding_size, "0")

    cipher = Cipher(algorithms.AES(_AES_KEY), modes.CBC(_AES_IV))
    encryptor = cipher.encryptor()
    encrypted = encryptor.update(filled_uid.encode("utf-8"))
    return encrypted.hex().upper()


def _rsa_encrypt_raw(plaintext: bytes, n_str: str, e: int) -> str:
    """Raw RSA encryption (no padding) - matches NodeRSA with RSA_NO_PADDING.

    The public key modulus from Tuya is a decimal string (~309 digits for 1024-bit).
    """
    # Tuya returns the RSA modulus as a decimal string
    try:
        n_int = int(n_str)  # Decimal
    except ValueError:
        # Fallback: try hex
        n_int = int(n_str, 16)

    plaintext_int = int.from_bytes(plaintext, "big")
    ciphertext_int = pow(plaintext_int, e, n_int)
    key_len = (n_int.bit_length() + 7) // 8
    ciphertext_bytes = ciphertext_int.to_bytes(key_len, "big")
    return ciphertext_bytes.hex()


class TuyaCloudError(Exception):
    """Tuya Cloud API error."""

    def __init__(self, code: str = "", message: str = "") -> None:
        self.code = code
        super().__init__(f"Tuya error {code}: {message}")


class TuyaCloudApi:
    """Tuya Cloud API client for Eufy device control."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        region: str = "EU",
    ) -> None:
        """Initialize the Tuya Cloud API client."""
        self._session = session
        self.region = region
        self.endpoint = TUYA_ENDPOINTS.get(region, TUYA_ENDPOINTS["EU"])
        self.sid: str | None = None
        self.device_id = secrets.token_hex(22)  # Random 44-char hex device ID

        # HMAC key for request signing
        self._hmac_key = f"{TUYA_CERT_SIGN}_{TUYA_SECRET2}_{TUYA_SECRET}"

        # Cached group ID to avoid re-fetching location list every poll
        self._cached_gid: str | None = None

    async def request(
        self,
        action: str,
        data: dict[str, Any] | None = None,
        gid: str | None = None,
        version: str = "1.0",
        requires_sid: bool = True,
    ) -> Any:
        """Send a request to the Tuya Cloud API."""
        if requires_sid and not self.sid:
            raise TuyaCloudError("NO_SID", "Must login first")

        now = int(time.time())

        params: dict[str, Any] = {
            "a": action,
            "deviceId": self.device_id,
            "sdkVersion": "3.0.0cAnker",
            "os": "Android",
            "lang": "en",
            "appVersion": "3.8.5",
            "v": version,
            "clientId": TUYA_KEY,
            "time": now,
            "et": TUYA_API_ET_VERSION,
            "ttid": "android",
            "appRnVersion": "5.11",
            "platform": "Android",
            "requestId": str(uuid.uuid4()),
        }

        if data is not None:
            params["postData"] = json.dumps(data)
        if gid is not None:
            params["gid"] = gid
        if requires_sid and self.sid:
            params["sid"] = self.sid

        # Generate HMAC-SHA256 signature
        # Must iterate in alphabetically sorted key order (matching JS sortObject),
        # but only include keys that are in the sign key list
        sign_keys_set = set(_SIGN_KEYS)
        sign_parts: list[str] = []
        for key in sorted(params.keys()):
            if key not in sign_keys_set:
                continue
            val = params.get(key)
            if val is None or val == "":
                continue
            if key == "postData":
                sign_parts.append(f"postData={_mobile_hash(str(val))}")
            else:
                sign_parts.append(f"{key}={val}")

        sign_string = "||".join(sign_parts)
        signature = hmac.new(
            self._hmac_key.encode("utf-8"),
            sign_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        params["sign"] = signature

        _LOGGER.debug("Tuya request: action=%s", action)

        try:
            async with self._session.get(
                self.endpoint,
                params=params,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                body = await resp.text()
                result = json.loads(body)

                _LOGGER.debug(
                    "Tuya response: action=%s success=%s",
                    action,
                    result.get("success"),
                )

                if not result.get("success", False):
                    error_code = result.get("errorCode", "UNKNOWN")
                    error_msg = result.get("errorMsg", "Unknown error")
                    _LOGGER.error(
                        "Tuya API error: action=%s code=%s msg=%s",
                        action,
                        error_code,
                        error_msg,
                    )
                    raise TuyaCloudError(error_code, error_msg)

                return result.get("result")

        except aiohttp.ClientError as err:
            _LOGGER.error("Tuya request failed: %s", err)
            raise TuyaCloudError("CONNECTION", str(err)) from err

    async def login_ex(
        self,
        username: str,
        password: str,
        user_id: str,
    ) -> str:
        """Login using the enhanced loginEx flow (RSA + AES encrypted password).

        Args:
            username: Eufy account email
            password: Eufy account password
            user_id: Eufy user ID (from Eufy login response)

        Returns:
            Session ID (sid)
        """
        uid = f"eh-{user_id}"
        _LOGGER.debug("Tuya loginEx for uid=%s region=%s", uid, self.region)

        # Step 1: Get token and RSA public key
        token_result = await self.request(
            action="tuya.m.user.uid.token.create",
            data={"countryCode": self.region, "uid": uid},
            requires_sid=False,
        )

        if not token_result:
            raise TuyaCloudError("NO_TOKEN", "Token creation returned empty")

        public_key = token_result.get("publicKey", "")
        exponent = int(token_result.get("exponent", 65537))
        token = token_result.get("token", "")

        _LOGGER.debug(
            "Got Tuya token, public key length=%d, exponent=%d, token=%s...",
            len(public_key),
            exponent,
            token[:8] if token else "EMPTY",
        )

        # Step 2: Encrypt the UID with AES and hash it
        encrypted_uid_hex = _aes_encrypt_uid(uid)
        md5_of_encrypted = _md5(encrypted_uid_hex)
        _LOGGER.debug(
            "loginEx crypto: uid=%s, padded_uid_len=%d, aes_hex_len=%d, md5=%s...",
            uid,
            16 * math.ceil(len(uid) / 16),
            len(encrypted_uid_hex),
            md5_of_encrypted[:8],
        )

        # Step 3: RSA encrypt the MD5 hash (raw, no padding)
        encrypted_pass = _rsa_encrypt_raw(
            md5_of_encrypted.encode("utf-8"),
            public_key,
            exponent,
        )
        _LOGGER.debug("loginEx RSA encrypted pass length=%d", len(encrypted_pass))

        # Step 4: Login with encrypted password
        login_result = await self.request(
            action="tuya.m.user.uid.password.login",
            data={
                "countryCode": self.region,
                "uid": uid,
                "createGroup": True,
                "passwd": encrypted_pass,
                "ifencrypt": 1,
                "options": {"group": 1},
                "token": token,
            },
            requires_sid=False,
        )

        if not login_result:
            raise TuyaCloudError("LOGIN_FAILED", "Login returned empty result")

        # Update endpoint if server tells us to
        domain = login_result.get("domain", {})
        if isinstance(domain, dict):
            new_url = domain.get("mobileApiUrl")
            new_region = domain.get("regionCode")
            if new_url and not self.endpoint.startswith(new_url):
                _LOGGER.debug(
                    "Tuya endpoint change: %s -> %s/api.json (region=%s)",
                    self.endpoint,
                    new_url,
                    new_region,
                )
                self.endpoint = f"{new_url}/api.json"
                if new_region:
                    self.region = new_region

        self.sid = login_result.get("sid", "")
        _LOGGER.debug("Tuya loginEx successful, sid=%s...", self.sid[:8] if self.sid else "EMPTY")
        return self.sid

    async def get_device_list(self) -> list[dict[str, Any]]:
        """Get all devices from Tuya Cloud (own + shared).

        Caches the group ID after first call to save one API request per poll.
        """
        all_devices: list[dict[str, Any]] = []

        # Use cached group ID if available to skip the location list call
        gid = self._cached_gid
        if not gid:
            groups = await self.request(action="tuya.m.location.list")
            _LOGGER.debug("Tuya location list: %s", groups)

            if isinstance(groups, list):
                for group in groups:
                    candidate = group.get("groupId", "")
                    if candidate:
                        group_name = group.get("name", "")
                        _LOGGER.debug("Tuya group: %s (gid=%s)", group_name, candidate)
                        gid = str(candidate)
                        self._cached_gid = gid
                        break  # Use first group (matches Tuya SDK behavior)

        if not gid:
            _LOGGER.warning("No Tuya groups found")
            return all_devices

        # Fetch devices for the group (1 API call)
        try:
            devices = await self.request(
                action="tuya.m.my.group.device.list",
                gid=gid,
            )
            if isinstance(devices, list):
                for d in devices:
                    _LOGGER.debug(
                        "Tuya device: devId=%s name=%s productId=%s localKey=%s ip=%s dps_keys=%s",
                        d.get("devId", "?"),
                        d.get("name", "?"),
                        d.get("productId", "?"),
                        d.get("localKey", "?")[:8] + "..." if d.get("localKey") else "MISSING",
                        d.get("ip", "?"),
                        list(d.get("dps", {}).keys()) if isinstance(d.get("dps"), dict) else "none",
                    )
                all_devices.extend(devices)
        except TuyaCloudError as err:
            _LOGGER.debug("Failed to get devices for group %s: %s", gid, err)

        # Fetch shared devices (1 API call)
        try:
            shared = await self.request(
                action="tuya.m.my.shared.device.list",
            )
            if isinstance(shared, list):
                all_devices.extend(shared)
        except TuyaCloudError as err:
            _LOGGER.debug("Failed to get shared devices: %s", err)

        _LOGGER.debug("Tuya found %d total devices", len(all_devices))
        return all_devices

    async def get_device(self, device_id: str) -> dict[str, Any] | None:
        """Get a specific device by ID from Tuya Cloud.

        Returns full device dict including localKey, ip, dps, etc.
        """
        devices = await self.get_device_list()
        for device in devices:
            if device.get("devId") == device_id:
                return device
        return None

    async def get_device_local_info(self, device_id: str) -> dict[str, Any] | None:
        """Get the local connection info for a device.

        Returns:
            Dict with 'local_key', 'ip', 'version' or None if not found.
        """
        device = await self.get_device(device_id)
        if not device:
            return None

        local_key = device.get("localKey", "")
        ip = device.get("ip", "")
        version = device.get("pv", "3.3")  # Protocol version, default 3.3

        if not local_key:
            _LOGGER.warning("No localKey found for device %s", device_id)
            return None

        _LOGGER.debug(
            "Device local info: id=%s ip=%s version=%s localKey=%s...",
            device_id,
            ip,
            version,
            local_key[:8] if local_key else "NONE",
        )

        return {
            "local_key": local_key,
            "ip": ip,
            "version": version,
            "dev_id": device_id,
        }

    async def send_command(
        self, device_id: str, dps: dict[str, Any]
    ) -> None:
        """Send a DPS command to a device via Tuya Cloud.

        Args:
            device_id: Tuya device ID
            dps: DPS key-value pairs to publish
        """
        _LOGGER.debug("Tuya send_command to %s: %s", device_id, dps)
        await self.request(
            action="tuya.m.device.dp.publish",
            data={
                "devId": device_id,
                "gwId": device_id,
                "dps": dps,
            },
        )

    async def poll_device(self, device_id: str) -> dict[str, Any]:
        """Poll a device for its current DPS state.

        Returns:
            The device's current DPS dict, or empty dict if not found.
        """
        device = await self.get_device(device_id)
        if device and isinstance(device, dict):
            dps = device.get("dps", {})
            return dps if isinstance(dps, dict) else {}
        return {}


async def create_tuya_client(
    session: aiohttp.ClientSession,
    username: str,
    password: str,
    user_id: str,
) -> TuyaCloudApi | None:
    """Create and login a Tuya Cloud API client, trying EU then US regions.

    Returns:
        A logged-in TuyaCloudApi instance, or None if login failed.
    """
    for region in ("EU", "US"):
        try:
            client = TuyaCloudApi(session=session, region=region)
            await client.login_ex(username, password, user_id)
            _LOGGER.info("Tuya Cloud login successful (region=%s)", region)
            return client
        except TuyaCloudError as err:
            _LOGGER.debug("Tuya login failed for region %s: %s", region, err)
        except Exception:
            _LOGGER.debug("Tuya login error for region %s", region, exc_info=True)

    _LOGGER.error("Tuya Cloud login failed for all regions")
    return None
