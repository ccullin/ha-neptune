"""Administrator recovery of one unresolved Away Mode submission; never sends a write."""

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.service import async_register_admin_service

from .const import AWAY_SWITCH_KEY, DOMAIN

_ACKNOWLEDGED = "confirmed_with_neptune"
_SERVICE = "acknowledge_plan_change_resolved"
_SWITCH_SUFFIX = f"_{AWAY_SWITCH_KEY}"


@callback
def async_setup_recovery(hass: HomeAssistant) -> None:
    async def acknowledge(call: ServiceCall) -> None:
        # The admin helper also accepts internal calls without a user. Recovery
        # requires an identified administrator's explicit acknowledgement.
        if call.context.user_id is None:
            raise Unauthorized(context=call.context)
        entity = er.async_get(hass).async_get(call.data[ATTR_ENTITY_ID])
        if (entity is not None and entity.platform == DOMAIN and entity.domain == "switch"
                and entity.unique_id.endswith(_SWITCH_SUFFIX) and entity.config_entry_id is not None):
            entry = hass.config_entries.async_get_entry(entity.config_entry_id)
            if entry is not None and entry.domain == DOMAIN and entry.state is ConfigEntryState.LOADED:
                await entry.runtime_data.async_acknowledge_resolved(entity.unique_id.removesuffix(_SWITCH_SUFFIX))
                return
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="service_not_selected")

    async_register_admin_service(hass, DOMAIN, _SERVICE, acknowledge, schema=vol.Schema({
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required(_ACKNOWLEDGED): vol.All(bool, vol.In((True,))),
    }))
