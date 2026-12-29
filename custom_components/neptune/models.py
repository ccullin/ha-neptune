"""Provider observations, independent of authentication and local write state."""

from dataclasses import dataclass, field
from enum import Enum, StrEnum

AWAY_PLAN_ID = "SLC-NBN-10-10"


class PlanReadOutcome(Enum):
    """Fixed diagnostic categories, without account data."""

    VERIFIED = "verified"
    INVALID_SERVICE_ID = "invalid_service_id"
    WRONG_SUBSCRIPTION = "wrong_subscription"
    INVALID_READING = "invalid_reading"
    SIGN_IN_REQUIRED = "sign_in_required"
    SESSION_EXPIRED = "session_expired"
    ACCESS_DENIED = "access_denied"
    UNAVAILABLE = "unavailable"
    UNEXPECTED_RESPONSE = "unexpected_response"
    PORTAL_LOADER_ERROR = "portal_loader_error"


class PlanState(StrEnum):
    NORMAL = "normal"
    AWAY = "away"
    SWITCHING_TO_AWAY = "switching_to_away"
    RESTORING_NORMAL = "restoring_normal"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Plan:
    neptune_id: str
    label: str = field(repr=False)
    cost: float
    down_mbps: float
    up_mbps: float


@dataclass(frozen=True)
class PendingPlanChange:
    plan: Plan | None
    started_at: int | None
    reported_plan_id: str | int | None = field(default=None, repr=False)
    reported_label: str | None = field(default=None, repr=False)

    @property
    def label(self) -> str:
        return self.plan.label if self.plan else self.reported_label or "Unknown plan"


@dataclass(frozen=True)
class Subscription:
    service_id: str = field(repr=False)
    service_label: str | None = field(repr=False)
    current_plan: Plan
    pending_change: PendingPlanChange | None
    plan_change_started_at: int | None
    # Nonempty is a provider hold. Empty means clear in both loaders;
    # None means the provider returned an unrecognized restriction value.
    plan_change_held_reason: str | None = field(default=None, repr=False)

    @property
    def away_active(self) -> bool:
        return self.current_plan.neptune_id == AWAY_PLAN_ID

    @property
    def state(self) -> PlanState:
        if self.pending_change:
            if self.pending_change.plan is None:
                return PlanState.UNKNOWN
            target = self.pending_change.plan.neptune_id
            if target == self.current_plan.neptune_id:
                return PlanState.UNKNOWN
            if target == AWAY_PLAN_ID:
                return PlanState.SWITCHING_TO_AWAY
            if self.away_active:
                return PlanState.RESTORING_NORMAL
            return PlanState.UNKNOWN
        return PlanState.AWAY if self.away_active else PlanState.NORMAL
