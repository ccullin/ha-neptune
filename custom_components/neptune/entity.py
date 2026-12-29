"""Common device identity and account-coordinator entities."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .account import ServiceReading
from .const import DOMAIN, NAME
from .discovery import PORTAL_HOME

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import NeptuneCoordinator


class NeptuneEntity(CoordinatorEntity["NeptuneCoordinator"]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: NeptuneCoordinator, reading: ServiceReading, key: str) -> None:
        super().__init__(coordinator)
        self._service_id = reading.service.service_id
        self._attr_unique_id = f"{self._service_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._service_id)},
            name=reading.service.name,
            manufacturer=NAME,
            configuration_url=PORTAL_HOME,
        )

    @property
    def reading(self) -> ServiceReading | None:
        return self.coordinator.data.get(self._service_id)

    @property
    def available(self) -> bool:
        return super().available and self.reading is not None


@callback
def async_add_service_entities(
    entry: ConfigEntry[NeptuneCoordinator],
    async_add_entities: AddConfigEntryEntitiesCallback,
    build: Callable[[NeptuneCoordinator, ServiceReading], Iterable[NeptuneEntity]],
) -> None:
    """Add each service once, including services discovered on later updates."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new() -> None:
        additions = []
        for service_id, reading in coordinator.data.items():
            if service_id not in known:
                known.add(service_id)
                additions.extend(build(coordinator, reading))
        if additions:
            async_add_entities(additions)

    entry.async_on_unload(coordinator.async_add_listener(add_new))
    add_new()
