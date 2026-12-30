"""Small synthetic Single Fetch envelopes for the plan qualification tests."""

import json

from custom_components.neptune.decoder import Special, decode
from custom_components.neptune.parser import PLAN_ROUTE, SERVICE_ROUTE

from .portal_fixtures import fixture

QUALIFY_ROUTE = "routes/portal.internet_.$id.qualify"


def wire(value):
    slots = []

    def ref(item):
        if item is None:
            return -5
        if item is Special.UNDEFINED:
            return -7
        index = len(slots)
        slots.append(None)
        if isinstance(item, dict):
            slots[index] = {f"_{ref(key)}": ref(val) for key, val in item.items()}
        elif isinstance(item, list):
            slots[index] = [ref(val) for val in item]
        else:
            slots[index] = item
        return index

    assert ref(value) == 0
    return json.dumps(slots).encode()


def plan_page(name="normal", *, body=None, details=None, parent=None, away_quote=..., billing_cycle="monthly"):
    root = decode(fixture(name) if body is None else body)
    data = root[PLAN_ROUTE]["data"]
    data["sub"].update({"loc_id": "fixture-location", "technology_type": "FTTP", "infrastructure_id": "fixture-box", "status": 0})
    data["sub"]["plan"]["billing_cycle"] = billing_cycle
    data["sub"].update(details or {})
    root[SERVICE_ROUTE]["data"]["sub"].update(parent or {})
    data["customer"] = {}
    data["awayModePrice"] = {"cents": 4500, "billing": "monthly"} if away_quote is ... else away_quote
    return wire(root)


def normal_plan(plan_id="NBN-750-50", **fields):
    return {
        "neptune_id": plan_id, "name": "Example Normal", "cost": 100, "billing_cycle": "monthly",
        "down_mbps": 750, "up_mbps": 50, "remaining_downstream_bandwidth": 2000,
        "remaining_upstream_bandwidth": 2000, **fields,
    }


def qualified(*plans):
    return wire({QUALIFY_ROUTE: {"data": {
        "plans": list(plans), "ntds": [{"ntdId": "fixture-box", "ntd_version": "V2"}],
    }}})
