"""Configure or reauthenticate one Neptune account."""

from __future__ import annotations

import probatio
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .account import NoInternetServices, validate_account
from .const import DOMAIN, NAME
from .exceptions import AccessDenied, ReadError, ServiceUnavailable, SignInRequired

_SCHEMA = probatio.Schema({
    probatio.Required(CONF_USERNAME): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
    probatio.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
})


class NeptuneConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, str] | None = None) -> ConfigFlowResult:
        return await self._async_credentials("user", user_input)

    async def async_step_reauth(self, entry_data: dict[str, str]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, str] | None = None) -> ConfigFlowResult:
        return await self._async_credentials("reauth_confirm", user_input)

    async def _async_credentials(self, step: str, user_input: dict[str, str] | None) -> ConfigFlowResult:
        reauth_entry = self._get_reauth_entry() if step == "reauth_confirm" else None
        errors: dict[str, str] = {}
        if user_input is not None:
            username, password = user_input[CONF_USERNAME].strip(), user_input[CONF_PASSWORD]
            if reauth_entry is None:
                self._async_abort_entries_match({CONF_USERNAME: username})
            try:
                if not username or not password:
                    raise SignInRequired()
                unique_id = await validate_account(username, password)
            except SignInRequired:
                errors["base"] = "invalid_auth"
            except AccessDenied:
                errors["base"] = "access_denied"
            except ServiceUnavailable:
                errors["base"] = "cannot_connect"
            except NoInternetServices:
                errors["base"] = "no_services"
            except ReadError:
                errors["base"] = "unexpected_response"
            else:
                await self.async_set_unique_id(unique_id)
                credentials = {CONF_USERNAME: username, CONF_PASSWORD: password}
                if reauth_entry is not None:
                    self._abort_if_unique_id_mismatch(reason="wrong_account")
                    return self.async_update_reload_and_abort(reauth_entry, data=credentials)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=NAME, data=credentials)

        suggestions = {CONF_USERNAME: user_input[CONF_USERNAME]} if user_input else (
            {CONF_USERNAME: reauth_entry.data[CONF_USERNAME]} if reauth_entry else {}
        )
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(_SCHEMA, suggestions),
            errors=errors,
        )
