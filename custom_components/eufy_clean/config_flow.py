"""Config flow for Eufy Clean integration."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api.eufy_api import EufyAuthError, EufyCleanApi, EufyConnectionError
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_GTOKEN,
    CONF_LOCAL_IP,
    CONF_MQTT_CREDENTIALS,
    CONF_OPENUDID,
    CONF_USER_CENTER_TOKEN,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


class EufyCleanConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Eufy Clean."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._username: str = ""
        self._password: str = ""
        self._devices: list[dict[str, Any]] = []
        self._api_data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> EufyCleanOptionsFlow:
        """Get the options flow for this handler."""
        return EufyCleanOptionsFlow(config_entry)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step: collect Eufy credentials."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._username = user_input[CONF_USERNAME]
            self._password = user_input[CONF_PASSWORD]

            # Check if already configured
            await self.async_set_unique_id(self._username.lower())
            self._abort_if_unique_id_configured()

            # Try to login and discover devices
            session = async_get_clientsession(self.hass)
            openudid = hashlib.md5(
                self._username.encode()
            ).hexdigest()

            api = EufyCleanApi(
                username=self._username,
                password=self._password,
                openudid=openudid,
                session=session,
            )

            try:
                result = await api.init()

                devices = result.get("devices", [])
                mqtt_creds = result.get("mqtt_credentials", {})

                if not devices:
                    errors["base"] = "no_devices"
                else:
                    # Store data for the next step
                    self._devices = devices
                    self._api_data = {
                        CONF_USERNAME: self._username,
                        CONF_PASSWORD: self._password,
                        CONF_OPENUDID: openudid,
                        CONF_ACCESS_TOKEN: api.access_token,
                        CONF_USER_CENTER_TOKEN: api.user_center_token,
                        CONF_GTOKEN: api.gtoken,
                        CONF_MQTT_CREDENTIALS: mqtt_creds,
                        "user_id": api.user_id,
                        "devices": [
                            {
                                "device_id": d["device_id"],
                                "device_model": d["device_model"],
                                "device_name": d["device_name"],
                                "api_type": d["api_type"],
                                "mqtt": d.get("mqtt", True),
                            }
                            for d in devices
                        ],
                    }

                    # Check if any devices are cloud-only (need local IP option)
                    has_cloud_only = any(
                        not d.get("mqtt", True) for d in devices
                    )

                    if has_cloud_only:
                        # Show network config step for local IP
                        return await self.async_step_network()

                    # All devices use MQTT -- skip network step
                    return self.async_create_entry(
                        title=self._make_title(),
                        data=self._api_data,
                    )

            except EufyAuthError:
                errors["base"] = "invalid_auth"
            except EufyConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error during setup")
                errors["base"] = "unknown"

        return self.async_show_form(
            step_id="user",
            data_schema=USER_SCHEMA,
            errors=errors,
        )

    async def async_step_network(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the network configuration step: optional local IP."""
        errors: dict[str, str] = {}

        if user_input is not None:
            local_ip = user_input.get(CONF_LOCAL_IP, "").strip()

            # Validate the IP if provided
            if local_ip:
                import ipaddress

                try:
                    addr = ipaddress.ip_address(local_ip)
                    if not addr.is_private:
                        errors[CONF_LOCAL_IP] = "not_local_ip"
                except ValueError:
                    errors[CONF_LOCAL_IP] = "invalid_ip"

            if not errors:
                # Store local IP in config data
                if local_ip:
                    self._api_data[CONF_LOCAL_IP] = local_ip
                    _LOGGER.info("User provided local IP: %s", local_ip)

                return self.async_create_entry(
                    title=self._make_title(),
                    data=self._api_data,
                )

        # Build list of discovered devices for the description
        device_names = [
            f"{d['device_name']} ({d['device_model']})"
            for d in self._devices
        ]
        description_placeholders = {
            "devices": ", ".join(device_names),
        }

        network_schema = vol.Schema(
            {
                vol.Optional(CONF_LOCAL_IP, default=""): str,
            }
        )

        return self.async_show_form(
            step_id="network",
            data_schema=network_schema,
            errors=errors,
            description_placeholders=description_placeholders,
        )

    def _make_title(self) -> str:
        """Build the config entry title from discovered devices."""
        device_names = [d["device_name"] for d in self._devices]
        return f"Eufy Clean ({', '.join(device_names)})"


class EufyCleanOptionsFlow(OptionsFlow):
    """Handle options for Eufy Clean (allows updating local IP)."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize options flow."""
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the options step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            local_ip = user_input.get(CONF_LOCAL_IP, "").strip()

            # Validate the IP if provided
            if local_ip:
                import ipaddress

                try:
                    addr = ipaddress.ip_address(local_ip)
                    if not addr.is_private:
                        errors[CONF_LOCAL_IP] = "not_local_ip"
                except ValueError:
                    errors[CONF_LOCAL_IP] = "invalid_ip"

            if not errors:
                # Update the config entry data with the new IP
                new_data = dict(self._config_entry.data)
                if local_ip:
                    new_data[CONF_LOCAL_IP] = local_ip
                elif CONF_LOCAL_IP in new_data:
                    del new_data[CONF_LOCAL_IP]

                self.hass.config_entries.async_update_entry(
                    self._config_entry, data=new_data
                )

                # Trigger a reload so the new IP takes effect
                await self.hass.config_entries.async_reload(
                    self._config_entry.entry_id
                )

                return self.async_create_entry(title="", data={})

        # Show current local IP if configured
        current_ip = self._config_entry.data.get(CONF_LOCAL_IP, "")

        options_schema = vol.Schema(
            {
                vol.Optional(CONF_LOCAL_IP, default=current_ip): str,
            }
        )

        return self.async_show_form(
            step_id="init",
            data_schema=options_schema,
            errors=errors,
        )
