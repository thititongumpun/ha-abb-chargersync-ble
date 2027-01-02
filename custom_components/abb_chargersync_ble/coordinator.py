"""Polls the charger: one short Bluetooth connection per update."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .client import AuthFailed, Credentials, run
from .const import (CONF_DEVICE_NUMBER, CONF_INFO, CONF_KEY, CONF_PRICE, CONF_USER_ID, DEFAULT_SCAN_INTERVAL, DOMAIN,
                    NOTIFY_UUID, WRITE_UUID)
from .protocol import ProtocolError, advertised
from .sessions import merge, restore, summary

_LOGGER = logging.getLogger(__name__)
# How often to look for a charger that is out of reach. A look in Home Assistant's own list, not a connection.
LOOK_AGAIN = timedelta(seconds=30)


class OutOfReach(UpdateFailed):
    """Home Assistant's Bluetooth does not see the charger: switched off, too far, or held by the phone app."""


def session_store(hass: HomeAssistant, entry: ConfigEntry) -> Store[dict[str, dict]]:
    """The log of finished charging sessions. The charger itself keeps only the most recent ones."""
    return Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")


def hand_over(hass: HomeAssistant, number: str, sessions: list[dict]) -> None:
    """Keep sessions fetched while signing in until the charger's entry (re)loads and merges them into its log.

    In memory only, because a new entry has no id, and so no stored log, while the owner is still signing in.
    """
    hass.data.setdefault(DOMAIN, {})[number] = sessions


class ChargerCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._interval = timedelta(seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=self._interval)
        self.data = {}  # nothing read yet: the entry also loads while the charger is out of reach
        self.history: dict = {}  # the summary of the stored log: what the entities show without the charger
        data = entry.data
        self.address: str = data[CONF_ADDRESS]
        self._creds = Credentials(data[CONF_DEVICE_NUMBER], data[CONF_USER_ID],
                                  bytes.fromhex(data[CONF_KEY]), bytes.fromhex(data[CONF_INFO]))
        self._lock = asyncio.Lock()  # the charger accepts one connection; polls and writes take turns
        self._store = session_store(hass, entry)
        self._log: dict[str, dict] = {}
        self._price: float | None = entry.options.get(CONF_PRICE)

    async def _async_setup(self) -> None:
        self._log = restore(await self._store.async_load())
        imported = self.hass.data.get(DOMAIN, {}).pop(self.config_entry.unique_id, None)
        # Saved here, before the first reading: the import must survive a charger that is out of reach right now.
        if imported and merge(self._log, imported, dt_util.now().timestamp()):
            await self._store.async_save(self._log)
        self.data = self._summarise()

    def _summarise(self) -> dict:
        self.history = summary(self._log, dt_util.now(), self._price)
        return self.history

    @callback
    def async_new_day(self, now: datetime | None = None) -> None:
        """Move "this month" with the calendar: the history is shown without a reading, for weeks if need be."""
        self.data = self.data | self._summarise()
        self.async_update_listeners()

    async def _async_update_data(self) -> dict:
        self.update_interval = self._interval
        try:
            return await self._read()
        except OutOfReach:
            self.update_interval = LOOK_AGAIN  # so it is read soon after it is back, not a whole interval later
            raise

    async def async_set_limit(self, amps: int) -> None:
        try:
            data = await self._read(amps)
        except (ConfigEntryAuthFailed, UpdateFailed) as err:
            if isinstance(err, ConfigEntryAuthFailed):
                self.config_entry.async_start_reauth(self.hass)
            # The write may or may not have reached the charger: show what it really holds.
            self.config_entry.async_create_background_task(self.hass, self.async_request_refresh(), "read after failed set")
            raise HomeAssistantError(str(err)) from err
        self.async_set_updated_data(data)

    async def _read(self, amps: int | None = None) -> dict:
        try:
            try:
                data = await self._session(amps)
            except AuthFailed:
                # One refusal can be a glitch, and asking for the password stops all polling: try once more first.
                data = await self._session(amps)
        except AuthFailed:
            raise ConfigEntryAuthFailed("The charger does not accept the stored key") from None
        # A reading that outlives a reload holds the log from before it, and before any import: never save that.
        if self._shutdown_requested:
            raise UpdateFailed("The entry was unloaded during the reading")
        now = dt_util.now()
        if merge(self._log, data.pop("history", []), now.timestamp()):
            await self._store.async_save(self._log)
        return data | self._summarise()

    async def _session(self, amps: int | None = None) -> dict:
        async with self._lock:
            info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
            if info is None:
                raise OutOfReach("Charger is not in Bluetooth range")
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
                    try:
                        await client.disconnect()
                    except (BleakError, TimeoutError) as err:  # must not replace the session's own outcome
                        _LOGGER.debug("Disconnect failed (%s)", type(err).__name__)
            except AuthFailed:
                raise
            except ProtocolError as err:
                raise UpdateFailed(str(err)) from err
            except TimeoutError:
                raise UpdateFailed("Charger did not answer in time") from None
            except BleakError as err:
                # Busy with the phone app, out of range, or the adapter failed. The next poll retries.
                # `from None`: bleak's own message can carry the charger's address.
                raise UpdateFailed(f"Bluetooth connection failed ({type(err).__name__})") from None
