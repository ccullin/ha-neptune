"""Neptune Internet read-only Home Assistant integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .const import PLATFORMS

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .coordinator import NeptuneCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry[NeptuneCoordinator]) -> bool:
    """Create the account coordinator and forward read-only platforms."""
    # Keep imports local so the standalone CLI and protocol tests do not need HA.
    from .coordinator import NeptuneCoordinator

    coordinator = NeptuneCoordinator(hass, entry)
    complete = False
    try:
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        complete = True
    finally:
        if not complete:
            await coordinator.async_shutdown()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry[NeptuneCoordinator]) -> bool:
    """Unload platforms and wait for the account's HTTP resources to close."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_shutdown()
    return True
