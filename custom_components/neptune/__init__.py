"""Neptune Internet Home Assistant integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .const import DOMAIN, ENTRY_VERSION, PLATFORMS

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.typing import ConfigType

    from .coordinator import NeptuneCoordinator


def _validate_config(config: ConfigType) -> ConfigType:
    # Keep HA imports out of the standalone client's package initialization.
    from homeassistant.helpers import config_validation as cv

    return cv.config_entry_only_config_schema(DOMAIN)(config)


CONFIG_SCHEMA = _validate_config


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register recovery and the bundled dashboard module once per HA process."""
    from .frontend import async_setup_card
    from .recovery import async_setup_recovery

    async_setup_recovery(hass)
    await async_setup_card(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry[NeptuneCoordinator]) -> bool:
    """Preserve credentials, selections and preferences; never infer a plan."""
    if entry.version in (1, 2):
        hass.config_entries.async_update_entry(entry, version=ENTRY_VERSION)
    return entry.version == ENTRY_VERSION


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry[NeptuneCoordinator]) -> bool:
    """Create the account coordinator and forward entity platforms."""
    # Keep imports local so the standalone CLI and protocol tests do not need HA.
    from .coordinator import NeptuneCoordinator

    coordinator = NeptuneCoordinator(hass, entry)
    complete = False
    try:
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        _remove_retired_entities(hass, entry.entry_id)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        if coordinator.selected_services is not None:
            _remove_deselected_devices(hass, entry.entry_id, coordinator.selected_services)
        complete = True
    finally:
        if not complete:
            await coordinator.async_shutdown()
    return True


def _remove_retired_entities(hass: HomeAssistant, entry_id: str) -> None:
    from homeassistant.helpers import entity_registry as er

    entities = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entities, entry_id):
        if entity.platform == DOMAIN and entity.domain in ("sensor", "binary_sensor"):
            entities.async_remove(entity.entity_id)


def _remove_deselected_devices(hass: HomeAssistant, entry_id: str, selected: frozenset[str]) -> None:
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    # HA retains deleted registry records so re-adding by the same identifiers
    # restores the device and entity IDs. A missing provider read is not a deselection.
    deselected = [device for device in dr.async_entries_for_config_entry(devices, entry_id) if any(
        domain == DOMAIN and service_id not in selected for domain, service_id in device.identifiers
    )]
    removed = {device.id for device in deselected}
    for entity in er.async_entries_for_config_entry(entities, entry_id):
        if entity.device_id in removed:
            entities.async_remove(entity.entity_id)
    for device in deselected:
        devices.async_remove_device(device.id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry[NeptuneCoordinator]) -> bool:
    """Unload platforms and wait for the account's HTTP resources to close."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_shutdown()
    return True
