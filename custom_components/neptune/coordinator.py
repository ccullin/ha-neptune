"""One polling coordinator per Neptune account."""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import TYPE_CHECKING

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .account import AccountReadings, NeptuneAccount, ServiceReading
from .change_storage import get_change_journal
from .changes import AwayModeChanges, ChangeBlocked, Eligibility, Reason
from .const import CONF_PREFERRED_PLANS, CONF_SELECTED_SERVICES, DOMAIN, NAME, SCAN_INTERVAL
from .exceptions import AccessDenied, ReadError, ServiceUnavailable, SignInRequired
from .models import Subscription
from .plans import ServicePlanOptions

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


class NeptuneCoordinator(DataUpdateCoordinator[AccountReadings]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=NAME, update_interval=SCAN_INTERVAL)
        self._entry = entry
        selection = entry.options.get(CONF_SELECTED_SERVICES)
        self.selected_services = frozenset(selection) if selection is not None else None
        # Only an HA runtime with explicit service selections opts in. The
        # switch still goes through fresh preflight and the journal for each change.
        self.account = NeptuneAccount(
            entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD], entry.unique_id,
            allow_plan_changes=bool(self.selected_services),
        )
        self._control_options: dict[str, tuple[ServicePlanOptions, bool]] = {}
        self._control_subscriptions: dict[str, Subscription] = {}
        self.changes = AwayModeChanges(self.account, get_change_journal(hass), self.selected_services or frozenset(),
                                       entry.options.get(CONF_PREFERRED_PLANS, {}), self._notify_controls)

    def _notify_controls(self) -> None:
        if not self.changes.stopped:
            self.async_update_listeners()

    def control_subscription(self, service_id: str) -> Subscription | None:
        return self._control_subscriptions.get(service_id) if self.last_update_success else None

    def change_eligibility(self, service_id: str) -> Eligibility:
        return self.changes.eligibility(service_id, self.control_subscription(service_id),
                                        self._control_options.get(service_id))

    async def async_set_away_mode(self, service_id: str, away: bool) -> None:
        await self._async_run_control(self.changes.change(service_id, away))

    async def async_acknowledge_resolved(self, service_id: str) -> None:
        await self._async_run_control(self.changes.acknowledge_resolved(service_id))

    async def _async_run_control(self, operation: Awaitable[None]) -> None:
        try:
            await operation
        except SignInRequired:
            self.async_set_update_error(ConfigEntryAuthFailed("Neptune requires sign-in again."))
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="change_auth_required") from None
        except AccessDenied:
            self.update_interval = None
            self.async_set_update_error(ConfigEntryError("Neptune denied access or requires an interactive challenge."))
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="change_access_denied") from None
        except ReadError:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=Reason.UNAVAILABLE.value) from None
        except ChangeBlocked as exc:
            # Bring the advisory snapshot in line with fresh provider checks or
            # an unconfirmed outcome. Avoid extra traffic on denial/rate limits.
            if not self.changes.stopped and exc.reason in (
                Reason.PENDING, Reason.UNCONFIRMED, Reason.NOT_OFFERED,
                Reason.PROVIDER_HOLD, Reason.EQUIPMENT_HOLD, Reason.SERVICE_NOT_READY,
                Reason.UNKNOWN_RESTRICTION, Reason.REVIEW_REQUIRED, Reason.FORM_UNKNOWN,
            ):
                await self.async_refresh()
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=exc.reason.value) from None
        if not self.changes.stopped:
            await self.async_refresh()

    async def _poll_controls(self, readings: AccountReadings) -> None:
        journal = self.changes.journal
        await journal.load()
        options = {}
        subscriptions = {}
        for service_id, reading in readings.items():
            attempt = journal.attempt(service_id)
            try:
                sub, qualified, supported = await self.account.control_snapshot(service_id)
            except (SignInRequired, AccessDenied):
                raise
            except ReadError:
                # The Beta 1 sensors still have the account's ordinary read.
                continue
            subscriptions[service_id] = sub
            if qualified is not None:
                options[service_id] = (qualified, supported)
            readings[service_id] = ServiceReading(reading.service, sub)
            try:
                await journal.reconcile(sub, attempt)
            except ChangeBlocked:
                # Fail closed for writes; a journal error cannot invalidate a provider read.
                pass
        self._control_options = options
        self._control_subscriptions = subscriptions

    async def _async_update_data(self) -> AccountReadings:
        try:
            readings = await self.account.read(self.selected_services)
            if self.selected_services:
                await self._poll_controls(readings)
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
            device = registry.async_get_device_by_identifier((DOMAIN, service_id), self._entry.entry_id)
            if device is not None and device.name != reading.service.name:
                registry.async_update_device(device.id, name=reading.service.name)
        return readings

    async def async_shutdown(self) -> None:
        self.changes.stopped = True
        await super().async_shutdown()
        await self.account.close()
