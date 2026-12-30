"""An Away Mode switch backed only by confirmed Neptune subscription state."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity

from .const import AWAY_SWITCH_KEY
from .entity import NeptuneEntity, async_add_service_entities
from .plans import provider_hold_date
from .validation import valid_label

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import NeptuneCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[NeptuneCoordinator], async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    selected = entry.runtime_data.selected_services
    if selected:
        async_add_service_entities(entry, async_add_entities, lambda coordinator, reading: (
            (AwayModeSwitch(coordinator, reading, AWAY_SWITCH_KEY),) if reading.service.service_id in selected else ()
        ))


class AwayModeSwitch(NeptuneEntity, SwitchEntity):
    _attr_translation_key = AWAY_SWITCH_KEY

    @property
    def is_on(self) -> bool | None:
        reading = self.reading
        return reading.subscription.away_active if reading else None

    @property
    def extra_state_attributes(self) -> dict[str, bool | str | float | None]:
        attributes = self.coordinator.change_eligibility(self._service_id).attributes()
        if (reading := self.reading) is None:
            return attributes
        sub = reading.subscription
        plan = sub.current_plan
        hold = sub.plan_change_held_reason if valid_label(sub.plan_change_held_reason) else None
        return attributes | {
            "neptune_away_mode": True,
            "service_name": reading.service.name,
            "current_plan": plan.label,
            "monthly_cost": plan.cost,
            "download_mbps": plan.down_mbps,
            "upload_mbps": plan.up_mbps,
            "pending_plan": self.coordinator.changes.pending_label(sub),
            "provider_restriction_reason": hold,
            "next_change_date": provider_hold_date(hold),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_away_mode(self._service_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_away_mode(self._service_id, False)
