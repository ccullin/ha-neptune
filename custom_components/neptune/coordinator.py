"""One polling coordinator per Neptune account."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .account import AccountReadings, NeptuneAccount
from .const import DOMAIN, NAME, SCAN_INTERVAL
from .exceptions import AccessDenied, ReadError, ServiceUnavailable, SignInRequired

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


class NeptuneCoordinator(DataUpdateCoordinator[AccountReadings]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=NAME, update_interval=SCAN_INTERVAL)
        self.account = NeptuneAccount(entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD], entry.unique_id)
        self._entry_id = entry.entry_id

    async def _async_update_data(self) -> AccountReadings:
        try:
            readings = await self.account.read()
        except SignInRequired:
            raise ConfigEntryAuthFailed("Neptune requires sign-in again.") from None
        except AccessDenied:
            # Do not keep polling or retry sign-in after a challenge or denial.
            self.update_interval = None
            raise ConfigEntryError("Neptune denied access or requires an interactive challenge. Resolve it before reloading.") from None
        except ServiceUnavailable:
            raise UpdateFailed("Neptune is temporarily unavailable.") from None
        except ReadError:
            raise UpdateFailed("Neptune did not return verified subscription data.") from None

        registry = dr.async_get(self.hass)
        for service_id, reading in readings.items():
            device = registry.async_get_device_by_identifier((DOMAIN, service_id), self._entry_id)
            if device is not None and device.name != reading.service.name:
                registry.async_update_device(device.id, name=reading.service.name)
        return readings

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self.account.close()
