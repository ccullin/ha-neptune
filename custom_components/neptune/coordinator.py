"""One polling coordinator per Neptune account."""

from __future__ import annotations

import logging
from collections import Counter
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
        self._poll_issues: tuple[str, ...] = ()
        self.changes = AwayModeChanges(self.account, get_change_journal(hass), self.selected_services or frozenset(),
                                       entry.options.get(CONF_PREFERRED_PLANS, {}), self._notify_controls)

    def _notify_controls(self) -> None:
        if not self.changes.stopped:
            self.async_update_listeners()

    def control_subscription(self, service_id: str) -> Subscription | None:
        reading = self.data.get(service_id) if self.last_update_success else None
        return reading.subscription if reading is not None else None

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

    async def _read_selected(self, selected: frozenset[str]) -> AccountReadings:
        journal = self.changes.journal
        await journal.load()
        services = {service.service_id: service for service in await self.account.list_services()}
        options = {}
        readings = {}
        issues = ["discovery: selected service missing"] * len(selected - services.keys())
        for service_id, service in services.items():
            if service_id not in selected:
                continue
            attempt = journal.attempt(service_id)
            try:
                snapshot = await self.account.control_snapshot(service_id)
            except (SignInRequired, AccessDenied):
                raise
            except ReadError as exc:
                issues.append(f"subscription: {exc.outcome.value}")
                continue
            readings[service_id] = ServiceReading(service, snapshot.subscription)
            if snapshot.qualified is not None:
                options[service_id] = snapshot.qualified
            if snapshot.issue is not None:
                issues.append(snapshot.issue)
            if snapshot.blocked_by is not None:
                # Qualification auth failed after a verified subscription read.
                # Preserve confirmed state, but do not read other services or keep polling.
                options.clear()
                self.update_interval = None
                if issubclass(snapshot.blocked_by, SignInRequired):
                    self._entry.async_start_reauth(self.hass)
                break
            if snapshot.context_verified:
                try:
                    await journal.reconcile(snapshot.subscription, attempt)
                except ChangeBlocked:
                    issues.append("journal: reconciliation not saved")
        if journal.failed:
            issues.append("journal: unavailable")
        self._control_options = options
        if (current := tuple(sorted(issues))) != self._poll_issues:
            if current:
                summary = "; ".join(f"{reason} ({count})" for reason, count in sorted(Counter(current).items()))
                _LOGGER.warning("Neptune poll partially unavailable: %s", summary)
            elif self._poll_issues:
                _LOGGER.info("Neptune service polling recovered")
            self._poll_issues = current
        return readings

    async def _async_update_data(self) -> AccountReadings:
        try:
            readings = await self._read_selected(self.selected_services) if self.selected_services else {}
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
