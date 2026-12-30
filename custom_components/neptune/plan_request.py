"""Evidence-supported form for the one same-service portal action."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import Enum, auto
from urllib.parse import urlencode

from .client import plan_data_url
from .models import AWAY_PLAN_ID, Subscription
from .validation import valid_id


class Submission(Enum):
    UNVERIFIED = auto()
    RATE_LIMITED = auto()


def confirmed(subscription: Subscription, target: str) -> bool:
    return subscription.pending_change is None and subscription.current_plan.neptune_id == target


@dataclass(frozen=True)
class PlanChangeRequest:
    service_id: str = field(repr=False)
    target: str = field(repr=False)
    ntd_version: str | None = None
    include_esla: bool | None = None

    @property
    def url(self) -> str:
        return plan_data_url(self.service_id)

    def encode(self) -> bytes:
        if not valid_id(self.service_id) or not valid_id(self.target) or self.service_id == self.target:
            raise ValueError("Invalid service or plan identifier.")
        fields = {"subId": f"SUBSCRIPTION#{self.service_id}", "planID": self.target, "action": "update"}
        if self.target != AWAY_PLAN_ID:
            if not valid_id(self.ntd_version) or self.include_esla is not False:
                raise ValueError("The residential normal-plan form could not be verified.")
            fields.update(includeESLA="false", ntdVersion=self.ntd_version)
        elif self.ntd_version is not None or self.include_esla is not None:
            raise ValueError("Unexpected fields for the Away Mode form.")
        return urlencode(fields).encode("ascii")


# The context persists a reservation and supplies a marker for the point at
# which a send becomes possible. Exiting before that marker releases it.
ReservePlanChange = Callable[[PlanChangeRequest], AbstractAsyncContextManager[Callable[[], None]]]
