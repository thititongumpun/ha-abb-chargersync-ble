"""Sign in to ChargerSync to fetch the charger's Bluetooth key, its charging history and the price set in the
app. The password is used only while signing in and not stored. Signing in again (re-authentication, or
"Reconfigure" on the entry) fetches all three again."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import bluetooth
from homeassistant.config_entries import (SOURCE_REAUTH, SOURCE_RECONFIGURE, ConfigEntry, ConfigFlow, ConfigFlowResult,
                                          OptionsFlow, OptionsFlowWithReload)
from homeassistant.const import CONF_ADDRESS, CONF_EMAIL, CONF_PASSWORD, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from . import cloud
from .const import CONF_PRICE, DEFAULT_SCAN_INTERVAL, DOMAIN
from .coordinator import hand_over
from .protocol import ProtocolError, advertised

_LOGGER = logging.getLogger(__name__)
USER_SCHEMA = vol.Schema({vol.Required(CONF_EMAIL): str, vol.Required(CONF_PASSWORD): str})


def _plain(number: str) -> str:
    """The charger advertises and authenticates with its number without hyphens."""
    return number.replace("-", "")


class ChargerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._auth = ""
        self._account: tuple[str, str] = ("", "")  # in memory until this flow ends, for one more sign-in if needed
        self._devices: list[dict] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ChargerOptionsFlow()

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        return await self.async_step_user()

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self.async_step_user()

    def _entry(self) -> ConfigEntry | None:
        """The entry being signed in again, or None during first setup."""
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        return self._get_reconfigure_entry() if self.source == SOURCE_RECONFIGURE else None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            try:
                self._account = (user_input[CONF_EMAIL], user_input[CONF_PASSWORD])
                self._auth = await cloud.login(session, *self._account)
                self._devices = await cloud.devices(session, self._auth)
            except cloud.CloudAuthError:
                errors["base"] = "invalid_auth"
            except cloud.CloudError:
                errors["base"] = "cannot_connect"
            else:
                if entry := self._entry():
                    self._devices = [d for d in self._devices if _plain(d["number"]) == entry.unique_id]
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
        entry = self._entry()
        await self.async_set_unique_id(number)
        if entry is None:
            self._abort_if_unique_id_configured()
        try:
            creds, history, price = await self._fetch(device)
        except cloud.CloudError:
            return self.async_abort(reason="cannot_connect")
        creds["device_number"] = number
        if entry is not None:
            if history:
                hand_over(self.hass, number, history)
            # The cloud's price replaces the one in the options; no price in the cloud leaves them alone.
            options = {**entry.options, **({CONF_PRICE: price} if price else {})}
            return self.async_update_reload_and_abort(
                entry, data_updates=creds, options=options, **({"reason": "import_failed"} if history is None else {}))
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
        if history:
            hand_over(self.hass, number, history)
        elif history is None:
            _LOGGER.warning("The charging history could not be fetched from the ChargerSync cloud. "
                            "To try again, choose Reconfigure on the charger's entry and sign in")
        # Not the serial number as a fallback: the title becomes the device name and part of every entity id.
        return self.async_create_entry(title=device["name"] or "ABB charger", data={CONF_ADDRESS: info.address, **creds},
                                       options={CONF_PRICE: price} if price else {})

    async def _fetch(self, device: dict) -> tuple[dict, list[dict] | None, float | None]:
        """The key, the charging history (None if it could not be fetched) and the price.

        Only a missing key raises. The account allows one sign-in at a time, so the phone app or another
        integration signing in ends ours part-way: the first such refusal signs in once more.
        """
        session, zone = async_get_clientsession(self.hass), dt_util.get_default_time_zone()
        steps = {
            "key": lambda: cloud.credentials(session, self._auth, device["id"], device["number"]),
            # The cloud gives session times without a zone: read as Home Assistant's, where the charger stands.
            "history": lambda: cloud.sessions(session, self._auth, device["id"], zone),
            "price": lambda: cloud.price(session, self._auth, device["id"]),
        }
        got: dict[str, Any] = {}
        again = False
        for name, step in steps.items():
            try:
                try:
                    got[name] = await step()
                except cloud.CloudAuthError:
                    if again:
                        raise
                    again = True
                    self._auth = await cloud.login(session, *self._account)
                    got[name] = await step()
            except cloud.CloudError:
                if name == "key":
                    raise
        return got["key"], got.get("history"), got.get("price")


class ChargerOptionsFlow(OptionsFlowWithReload):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = vol.Schema({vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL):
                             vol.All(vol.Coerce(int), vol.Range(min=30, max=3600)),
                             vol.Optional(CONF_PRICE): vol.All(vol.Coerce(float), vol.Range(min=0, max=1_000_000))})
        return self.async_show_form(
            step_id="init", data_schema=self.add_suggested_values_to_schema(schema, self.config_entry.options))
