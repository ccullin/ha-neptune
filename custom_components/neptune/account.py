"""Read all internet services over one account session."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hashlib import sha256

from .client import NeptuneClient
from .discovery import InternetService, ServiceDiscoveryError
from .exceptions import (
    AccessDenied,
    HTTPError,
    InvalidCredentials,
    ReadError,
    ServiceUnavailable,
    SignInRequired,
    UnexpectedResponse,
)
from .http_portal import PortalAuthError, PortalSession, portal_session
from .models import Subscription
from .session import SessionManager


class NoInternetServices(UnexpectedResponse):
    """The authorized account does not have a discovered internet service."""


@dataclass(frozen=True)
class ServiceReading:
    service: InternetService = field(repr=False)
    subscription: Subscription = field(repr=False)


AccountReadings = dict[str, ServiceReading]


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
        if exc.stage == "service_discovery" and exc.status == 401:
            return SignInRequired()
        return AccessDenied()
    if exc.result in ("connection_failed", "rate_limited") or (exc.status is not None and exc.status >= 500):
        return ServiceUnavailable()
    return UnexpectedResponse()


@asynccontextmanager
async def _authenticated_portal(username: str, password: str, expected_id: str | None = None):
    try:
        async with portal_session(username, password) as portal:
            if expected_id is not None and _account_unique_id(portal, username) != expected_id:
                raise SignInRequired()
            yield portal
    except PortalAuthError as exc:
        raise _portal_failure(exc) from None


async def _read_account(portal: PortalSession) -> AccountReadings:
    try:
        services = await portal.list_services()
        readings = {}
        for service in services:
            subscription = await NeptuneClient(portal.plan_transport(service.service_id)).get_subscription(service.service_id)
            readings[service.service_id] = ServiceReading(service, subscription)
        return readings
    except PortalAuthError as exc:
        raise _portal_failure(exc) from None
    except ServiceDiscoveryError:
        raise UnexpectedResponse() from None
    except HTTPError as exc:
        if exc.status in (408, 429) or exc.status >= 500:
            raise ServiceUnavailable() from None
        raise


async def validate_account(username: str, password: str) -> str:
    """Validate all discovered subscriptions and return the account's config-entry ID."""
    async with _authenticated_portal(username, password) as portal:
        if not await _read_account(portal):
            raise NoInternetServices()
        return _account_unique_id(portal, username)


class NeptuneAccount:
    """Own account polling and its authenticated HTTP resources, independent of HA."""

    def __init__(self, username: str, password: str, expected_id: str | None) -> None:
        self._manager = SessionManager(lambda: _authenticated_portal(username, password, expected_id))

    async def read(self) -> AccountReadings:
        return await self._manager.run(_read_account)

    async def close(self) -> None:
        await self._manager.close()
