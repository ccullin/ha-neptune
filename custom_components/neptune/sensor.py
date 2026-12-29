"""Read-only plan, price, speed and pending plan sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.const import EntityCategory, UnitOfDataRate

from .entity import NeptuneEntity, async_add_service_entities
from .models import Subscription

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .account import ServiceReading
    from .coordinator import NeptuneCoordinator


@dataclass(frozen=True, kw_only=True)
class NeptuneSensorDescription(SensorEntityDescription):
    value: Callable[[Subscription], str | float | None]


def _pending_plan(subscription: Subscription) -> str | None:
    if (change := subscription.pending_change) is None:
        return None
    return change.plan.label if change.plan is not None else change.reported_label


_SENSORS = (
    NeptuneSensorDescription(key="current_plan", translation_key="current_plan", value=lambda sub: sub.current_plan.label),
    NeptuneSensorDescription(
        key="monthly_cost", translation_key="monthly_cost", value=lambda sub: sub.current_plan.cost,
        native_unit_of_measurement="AUD", device_class=SensorDeviceClass.MONETARY,
    ),
    NeptuneSensorDescription(
        key="download_speed", translation_key="download_speed", value=lambda sub: sub.current_plan.down_mbps,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND, device_class=SensorDeviceClass.DATA_RATE,
    ),
    NeptuneSensorDescription(
        key="upload_speed", translation_key="upload_speed", value=lambda sub: sub.current_plan.up_mbps,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND, device_class=SensorDeviceClass.DATA_RATE,
    ),
    NeptuneSensorDescription(
        key="pending_plan", translation_key="pending_plan", value=_pending_plan, entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[NeptuneCoordinator], async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_service_entities(entry, async_add_entities, lambda coordinator, reading: (
        NeptuneSensor(coordinator, reading, description) for description in _SENSORS
    ))


class NeptuneSensor(NeptuneEntity, SensorEntity):
    entity_description: NeptuneSensorDescription

    def __init__(self, coordinator: NeptuneCoordinator, reading: ServiceReading, description: NeptuneSensorDescription) -> None:
        self.entity_description = description
        super().__init__(coordinator, reading, description.key)

    @property
    def native_value(self) -> str | float | None:
        return self.entity_description.value(reading.subscription) if (reading := self.reading) else None
