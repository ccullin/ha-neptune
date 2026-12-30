"""Serve the bundled card and register it with the Home Assistant frontend."""

from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

CARD_URL = "/neptune_card/neptune-away-mode-card.js"


async def async_setup_card(hass: HomeAssistant) -> None:
    if hass.http is None:
        return  # Headless Home Assistant still supports the switch and automations.
    asset = Path(__file__).parent / "www" / "neptune-away-mode-card.js"
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(asset), False)])
    if "frontend" in hass.config.components:
        from homeassistant.components.frontend import add_extra_js_url

        add_extra_js_url(hass, CARD_URL)
