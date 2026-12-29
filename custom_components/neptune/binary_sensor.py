"""Read-only Away Mode, pending change, and provider hold binary sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity, BinarySensorEntityDescription
from homeassistant.const import EntityCategory

from .entity import NeptuneEntity, async_add_service_entities
from .models import Subscription

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .account import ServiceReading
    from .coordinator import NeptuneCoordinator


@dataclass(frozen=True, kw_only=True)
class NeptuneBinarySensorDescription(BinarySensorEntityDescription):
    value: Callable[[Subscription], bool | None]


def _provider_hold(subscription: Subscription) -> bool | None:
    hold = subscription.plan_change_held_reason
    return bool(hold) if hold is not None else None


_BINARY_SENSORS = (
    NeptuneBinarySensorDescription(key="away_mode", translation_key="away_mode", value=lambda sub: sub.away_active),
    NeptuneBinarySensorDescription(
        key="plan_change_in_progress", translation_key="plan_change_in_progress", value=lambda sub: sub.pending_change is not None,
        device_class=BinarySensorDeviceClass.RUNNING, entity_category=EntityCategory.DIAGNOSTIC,
    ),
    NeptuneBinarySensorDescription(
        key="provider_plan_change_hold", translation_key="provider_plan_change_hold", value=_provider_hold,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[NeptuneCoordinator], async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_service_entities(entry, async_add_entities, lambda coordinator, reading: (
        NeptuneBinarySensor(coordinator, reading, description) for description in _BINARY_SENSORS
    ))


class NeptuneBinarySensor(NeptuneEntity, BinarySensorEntity):
    entity_description: NeptuneBinarySensorDescription

    def __init__(self, coordinator: NeptuneCoordinator, reading: ServiceReading, description: NeptuneBinarySensorDescription) -> None:
        self.entity_description = description
        super().__init__(coordinator, reading, description.key)

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value(reading.subscription) if (reading := self.reading) else None
