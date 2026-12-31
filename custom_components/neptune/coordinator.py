"""One polling coordinator per Neptune account."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Awaitable
from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .account import AccountReadings, NeptuneAccount, ServiceReading
from .change_storage import get_change_journal
from .changes import AwayModeChanges, ChangeBlocked, Eligibility, Reason
from .const import CONF_PREFERRED_PLANS, CONF_SELECTED_SERVICES, DOMAIN, NAME, SCAN_INTERVAL
from .discovery import InternetService
from .exceptions import AccessDenied, RateLimited, ReadError, ServiceUnavailable, SignInRequired
from .models import Subscription
from .plan_request import confirmed
from .plans import ServicePlanOptions

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)
_MANUAL_REFRESH_COOLDOWN = 10


def _pending_interval(age: float) -> int:
    """Back off observation of long-running changes, not change eligibility."""
    return 30 if age < 180 else 60 if age < 600 else 120 if age < 1800 else 300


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
        self._services: dict[str, InternetService] = {}
        self._watching: dict[str, float] = {}
        self._last_full_poll = float("-inf")
        self._last_manual_request = float("-inf")
        self._full_refresh_requested = False
        self._verified_this_poll: set[str] = set()
        self._blocked_by: type[SignInRequired] | type[AccessDenied] | None = None
        self.changes = AwayModeChanges(self.account, get_change_journal(hass), self.selected_services or frozenset(),
                                       entry.options.get(CONF_PREFERRED_PLANS, {}), self._notify_controls,
                                       on_send=self._monitor_submission, readback=self._readback)

    def _notify_controls(self) -> None:
        if not self.changes.stopped:
            self.async_update_listeners()

    def control_subscription(self, service_id: str) -> Subscription | None:
        reading = self.data.get(service_id) if self.last_update_success else None
        return reading.subscription if reading is not None else None

    def change_eligibility(self, service_id: str) -> Eligibility:
        qualified = None if self._blocked_by or self.account.rate_limit_remaining else self._control_options.get(service_id)
        return self.changes.eligibility(service_id, self.control_subscription(service_id), qualified)

    async def async_request_refresh(self) -> None:
        """Coalesce dashboard and update_entity requests at account level."""
        now = self.hass.loop.time()
        if (self.changes.stopped or self._blocked_by or self.account.rate_limit_remaining
                or now - self._last_manual_request < _MANUAL_REFRESH_COOLDOWN):
            return
        self._last_manual_request = now
        self._full_refresh_requested = True
        await super().async_request_refresh()

    def _set_poll_interval(self) -> None:
        if self._blocked_by:
            self.update_interval = None
            return
        now = self.hass.loop.time()
        routine = SCAN_INTERVAL.total_seconds()
        delay = routine
        if self._watching:
            delay = min(min(_pending_interval(now - start) for start in self._watching.values()),
                        max(1, self._last_full_poll + routine - now))
        self.update_interval = timedelta(seconds=max(delay, self.account.rate_limit_remaining))

    def _monitor_submission(self, service_id: str) -> None:
        self._watching.setdefault(service_id, self.hass.loop.time())
        self._set_poll_interval()
        self._schedule_refresh()

    async def _readback(self, service_id: str) -> Subscription | None:
        """An immediate coordinator poll, never a separate verification loop."""
        await self.async_refresh()
        if self.last_update_success and service_id in self._verified_this_poll:
            return self.control_subscription(service_id)
        if self._blocked_by is not None:
            raise self._blocked_by()
        if delay := self.account.rate_limit_remaining:
            raise RateLimited(delay)
        return None

    async def async_set_away_mode(self, service_id: str, away: bool) -> None:
        await self._async_run_control(self.changes.change(service_id, away))

    async def async_acknowledge_resolved(self, service_id: str) -> None:
        await self._async_run_control(self.changes.acknowledge_resolved(service_id))

    async def _async_run_control(self, operation: Awaitable[bool | None]) -> None:
        try:
            used_readback = await operation
        except SignInRequired:
            self._blocked_by = SignInRequired
            self.update_interval = None
            self.async_set_update_error(ConfigEntryAuthFailed("Neptune requires sign-in again."))
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="change_auth_required") from None
        except AccessDenied:
            self._blocked_by = AccessDenied
            self.update_interval = None
            self.async_set_update_error(ConfigEntryError("Neptune denied access or requires an interactive challenge."))
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="change_access_denied") from None
        except RateLimited:
            self._set_poll_interval()
            self._schedule_refresh()
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=Reason.RATE_LIMITED.value) from None
        except ReadError:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=Reason.UNAVAILABLE.value) from None
        except ChangeBlocked as exc:
            if exc.reason is Reason.RATE_LIMITED and not self.changes.stopped:
                self._set_poll_interval()
                self._schedule_refresh()
            # Refresh after a blocked preflight, not after an existing coordinator readback.
            if not exc.readback_done and not self.changes.stopped and exc.reason in (
                Reason.PENDING, Reason.UNCONFIRMED, Reason.NOT_OFFERED,
                Reason.PROVIDER_HOLD, Reason.EQUIPMENT_HOLD, Reason.SERVICE_NOT_READY,
                Reason.UNKNOWN_RESTRICTION, Reason.REVIEW_REQUIRED, Reason.FORM_UNKNOWN,
            ):
                await self.async_refresh()
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=exc.reason.value) from None
        if not used_readback and not self.changes.stopped:
            await self.async_refresh()

    async def _read_selected(self, selected: frozenset[str]) -> AccountReadings:
        journal = self.changes.journal
        await journal.load()
        now = self.hass.loop.time()
        full = (self._full_refresh_requested or not self._watching or not self.last_update_success
                or not self._services or now - self._last_full_poll >= SCAN_INTERVAL.total_seconds())
        if full:
            self._full_refresh_requested = False
            self._last_full_poll = now
            self._services = {service.service_id: service for service in await self.account.list_services()
                              if service.service_id in selected}
            self._watching = {key: start for key, start in self._watching.items() if key in self._services}
        readings = {} if full else dict(self.data)
        options = {} if full else self._control_options.copy()
        issues = ["discovery: selected service missing"] * len(selected - self._services.keys())
        for service_id, service in self._services.items():
            if not full and service_id not in self._watching:
                continue
            readings.pop(service_id, None)
            options.pop(service_id, None)
            attempt = journal.attempt(service_id)
            if attempt is not None:
                self._watching.setdefault(service_id, now)
            try:
                snapshot = await self.account.control_snapshot(
                    service_id, qualify_when=lambda sub: attempt is None or confirmed(sub, attempt.unresolved_target),
                )
            except (SignInRequired, AccessDenied):
                raise
            except RateLimited:
                issues.append("subscription: rate limited")
                break
            except ReadError as exc:
                issues.append(f"subscription: {exc.outcome.value}")
                continue
            sub = snapshot.subscription
            readings[service_id] = ServiceReading(service, sub)
            if snapshot.qualified is not None:
                options[service_id] = snapshot.qualified
            if snapshot.issue is not None:
                issues.append(snapshot.issue)
            if sub.pending_change is not None:
                self._watching.setdefault(service_id, now)
            if snapshot.context_verified:
                self._verified_this_poll.add(service_id)
                try:
                    await journal.reconcile(sub, attempt)
                except ChangeBlocked:
                    issues.append("journal: reconciliation not saved")
                remaining = journal.attempt(service_id)
                if sub.pending_change is None and (remaining is None or confirmed(sub, remaining.unresolved_target)):
                    self._watching.pop(service_id, None)
            if snapshot.blocked_by is not None:
                # The prior subscription read was valid, but no further access is allowed.
                options.clear()
                self._blocked_by = snapshot.blocked_by
                if issubclass(snapshot.blocked_by, SignInRequired):
                    self._entry.async_start_reauth(self.hass)
                break
            if snapshot.rate_limited:
                break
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
        self._verified_this_poll.clear()
        try:
            readings = await self._read_selected(self.selected_services) if self.selected_services else {}
        except SignInRequired:
            self._blocked_by = SignInRequired
            raise ConfigEntryAuthFailed("Neptune requires sign-in again.") from None
        except AccessDenied:
            self._blocked_by = AccessDenied
            raise ConfigEntryError("Neptune denied access or requires an interactive challenge. Resolve it before reloading.") from None
        except RateLimited as exc:
            raise UpdateFailed("Neptune rate-limited requests.", retry_after=exc.retry_after) from None
        except ServiceUnavailable:
            raise UpdateFailed("Neptune is temporarily unavailable.") from None
        except ReadError:
            raise UpdateFailed("Neptune did not return verified subscription data.") from None
        finally:
            self._set_poll_interval()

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
