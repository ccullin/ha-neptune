"""Shared Away Mode preflight, durable reservations and read-only reconciliation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import sha256
from time import time
from typing import Protocol

from .account import NeptuneAccount
from .exceptions import AccessDenied, RateLimited, ReadError, SignInRequired
from .models import AWAY_PLAN_ID, Subscription
from .plan_request import PlanChangeRequest, confirmed
from .plans import ProviderRestriction, ServicePlanOptions, TargetEligibility
from .validation import valid_id

_VERIFY_TIMEOUT = 120


class Reason(StrEnum):
    UNAVAILABLE = "data_unavailable"
    NOT_SELECTED = "service_not_selected"
    MISSING_PREFERENCE = "preferred_plan_not_configured"
    NOT_OFFERED = "target_not_qualified"
    PENDING = "provider_change_pending"
    PROVIDER_HOLD = "provider_plan_hold"
    EQUIPMENT_HOLD = "provider_equipment_hold"
    SERVICE_NOT_READY = "provider_service_not_ready"
    UNKNOWN_RESTRICTION = "provider_restriction_unknown"
    REVIEW_REQUIRED = "local_manual_review_required"
    FORM_UNKNOWN = "local_normal_form_unverified"
    BUSY = "local_operation_in_progress"
    SUBMITTING = "local_submission_in_progress"
    UNCONFIRMED = "local_submission_unconfirmed"
    STORAGE = "local_storage_unavailable"
    DISABLED = "live_writes_disabled"
    RATE_LIMITED = "provider_rate_limited"


class ChangeBlocked(Exception):
    def __init__(self, reason: Reason, *, readback_done: bool = False) -> None:
        self.reason = reason
        self.readback_done = readback_done
        super().__init__(reason.value)


@dataclass(frozen=True)
class Attempt:
    at: float
    unresolved_target: str = field(repr=False)


class AttemptStore(Protocol):
    async def load(self) -> dict | None: ...

    async def save(self, data: dict) -> None: ...


class ChangeJournal:
    """Share service locks and serialize whole-file, durable updates across entries."""

    def __init__(self, store: AttemptStore) -> None:
        self._store = store
        self._store_lock = asyncio.Lock()
        self._locks: dict[str, asyncio.Lock] = {}
        self._attempts: dict[str, Attempt] | None = None
        self._writes: set[asyncio.Task] = set()
        self.failed = False

    @staticmethod
    def _key(service_id: str) -> str:
        return sha256(service_id.encode()).hexdigest()

    def lock(self, service_id: str) -> asyncio.Lock:
        return self._locks.setdefault(self._key(service_id), asyncio.Lock())

    async def load(self) -> None:
        async with self._store_lock:
            if self._attempts is not None or self.failed:
                return
            try:
                data = await self._store.load()
                if data is None:
                    self._attempts = {}
                    return
                if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
                    raise ValueError
                attempts = {}
                for key, value in data["attempts"].items():
                    at, target = value["at"], value["unresolved_target"]
                    if (len(key) != 64 or any(c not in "0123456789abcdef" for c in key)
                            or type(at) not in (int, float) or not 0 < at < 253402214400
                            or (target is not None and not valid_id(target))):
                        raise ValueError
                    # Version 1 could retain a timestamp after confirmation. It no longer blocks anything.
                    if target is not None:
                        attempts[key] = Attempt(at, target)
                self._attempts = attempts
            except (AttributeError, KeyError, OSError, TypeError, ValueError, RecursionError):
                self.failed = True

    def attempt(self, service_id: str) -> Attempt | None:
        return (self._attempts or {}).get(self._key(service_id))

    async def _commit(self, key: str, expected: Attempt | None, value: Attempt | None) -> None:
        async with self._store_lock:
            if self.failed or self._attempts is None:
                raise ChangeBlocked(Reason.STORAGE)
            current = self._attempts.get(key)
            if value is None:
                if current is None or current is not expected:
                    return  # Cleanup must not remove a different reservation.
                updated = self._attempts.copy()
                del updated[key]
            else:
                if current is not expected:
                    raise ChangeBlocked(Reason.BUSY)
                updated = self._attempts | {key: value}
            try:
                await self._store.save({"version": 1, "attempts": {
                    k: {"at": v.at, "unresolved_target": v.unresolved_target} for k, v in updated.items()
                }})
            except (OSError, TypeError, ValueError):
                self.failed = True
                raise ChangeBlocked(Reason.STORAGE) from None
            self._attempts = updated

    async def replace(self, service_id: str, expected: Attempt | None, value: Attempt | None) -> None:
        # Cancellation stops the operation, not an already-started durable update.
        task = asyncio.create_task(self._commit(self._key(service_id), expected, value))
        self._writes.add(task)
        try:
            await asyncio.shield(task)
        finally:
            if task.done():
                self._discard_task(task)
            else:
                task.add_done_callback(self._discard_task)

    def _discard_task(self, task: asyncio.Task) -> None:
        self._writes.discard(task)
        if not task.cancelled():
            task.exception()  # Retrieve a storage error even if the caller was cancelled.

    async def reconcile(self, subscription: Subscription, observed: Attempt | None) -> None:
        """A poll may clear only the reservation it observed before its provider read."""
        if observed is None or self.failed:
            return
        if not confirmed(subscription, observed.unresolved_target):
            return
        service_id = subscription.service_id
        lock = self.lock(service_id)
        if lock.locked():
            return
        async with lock:
            await self.replace(service_id, observed, None)


@dataclass(frozen=True)
class Eligibility:
    reason: Reason | None
    in_progress: bool = False
    next_change_at: int | None = None

    def attributes(self) -> dict[str, bool | str | None]:
        return {
            "plan_change_allowed": self.reason is None,
            "plan_change_reason": self.reason.value if self.reason is not None else None,
            "next_change_at": (datetime.fromtimestamp(self.next_change_at, UTC).isoformat()
                               if self.next_change_at is not None else None),
            "plan_change_in_progress": self.in_progress,
        }


_RESTRICTIONS = {
    ProviderRestriction.PLAN_HOLD: Reason.PROVIDER_HOLD,
    ProviderRestriction.EQUIPMENT_HOLD: Reason.EQUIPMENT_HOLD,
    ProviderRestriction.SERVICE_NOT_READY: Reason.SERVICE_NOT_READY,
    ProviderRestriction.UNKNOWN: Reason.UNKNOWN_RESTRICTION,
}


class AwayModeChanges:
    def __init__(self, account: NeptuneAccount, journal: ChangeJournal, selected: frozenset[str],
                 preferred_plans: Mapping[str, str], notify: Callable[[], None],
                 *, clock: Callable[[], float] = time,
                 on_send: Callable[[str], None] | None = None,
                 readback: Callable[[str], Awaitable[Subscription | None]] | None = None) -> None:
        self.account = account
        self.journal = journal
        self.selected = selected
        self.preferred_plans = preferred_plans
        self._notify = notify
        self._clock = clock
        self._on_send = on_send
        self._readback = readback or account.read_change_subscription
        self._submitting: dict[str, str | None] = {}
        self.stopped = False

    def _target(self, service_id: str, away: bool) -> str | None:
        if away:
            return AWAY_PLAN_ID
        target = self.preferred_plans.get(service_id)
        return target if valid_id(target) and target not in (AWAY_PLAN_ID, service_id) else None

    def pending_label(self, subscription: Subscription) -> str | None:
        if (pending := subscription.pending_change) is not None:
            return pending.plan.label if pending.plan is not None else pending.reported_label
        return self._submitting.get(subscription.service_id)

    def eligibility(self, service_id: str, subscription: Subscription | None,
                    qualified: tuple[ServicePlanOptions, bool] | None) -> Eligibility:
        if qualified is not None and qualified[0].subscription != subscription:
            qualified = None
        deadline = qualified[0].provider_next_change_at if qualified is not None else None
        if subscription is not None and subscription.pending_change is not None:
            return Eligibility(Reason.PENDING, True, deadline)
        if service_id in self._submitting:
            return Eligibility(Reason.SUBMITTING, True, deadline)
        if self.journal.attempt(service_id) is not None:
            return Eligibility(Reason.UNCONFIRMED, True, deadline)
        if subscription is None:
            return Eligibility(Reason.UNAVAILABLE)
        target = self._target(service_id, not subscription.away_active)
        if target is None:
            return Eligibility(Reason.MISSING_PREFERENCE, next_change_at=deadline)
        if qualified is None:
            return Eligibility(Reason.UNAVAILABLE)
        return replace(self._eligibility(qualified[0], target, qualified[1]), next_change_at=deadline)

    def _eligibility(self, options: ServicePlanOptions, target: str, supported: bool) -> Eligibility:
        provider = options.eligibility_for(target)
        if provider is TargetEligibility.PENDING:
            return Eligibility(Reason.PENDING, True)
        if provider in (TargetEligibility.RESTRICTED, TargetEligibility.UNKNOWN_RESTRICTION):
            return Eligibility(_RESTRICTIONS[options.provider_restriction])
        if provider is TargetEligibility.NOT_OFFERED:
            return Eligibility(Reason.NOT_OFFERED)
        if provider is TargetEligibility.REVIEW_REQUIRED:
            return Eligibility(Reason.REVIEW_REQUIRED)
        if target != AWAY_PLAN_ID and (not valid_id(options.ntd_version) or options.include_esla is not False):
            return Eligibility(Reason.FORM_UNKNOWN)
        if self.journal.failed:
            return Eligibility(Reason.STORAGE)
        if not supported:
            return Eligibility(Reason.DISABLED)
        return Eligibility(None)

    @asynccontextmanager
    async def _service_operation(self, service_id: str):
        if not valid_id(service_id) or service_id not in self.selected or self.stopped:
            raise ChangeBlocked(Reason.NOT_SELECTED)
        lock = self.journal.lock(service_id)
        if lock.locked():
            raise ChangeBlocked(Reason.BUSY)
        async with lock:
            try:
                await self.journal.load()
                if self.journal.failed:
                    raise ChangeBlocked(Reason.STORAGE)
                yield
            finally:
                self._notify()

    async def change(self, service_id: str, away: bool) -> bool:
        """Return True after readback verifies a matching pending or completed change, False for a no-op."""
        async with self._service_operation(service_id):
            try:
                return await self._change(service_id, away)
            finally:
                self._submitting.pop(service_id, None)

    async def acknowledge_resolved(self, service_id: str) -> None:
        """Clear only local protection after explicit admin confirmation from Neptune."""
        async with self._service_operation(service_id):
            attempt = self.journal.attempt(service_id)
            if attempt is None:
                return
            subscription = await self.account.read_change_subscription(service_id, discover=True)
            if subscription.pending_change is not None:
                raise ChangeBlocked(Reason.PENDING)
            if self.stopped:
                raise ChangeBlocked(Reason.NOT_SELECTED)
            await self.journal.replace(service_id, attempt, None)

    async def _change(self, service_id: str, away: bool) -> bool:
        reserved: Attempt | None = None
        target_label: str | None = None

        async def select_target(subscription: Subscription) -> str | None:
            if subscription.pending_change is not None:
                raise ChangeBlocked(Reason.PENDING)
            previous = self.journal.attempt(service_id)
            if previous is not None:
                if not confirmed(subscription, previous.unresolved_target):
                    raise ChangeBlocked(Reason.UNCONFIRMED)
                await self.journal.replace(service_id, previous, None)
            if subscription.away_active == away:
                return None
            if (target := self._target(service_id, away)) is None:
                raise ChangeBlocked(Reason.MISSING_PREFERENCE)
            return target

        def prepare(options: ServicePlanOptions, target: str, supported: bool) -> PlanChangeRequest:
            nonlocal target_label
            eligibility = self._eligibility(options, target, supported)
            if eligibility.reason is not None:
                raise ChangeBlocked(eligibility.reason)
            offer = options.away_plan if away else next((item for item in options.normal_plans if item.plan_id == target), None)
            if offer is not None:
                target_label = offer.name or (f"NBN {offer.down_mbps:g}/{offer.up_mbps:g}"
                                               if offer.down_mbps is not None and offer.up_mbps is not None else None)
            return (PlanChangeRequest(service_id, target) if away else
                    PlanChangeRequest(service_id, target, options.ntd_version, options.include_esla))

        @asynccontextmanager
        async def reserve(request: PlanChangeRequest):
            nonlocal reserved
            if self.stopped:
                raise ChangeBlocked(Reason.NOT_SELECTED)
            attempt = Attempt(self._clock(), request.target)

            def mark_sending() -> None:
                nonlocal reserved
                reserved = attempt
                if self._on_send is not None:
                    self._on_send(service_id)

            try:
                await self.journal.replace(service_id, None, attempt)
                self._submitting[service_id] = target_label
                self._notify()
                if self.stopped:
                    raise ChangeBlocked(Reason.NOT_SELECTED)
                yield mark_sending
            finally:
                # Cancellation during persistence or a missing cookie before the
                # transport handoff cannot have sent the request. Clear only our record.
                if reserved is None and not self.journal.failed:
                    await self.journal.replace(service_id, attempt, None)

        try:
            outcome = await self.account.change_plan(service_id, select_target, prepare, reserve)
        except RateLimited:
            raise ChangeBlocked(Reason.RATE_LIMITED) from None
        if outcome is None:
            return False
        assert reserved is not None
        await self._verify(service_id, reserved)
        return True

    async def _verify(self, service_id: str, reserved: Attempt) -> None:
        """Do one bounded readback; the HA coordinator owns any further polling."""
        target = reserved.unresolved_target
        try:
            async with asyncio.timeout(_VERIFY_TIMEOUT):
                sub = await self._readback(service_id)
        except (AccessDenied, SignInRequired):
            raise
        except RateLimited:
            raise ChangeBlocked(Reason.RATE_LIMITED, readback_done=True) from None
        except (ReadError, TimeoutError):
            raise ChangeBlocked(Reason.UNCONFIRMED, readback_done=True) from None
        if self.stopped or sub is None or sub.service_id != service_id:
            raise ChangeBlocked(Reason.UNCONFIRMED, readback_done=True)
        if confirmed(sub, target):
            await self.journal.replace(service_id, reserved, None)
            return
        change = sub.pending_change
        if change is not None and (change.plan.neptune_id if change.plan is not None else change.reported_plan_id) == target:
            return  # Matching pending readback is routine; keep the reservation until completion.
        raise ChangeBlocked(Reason.UNCONFIRMED, readback_done=True)
