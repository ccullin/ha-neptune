"""Read one verified subscription over an injected, read-only transport."""

import asyncio
from dataclasses import dataclass, field
from typing import Protocol

from .exceptions import (
    AccessDenied as AccessDenied,
    ReadError,
    ServiceUnavailable as ServiceUnavailable,
    SignInRequired as SignInRequired,
    TransportError,
)
from .models import PlanReadOutcome, Subscription
from .parser import parse_subscription_response
from .transport import Transport
from .validation import valid_id as is_valid_service_id

_PORTAL_ORIGIN = "https://www.neptune.net.au"
_REQUEST_TIMEOUT = 30


@dataclass(frozen=True)
class PlanReading:
    """An observed plan, not the result of a command."""

    service_id: str = field(repr=False)
    plan_label: str = field(repr=False)
    away_active: bool


class PlanReader(Protocol):
    async def read_plan(self, service_id: str) -> PlanReading:
        """Return a fresh reading, or raise a normalized provider error."""
        ...


def plan_data_url(service_id: str) -> str:
    if not is_valid_service_id(service_id):
        raise ValueError("invalid_service_id")
    return f"{_PORTAL_ORIGIN}/portal/internet/{service_id}/plan.data"


class NeptuneClient:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    async def get_subscription(self, service_id: str) -> Subscription:
        url = plan_data_url(service_id)
        try:
            response = await asyncio.wait_for(
                self._transport.request("GET", url, headers={"Accept": "text/x-script", "Cache-Control": "no-cache"}),
                timeout=_REQUEST_TIMEOUT,
            )
        except TimeoutError:
            raise TransportError("The portal request timed out.") from None
        except OSError:
            raise TransportError("Could not connect to the portal.") from None
        return parse_subscription_response(response, service_id)

    async def read_plan(self, service_id: str) -> PlanReading:
        """Project a verified subscription onto the existing session-reader boundary."""
        subscription = await self.get_subscription(service_id)
        return PlanReading(subscription.service_id, subscription.current_plan.label, subscription.away_active)


async def check_plan_read(reader: PlanReader, service_id: str) -> PlanReadOutcome:
    """Call the reader once and summarize the result without returning account data."""
    if not is_valid_service_id(service_id):
        return PlanReadOutcome.INVALID_SERVICE_ID
    try:
        reading = await reader.read_plan(service_id)
    except ReadError as exc:
        return exc.outcome
    if not isinstance(reading, PlanReading) or not isinstance(reading.service_id, str):
        return PlanReadOutcome.INVALID_READING
    if reading.service_id != service_id:
        return PlanReadOutcome.WRONG_SUBSCRIPTION
    if not isinstance(reading.plan_label, str) or not reading.plan_label.strip():
        return PlanReadOutcome.INVALID_READING
    if not isinstance(reading.away_active, bool):
        return PlanReadOutcome.INVALID_READING
    return PlanReadOutcome.VERIFIED
