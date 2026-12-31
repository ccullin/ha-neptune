"""Serialize internet-service reads and preflight through one account session."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Set
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hashlib import sha256

from .client import NeptuneClient
from .discovery import InternetService, ServiceDiscoveryError
from .exceptions import (
    AccessDenied,
    HTTPError,
    InvalidCredentials,
    RateLimited,
    ReadError,
    ServiceUnavailable,
    SessionExpired,
    SignInRequired,
    UnexpectedResponse,
)
from .http_portal import PortalAuthError, PortalSession, portal_session
from .models import Subscription
from .plan_request import PlanChangeRequest, ReservePlanChange, Submission
from .plans import PlanContext, ServicePlanOptions
from .session import SessionManager


class NoInternetServices(UnexpectedResponse):
    """The authorized account does not have a discovered internet service."""


@dataclass(frozen=True)
class ServiceReading:
    service: InternetService = field(repr=False)
    subscription: Subscription = field(repr=False)


AccountReadings = dict[str, ServiceReading]


@dataclass(frozen=True)
class ControlSnapshot:
    subscription: Subscription = field(repr=False)
    qualified: tuple[ServicePlanOptions, bool] | None = field(default=None, repr=False)
    context_verified: bool = False
    issue: str | None = None
    blocked_by: type[SignInRequired] | type[AccessDenied] | None = None
    rate_limited: bool = False


def _account_unique_id(portal: PortalSession, username: str) -> str:
    if portal.account_id is not None:
        return f"ory:{portal.account_id}"
    return f"username:{sha256(username.strip().casefold().encode()).hexdigest()}"


def _portal_failure(exc: PortalAuthError) -> ReadError:
    if exc.result == "invalid_credentials":
        return InvalidCredentials()
    if exc.result in ("interactive_challenge_required", "unexpected_or_interactive_continuation"):
        return AccessDenied()
    if exc.result == "request_denied_or_challenged":
        if exc.stage in ("service_discovery", "plan_qualification") and exc.status == 401:
            return SignInRequired()
        return AccessDenied()
    if exc.result == "rate_limited":
        return RateLimited()
    if exc.result == "connection_failed" or (exc.status is not None and exc.status >= 500):
        return ServiceUnavailable()
    return UnexpectedResponse()


@asynccontextmanager
async def _authenticated_portal(username: str, password: str, expected_id: str | None = None, *,
                                allow_plan_changes: bool = False):
    try:
        async with portal_session(username, password, allow_plan_changes=allow_plan_changes) as portal:
            if expected_id is not None and _account_unique_id(portal, username) != expected_id:
                raise SignInRequired()
            yield portal
    except PortalAuthError as exc:
        raise _portal_failure(exc) from None


async def _list_services(portal: PortalSession) -> tuple[InternetService, ...]:
    try:
        return await portal.list_services()
    except PortalAuthError as exc:
        raise _portal_failure(exc) from None
    except ServiceDiscoveryError:
        raise UnexpectedResponse() from None


async def _read_account(portal: PortalSession, selected: Set[str] | None = None) -> AccountReadings:
    try:
        services = await _list_services(portal)
        readings = {}
        for service in services:
            if selected is not None and service.service_id not in selected:
                continue
            subscription = await NeptuneClient(portal.plan_transport(service.service_id)).get_subscription(service.service_id)
            readings[service.service_id] = ServiceReading(service, subscription)
        return readings
    except PortalAuthError as exc:
        raise _portal_failure(exc) from None
    except HTTPError as exc:
        if exc.status == 429:
            raise RateLimited() from None
        if exc.status == 408 or exc.status >= 500:
            raise ServiceUnavailable() from None
        raise


async def validate_account(username: str, password: str) -> str:
    """Validate all discovered subscriptions and return the account's config-entry ID."""
    async with _authenticated_portal(username, password) as portal:
        if not await _read_account(portal):
            raise NoInternetServices()
        return _account_unique_id(portal, username)


async def discover_account(username: str, password: str) -> tuple[str, tuple[InternetService, ...]]:
    """Authenticate and discover services without reading unselected subscriptions."""
    async with _authenticated_portal(username, password) as portal:
        if not (services := await _list_services(portal)):
            raise NoInternetServices()
        return _account_unique_id(portal, username), services


async def _qualify_services(portal: PortalSession, selected: tuple[str, ...]) -> dict[str, ServicePlanOptions]:
    discovered = {service.service_id for service in await _list_services(portal)}
    if not discovered.issuperset(selected):
        raise NoInternetServices()
    try:
        return {service_id: await portal.plan_options(service_id) for service_id in selected}
    except PortalAuthError as exc:
        raise _portal_failure(exc) from None
    except HTTPError as exc:
        if exc.status == 429:
            raise RateLimited() from None
        if exc.status == 408 or exc.status >= 500:
            raise ServiceUnavailable() from None
        raise


@asynccontextmanager
async def _plan_errors():
    try:
        yield
    except PortalAuthError as exc:
        raise _portal_failure(exc) from None
    except HTTPError as exc:
        if exc.status == 429:
            raise RateLimited() from None
        if exc.status == 408 or exc.status >= 500:
            raise ServiceUnavailable() from None
        raise


class NeptuneAccount:
    """Own the serialized authenticated HTTP session, independent of HA."""

    def __init__(self, username: str, password: str, expected_id: str | None, *,
                 allow_plan_changes: bool = False) -> None:
        self._manager = SessionManager(lambda: _authenticated_portal(
            username, password, expected_id, allow_plan_changes=allow_plan_changes,
        ))

    async def read(self, selected: Set[str] | None = None) -> AccountReadings:
        return await self._manager.run(lambda portal: _read_account(portal, selected))

    async def list_services(self) -> tuple[InternetService, ...]:
        return await self._manager.run(_list_services)

    async def qualify(self, selected: tuple[str, ...]) -> dict[str, ServicePlanOptions]:
        return await self._manager.run(lambda portal: _qualify_services(portal, selected))

    @property
    def rate_limit_remaining(self) -> float:
        return self._manager.rate_limit_remaining

    async def control_snapshot(self, service_id: str, *,
                               qualify_when: Callable[[Subscription], bool] | None = None) -> ControlSnapshot:
        context: PlanContext | None = None

        async def read(portal: PortalSession) -> ControlSnapshot:
            nonlocal context
            context = None
            async with _plan_errors():
                subscription, context = await portal.plan_snapshot(service_id)
            if context is None:
                return ControlSnapshot(subscription, issue="control context: unexpected_response")
            if subscription.pending_change is not None or (qualify_when is not None and not qualify_when(subscription)):
                return ControlSnapshot(subscription, context_verified=True)
            try:
                async with _plan_errors():
                    options = await portal.qualify_context(context)
            except (SignInRequired, AccessDenied, RateLimited):
                raise
            except ReadError as exc:
                return ControlSnapshot(subscription, context_verified=True, issue=f"qualification: {exc.outcome.value}")
            return ControlSnapshot(subscription, (options, portal.supports_plan_changes), context_verified=True)

        try:
            return await self._manager.run(read)
        except RateLimited:
            if context is None:
                raise
            return ControlSnapshot(context.subscription, context_verified=True, issue="qualification: rate limited",
                                   rate_limited=True)
        except (SignInRequired, AccessDenied) as exc:
            if context is None:
                raise
            # The manager has already blocked the session. Preserve only the
            # fresh subscription, not any authorization to keep polling or write.
            return ControlSnapshot(context.subscription, context_verified=True,
                                   issue=f"qualification: {exc.outcome.value}", blocked_by=type(exc))

    @staticmethod
    async def _change_context(portal: PortalSession, service_id: str, *, discover: bool) -> PlanContext:
        if discover and not any(service.service_id == service_id for service in await _list_services(portal)):
            raise NoInternetServices()
        context = await portal.plan_context(service_id)
        if context.subscription.service_id != service_id:
            raise UnexpectedResponse()
        return context

    async def read_change_subscription(self, service_id: str, *, discover: bool = False) -> Subscription:
        async def read(portal: PortalSession):
            async with _plan_errors():
                return (await self._change_context(portal, service_id, discover=discover)).subscription

        return await self._manager.run(read)

    async def change_plan(self, service_id: str, select_target: Callable[[Subscription], Awaitable[str | None]],
                          prepare: Callable[[ServicePlanOptions, str, bool], PlanChangeRequest],
                          reserve: ReservePlanChange) -> Submission | None:
        """Keep discovery, qualification, reservation and a single send in one session."""
        async def operate(portal: PortalSession):
            async with _plan_errors():
                context = await self._change_context(portal, service_id, discover=True)
                target = await select_target(context.subscription)
                if target is None:
                    return None
                options = await portal.qualify_context(context)
                if options.subscription != context.subscription:
                    raise UnexpectedResponse()
                request = prepare(options, target, portal.supports_plan_changes)
                if (request.service_id, request.target) != (service_id, target):
                    raise UnexpectedResponse()
                try:
                    return await portal.submit_plan_change(request, reserve)
                except SessionExpired:
                    # The session manager may repeat read-only preflight, not a POST.
                    raise SignInRequired() from None

        return await self._manager.run(operate)

    async def close(self) -> None:
        await self._manager.close()
