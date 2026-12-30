"""Setup: sign in to ChargerSync once to fetch the charger's Bluetooth key. The password is not stored."""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import bluetooth
from homeassistant.config_entries import (SOURCE_REAUTH, ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow,
                                          OptionsFlowWithReload)
from homeassistant.const import CONF_ADDRESS, CONF_EMAIL, CONF_PASSWORD, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import cloud
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN
from .protocol import ProtocolError, advertised

USER_SCHEMA = vol.Schema({vol.Required(CONF_EMAIL): str, vol.Required(CONF_PASSWORD): str})


def _plain(number: str) -> str:
    """The charger advertises and authenticates with its number without hyphens."""
    return number.replace("-", "")


class ChargerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._auth = ""
        self._devices: list[dict] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ChargerOptionsFlow()

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        return await self.async_step_user()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            try:
                self._auth = await cloud.login(session, user_input[CONF_EMAIL], user_input[CONF_PASSWORD])
                self._devices = await cloud.devices(session, self._auth)
            except cloud.CloudAuthError:
                errors["base"] = "invalid_auth"
            except cloud.CloudError:
                errors["base"] = "cannot_connect"
            else:
                if self.source == SOURCE_REAUTH:
                    wanted = self._get_reauth_entry().unique_id
                    self._devices = [d for d in self._devices if _plain(d["number"]) == wanted]
                    if not self._devices:
                        return self.async_abort(reason="wrong_account")
                if not self._devices:
                    return self.async_abort(reason="no_devices")
                if len(self._devices) == 1:
                    return await self._finish(self._devices[0])
                return await self.async_step_device()
        return self.async_show_form(step_id="user", data_schema=USER_SCHEMA, errors=errors)

    async def async_step_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return await self._finish(next(d for d in self._devices if str(d["id"]) == user_input["device"]))
        choices = {str(d["id"]): d["name"] or d["number"] for d in self._devices}
        return self.async_show_form(step_id="device", data_schema=vol.Schema({vol.Required("device"): vol.In(choices)}))

    async def _finish(self, device: dict) -> ConfigFlowResult:
        number = _plain(device["number"])
        await self.async_set_unique_id(number)
        if self.source != SOURCE_REAUTH:
            self._abort_if_unique_id_configured()
        try:
            creds = await cloud.credentials(async_get_clientsession(self.hass), self._auth, device["id"], device["number"])
        except cloud.CloudError:
            return self.async_abort(reason="cannot_connect")
        creds["device_number"] = number
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates=creds)
        info = next((i for i in bluetooth.async_discovered_service_info(self.hass, connectable=True)
                     if _plain(i.name) == number), None)
        if info is None:
            return self.async_abort(reason="not_in_range")
        try:
            mode = advertised(info.manufacturer_data)[0]
        except ProtocolError:
            mode = None
        if mode != 1:
            return self.async_abort(reason="unsupported_mode")
        # Not the serial number as a fallback: the title becomes the device name and part of every entity id.
        return self.async_create_entry(title=device["name"] or "ABB charger", data={CONF_ADDRESS: info.address, **creds})


class ChargerOptionsFlow(OptionsFlowWithReload):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = vol.Schema({vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL):
                             vol.All(vol.Coerce(int), vol.Range(min=30, max=3600))})
        return self.async_show_form(
            step_id="init", data_schema=self.add_suggested_values_to_schema(schema, self.config_entry.options))
