"""Polls the charger: one short Bluetooth connection per update."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import AuthFailed, Credentials, run
from .const import (CONF_DEVICE_NUMBER, CONF_INFO, CONF_KEY, CONF_USER_ID, DEFAULT_SCAN_INTERVAL, DOMAIN,
                    NOTIFY_UUID, WRITE_UUID)
from .protocol import ProtocolError, advertised

_LOGGER = logging.getLogger(__name__)


class ChargerCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=timedelta(
            seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)))
        data = entry.data
        self.address: str = data[CONF_ADDRESS]
        self._creds = Credentials(data[CONF_DEVICE_NUMBER], data[CONF_USER_ID],
                                  bytes.fromhex(data[CONF_KEY]), bytes.fromhex(data[CONF_INFO]))
        self._lock = asyncio.Lock()  # the charger accepts one connection; polls and writes take turns

    async def _async_update_data(self) -> dict:
        return await self._session()

    async def async_set_limit(self, amps: int) -> None:
        try:
            data = await self._session(amps)
        except ConfigEntryAuthFailed as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(str(err)) from err
        except UpdateFailed as err:
            raise HomeAssistantError(str(err)) from err
        self.async_set_updated_data(data)

    async def _session(self, amps: int | None = None) -> dict:
        async with self._lock:
            info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
            if info is None:
                raise UpdateFailed("Charger is not in Bluetooth range")
            try:
                mode, version = advertised(info.manufacturer_data)
                if mode != 1:
                    raise ProtocolError("charger does not advertise encrypted mode 1")
                client = await establish_connection(BleakClientWithServiceCache, info.device, DOMAIN)
                try:
                    inbox: asyncio.Queue[bytes] = asyncio.Queue()
                    await client.start_notify(NOTIFY_UUID, lambda _, data: inbox.put_nowait(bytes(data)))
                    char = client.services.get_characteristic(WRITE_UUID)
                    if char is None:
                        raise ProtocolError("charger has no ChargerSync write characteristic")
                    chunk = min(253, char.max_write_without_response_size)
                    return await run(lambda part: client.write_gatt_char(char, part, response=False),
                                     inbox, chunk, self._creds, version, amps)
                finally:
                    await client.disconnect()
            except AuthFailed as err:
                raise ConfigEntryAuthFailed("The charger no longer accepts the stored key") from err
            except ProtocolError as err:
                raise UpdateFailed(str(err)) from err
            except TimeoutError as err:
                raise UpdateFailed("Charger did not answer in time") from err
            except BleakError as err:
                # Busy with the phone app, out of range, or the adapter failed. The next poll retries.
                raise UpdateFailed(f"Bluetooth connection failed ({type(err).__name__})") from err
