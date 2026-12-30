"""Service qualification and provider-side plan-change eligibility."""

import math
import re
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from urllib.parse import urlencode

from .exceptions import PortalLoaderError, UnexpectedResponse
from .models import AWAY_PLAN_ID, Subscription
from .parser import PLAN_ROUTE, _absent, _fields, _mapping, _response_root, _route, _subscription
from .transport import Response
from .validation import valid_id, valid_label

_QUALIFY_ROUTE = "routes/portal.internet_.$id.qualify"
_CYCLES = {"monthly", "daily"}
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_HOLD_DATE = re.compile(r"You can change your plan again from ([0-9]{1,2}) ([A-Za-z]{3}) ([0-9]{4})\.?")


def provider_hold_date(message: str | None) -> str | None:
    """Extract a calendar date from the verified provider wording, not an instant."""
    match = _HOLD_DATE.fullmatch(message.strip()) if message else None
    if match is None:
        return None
    day, month, year = match.groups()
    try:
        return date(int(year), _MONTHS.index(month) + 1, int(day)).isoformat()
    except ValueError:
        return None


class ProviderRestriction(StrEnum):
    CLEAR = "no restriction reported"
    PLAN_HOLD = "plan-change hold"
    EQUIPMENT_HOLD = "connection-box upgrade hold"
    SERVICE_NOT_READY = "service pending or cancelled"
    UNKNOWN = "restriction data unavailable or unrecognized"


class TargetEligibility(StrEnum):
    NO_REPORTED_BLOCKER = "no blocker found in read checks"
    ALREADY_ACTIVE = "already active; no request needed"
    NOT_OFFERED = "not offered for this service"
    PENDING = "plan change pending"
    RESTRICTED = "provider restriction"
    UNKNOWN_RESTRICTION = "provider restriction could not be verified"
    REVIEW_REQUIRED = "local safety: manual review required"


@dataclass(frozen=True)
class PlanOffer:
    plan_id: str
    name: str | None
    cost: float | None
    billing_cycle: str | None
    down_mbps: float | None
    up_mbps: float | None
    requires_review: bool = False


@dataclass(frozen=True)
class ServicePlanOptions:
    subscription: Subscription
    normal_plans: tuple[PlanOffer, ...]
    away_plan: PlanOffer | None
    provider_restriction: ProviderRestriction
    service_requires_review: bool
    ntd_version: str | None
    active_normal_offer: PlanOffer | None = None
    # The observed restriction fields have no authoritative next-change timestamp.
    provider_next_change_at: int | None = None
    # Only the ordinary residential form is supported. None is not a default.
    include_esla: bool | None = None

    def preferred_normal_choices(self) -> tuple[PlanOffer, ...]:
        """Choices for configuration, independent of a temporary hold or pending change."""
        if self.service_requires_review:
            return ()
        choices = tuple(plan for plan in self.normal_plans if not plan.requires_review)
        active = self.active_normal_offer
        if active is not None and not active.requires_review and all(
            active.plan_id != plan.plan_id for plan in self.normal_plans
        ):
            return (active, *choices)
        return choices

    def eligibility_for(self, plan_id: str) -> TargetEligibility:
        if self.subscription.pending_change is not None:
            return TargetEligibility.PENDING
        if plan_id == self.subscription.current_plan.neptune_id:
            return TargetEligibility.ALREADY_ACTIVE
        if self.provider_restriction is ProviderRestriction.UNKNOWN:
            return TargetEligibility.UNKNOWN_RESTRICTION
        if self.provider_restriction is not ProviderRestriction.CLEAR:
            return TargetEligibility.RESTRICTED
        offer = self.away_plan if plan_id == AWAY_PLAN_ID else next(
            (plan for plan in self.normal_plans if plan.plan_id == plan_id), None
        )
        if offer is None:
            return TargetEligibility.NOT_OFFERED
        if self.service_requires_review or offer.requires_review:
            return TargetEligibility.REVIEW_REQUIRED
        return TargetEligibility.NO_REPORTED_BLOCKER


@dataclass(frozen=True)
class PlanContext:
    subscription: Subscription
    location_id: str = field(repr=False)
    technology: str
    infrastructure_id: str = field(repr=False)
    away_plan: PlanOffer | None
    restriction: ProviderRestriction
    service_requires_review: bool
    active_normal_offer: PlanOffer | None
    include_esla: bool | None

    def qualification_url(self, plan_url: str) -> str:
        query = urlencode({
            "loc_id": self.location_id,
            "tech_type": self.technology,
            "current_plan_id": self.subscription.current_plan.neptune_id,
            "infra_id": self.infrastructure_id,
            "_routes": _QUALIFY_ROUTE,
        })
        return f"{plan_url.removesuffix('/plan.data')}/qualify.data?{query}"


def _number(value: object) -> float | None:
    if _absent(value):
        return None
    if type(value) not in (int, float) or not 0 <= value < 2**53 or not math.isfinite(value):
        raise UnexpectedResponse("The portal returned invalid plan pricing or speed data.")
    return float(value)


def _billing_cycle(value: object) -> str | None:
    if _absent(value):
        return None
    if not isinstance(value, str) or value not in _CYCLES:
        raise UnexpectedResponse("The portal returned an unrecognized plan billing interval.")
    return value


def _status_restriction(sub: Subscription, service: dict, plan: dict) -> ProviderRestriction:
    if sub.plan_change_held_reason:
        return ProviderRestriction.PLAN_HOLD
    unknown = sub.plan_change_held_reason is None
    for fields in (service, plan):
        upgrade = fields.get("ntd_step_up")
        if not _absent(upgrade):
            if not isinstance(upgrade, dict):
                unknown = True
            elif "held_reason" in upgrade:
                reason = upgrade["held_reason"]
                if isinstance(reason, str) and reason:
                    return ProviderRestriction.EQUIPMENT_HOLD
                if not _absent(reason) and reason != "":
                    unknown = True
        status = fields.get("status")
        if type(status) is int and status in (3, 5):  # Cancelled, Pending in the published portal enum.
            return ProviderRestriction.SERVICE_NOT_READY
        if "status" in fields and (type(status) is not int or status != 0):
            unknown = True
    return ProviderRestriction.UNKNOWN if unknown else ProviderRestriction.CLEAR


def _away_offer(quote: object, subscription: Subscription) -> PlanOffer | None:
    if _absent(quote):
        return None
    fields = _mapping(quote)
    cents, cycle = _number(fields.get("cents")), _billing_cycle(fields.get("billing"))
    if cents is None or cycle is None:
        raise UnexpectedResponse("The portal returned an incomplete Away Mode quote.")
    # The quote has no speed fields. Use the verified subscription when it is already on Away Mode.
    current = subscription.current_plan if subscription.away_active else None
    return PlanOffer(AWAY_PLAN_ID, "Away Mode", cents / 100, cycle,
                     current.down_mbps if current else None, current.up_mbps if current else None,
                     requires_review=cycle == "daily")


def parse_plan_context(response: Response, service_id: str) -> PlanContext:
    """Require a complete, consistent context for preflight and reconciliation."""
    root = _response_root(response)
    return _plan_context(root, _subscription(root, service_id))


def parse_plan_snapshot(response: Response, service_id: str) -> tuple[Subscription, PlanContext | None]:
    """Derive confirmed state and optional control context from one response."""
    root = _response_root(response)
    sub = _subscription(root, service_id)
    try:
        return sub, _plan_context(root, sub)
    except UnexpectedResponse:
        # A known current plan remains displayable. This result cannot authorize
        # writes or reconcile a reservation without the stricter context.
        return sub, None


def _plan_context(root: object, sub: Subscription) -> PlanContext:
    _, service, fields = _fields(root, sub.service_id)
    data = _route(_mapping(root), PLAN_ROUTE)
    other_pending = service.get("pending_plan_id")
    if "pending_plan_id" in service:
        if _absent(other_pending) or other_pending == "":
            other_pending = None
        expected_pending = sub.pending_change.reported_plan_id if sub.pending_change else None
        if type(other_pending) is not type(expected_pending) or other_pending != expected_pending:
            raise UnexpectedResponse("Subscription loaders disagree about a pending plan change.")
    location_id, technology = fields.get("loc_id"), fields.get("technology_type")
    infrastructure_id = fields.get("infrastructure_id")
    if _absent(infrastructure_id):
        infrastructure_id = ""
    if not (valid_id(location_id) and valid_id(technology) and (infrastructure_id == "" or valid_id(infrastructure_id))):
        raise UnexpectedResponse("The subscription is missing valid plan qualification parameters.")
    # These cases may need extra portal or hardware-specific choices. They are
    # deferred locally, not presented as provider-imposed plan-change holds.
    customer = data.get("customer")
    abn = customer.get("abn") if isinstance(customer, dict) else None
    daily = data.get("quantaDailyCents")
    residential = (isinstance(customer, dict) and (_absent(abn) or abn == "")
                   and (_absent(daily) or (type(daily) is int and daily == 0)))
    review = (not residential or any(
        loader.get(key) not in (None, "", 0, False) and not _absent(loader.get(key))
        for loader in (service, fields)
        for key in ("relocating_to", "relocated_from", "ntd_step_up", "connection_date_changeable", "scheduled_cancel_at")
    ) or fields.get("status") != 0 or type(fields.get("status")) is not int)
    active_offer = None
    if not sub.away_active:
        # Qualification normally omits this plan. Only add it as a preference
        # when its own plan data describes a straightforward monthly product.
        active = sub.current_plan
        product = _mapping(fields.get("plan"))
        daily_price = product.get("daily_price_cents")
        if (product.get("billing_cycle") == "monthly" and (_absent(daily_price) or daily_price == 0)
                and active.down_mbps < 2000):
            active_offer = PlanOffer(active.neptune_id, active.label, active.cost, "monthly",
                                     active.down_mbps, active.up_mbps)
    return PlanContext(sub, location_id, technology, infrastructure_id, _away_offer(data.get("awayModePrice"), sub),
                       _status_restriction(sub, service, fields), review, active_offer,
                       False if residential else None)


def _normal_offer(fields: dict, context: PlanContext, ntd_version: str | None) -> PlanOffer:
    plan_id = fields.get("neptune_id")
    if not valid_id(plan_id) or plan_id == AWAY_PLAN_ID or plan_id == context.subscription.service_id:
        raise UnexpectedResponse("Qualification returned an invalid normal plan identifier.")
    name = fields.get("name")
    if _absent(name) or name == "":
        name = None
    elif not valid_label(name):
        raise UnexpectedResponse("Qualification returned an invalid plan name.")
    cost, cycle = _number(fields.get("cost")), _billing_cycle(fields.get("billing_cycle"))
    daily_cents = _number(fields.get("daily_price_cents"))
    if cycle == "daily":
        cost = daily_cents / 100 if daily_cents is not None else None
    down, up = _number(fields.get("down_mbps")), _number(fields.get("up_mbps"))
    review = cost is None or cycle != "monthly" or bool(daily_cents) or down is None or up is None or down >= 2000
    if context.technology == "FTTP" and down is not None and up is not None:
        spare_down = _number(fields.get("remaining_downstream_bandwidth"))
        spare_up = _number(fields.get("remaining_upstream_bandwidth"))
        current = context.subscription.current_plan
        review = (review or ntd_version is None or spare_down is None or spare_up is None
                  or down > current.down_mbps + spare_down or up > current.up_mbps + spare_up)
    return PlanOffer(plan_id, name, cost, cycle, down, up, review)


def parse_plan_options(response: Response, context: PlanContext) -> ServicePlanOptions:
    """Read the exact qualification loader; do not reuse another service's catalogue."""
    data = _route(_mapping(_response_root(response)), _QUALIFY_ROUTE)
    plans, devices = data.get("plans"), data.get("ntds")
    if not isinstance(plans, list) or not isinstance(devices, list):
        raise PortalLoaderError("The portal did not return a recognized plan qualification result.")
    matches = [device for item in devices if (device := _mapping(item)).get("ntdId") == context.infrastructure_id
               and context.infrastructure_id]
    if len(matches) > 1:
        raise UnexpectedResponse("Qualification returned conflicting connection boxes for this service.")
    version = matches[0].get("ntd_version") if matches else None
    if _absent(version) or version == "":
        version = None
    elif not valid_id(version):
        raise UnexpectedResponse("Qualification returned an invalid connection-box version.")
    offers = tuple(_normal_offer(_mapping(plan), context, version) for plan in plans)
    if len({offer.plan_id for offer in offers}) != len(offers):
        raise UnexpectedResponse("Qualification returned duplicate plan identifiers.")
    active = context.active_normal_offer if context.technology != "FTTP" or version is not None else None
    return ServicePlanOptions(context.subscription, offers, context.away_plan, context.restriction,
                              context.service_requires_review, version, active, include_esla=context.include_esla)
