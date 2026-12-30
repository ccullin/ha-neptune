"""Configure selected services and read-only preferred plan settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

import probatio
from homeassistant.config_entries import ConfigEntryState, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .account import NeptuneAccount, NoInternetServices, discover_account, validate_account
from .const import CONF_PREFERRED_PLANS, CONF_SELECTED_SERVICES, DOMAIN, ENTRY_VERSION, NAME
from .exceptions import AccessDenied, ReadError, ServiceUnavailable, SignInRequired

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .coordinator import NeptuneCoordinator
    from .discovery import InternetService
    from .plans import PlanOffer

_SCHEMA = probatio.Schema({
    probatio.Required(CONF_USERNAME): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
    probatio.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
})
_PLAN = "preferred_plan"


def _flow_error(error: ReadError) -> str:
    if isinstance(error, SignInRequired):
        return "invalid_auth"
    if isinstance(error, AccessDenied):
        return "access_denied"
    if isinstance(error, ServiceUnavailable):
        return "cannot_connect"
    if isinstance(error, NoInternetServices):
        return "no_services"
    return "unexpected_response"


def _plan_label(plan: PlanOffer) -> str:
    details = []
    if plan.down_mbps is not None and plan.up_mbps is not None:
        details.append(f"{plan.down_mbps:g}/{plan.up_mbps:g} Mbps")
    if plan.cost is not None:
        details.append(f"AUD ${plan.cost:.2f}/month")
    name = plan.name or "Internet plan"
    return f"{name} — {', '.join(details)}" if details else name


class _PlanSettingsFlow:
    """Share selection and validation between onboarding and options."""

    _services: dict[str, InternetService]
    _previous_services: tuple[str, ...] | None = None
    _previous_plans: dict[str, str] = {}
    _selected: tuple[str, ...]
    _choices: dict[str, tuple[PlanOffer, ...]]
    _active: dict[str, str]
    _preferences: dict[str, str]

    async def _async_select_services(self) -> ConfigFlowResult:
        if len(self._services) == 1:
            return await self._async_qualify(tuple(self._services))
        return await self.async_step_services()

    async def async_step_services(self, user_input: dict | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            selected = tuple(dict.fromkeys(user_input.get(CONF_SELECTED_SERVICES, ())))
            if selected and set(selected) <= self._services.keys():
                return await self._async_qualify(selected)
            errors[CONF_SELECTED_SERVICES] = "select_services"
        defaults = self._services if self._previous_services is None else self._previous_services
        suggested = [service_id for service_id in defaults if service_id in self._services]
        selector = SelectSelector(SelectSelectorConfig(
            options=[{"value": service_id, "label": service.name} for service_id, service in self._services.items()],
            multiple=True,
            mode=SelectSelectorMode.LIST,
        ))
        return self.async_show_form(
            step_id="services",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema({probatio.Required(CONF_SELECTED_SERVICES): selector}),
                {CONF_SELECTED_SERVICES: suggested},
            ),
            errors=errors,
        )

    async def _async_qualify(self, selected: tuple[str, ...]) -> ConfigFlowResult:
        try:
            qualifications = await self._async_read_qualifications(selected)
        except ReadError as error:
            return self.async_abort(reason=_flow_error(error))
        self._choices = {service_id: options.preferred_normal_choices() for service_id, options in qualifications.items()}
        for service_id, choices in self._choices.items():
            if not choices:
                return self.async_abort(reason="no_qualified_plans", description_placeholders={
                    "service": self._services[service_id].name,
                })
        self._selected = selected
        self._active = {service_id: options.subscription.current_plan.neptune_id
                        for service_id, options in qualifications.items() if not options.subscription.away_active}
        self._preferences = {}
        return await self.async_step_preferred_plan()

    async def async_step_preferred_plan(self, user_input: dict | None = None) -> ConfigFlowResult:
        service_id = self._selected[len(self._preferences)]
        choices = self._choices[service_id]
        by_id = {plan.plan_id: plan for plan in choices}
        errors = {}
        if user_input is not None:
            if (plan_id := user_input.get(_PLAN)) in by_id:
                self._preferences[service_id] = plan_id
                if len(self._preferences) == len(self._selected):
                    return self._async_finish({
                        CONF_SELECTED_SERVICES: list(self._selected), CONF_PREFERRED_PLANS: self._preferences,
                    })
                return await self.async_step_preferred_plan()
            errors[_PLAN] = "plan_unavailable"
        previous = self._previous_plans.get(service_id)
        if previous is not None and previous not in by_id:
            # A disappeared preference must not default to a different product.
            errors[_PLAN] = "plan_unavailable"
        suggested = previous if previous is not None else self._active.get(service_id)
        selector = SelectSelector(SelectSelectorConfig(
            options=[{"value": plan.plan_id, "label": _plan_label(plan)} for plan in choices],
            mode=SelectSelectorMode.DROPDOWN,
        ))
        return self.async_show_form(
            step_id="preferred_plan",
            description_placeholders={"service": self._services[service_id].name},
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema({probatio.Required(_PLAN): selector}),
                {_PLAN: suggested} if suggested in by_id else {},
            ),
            errors=errors,
        )


class NeptuneConfigFlow(_PlanSettingsFlow, ConfigFlow, domain=DOMAIN):
    VERSION = ENTRY_VERSION

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> NeptuneOptionsFlow:
        return NeptuneOptionsFlow()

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
                if reauth_entry is not None:
                    unique_id = await validate_account(username, password)
                else:
                    unique_id, services = await discover_account(username, password)
            except ReadError as error:
                errors["base"] = _flow_error(error)
            else:
                await self.async_set_unique_id(unique_id)
                credentials = {CONF_USERNAME: username, CONF_PASSWORD: password}
                if reauth_entry is not None:
                    self._abort_if_unique_id_mismatch(reason="wrong_account")
                    return self.async_update_reload_and_abort(reauth_entry, data=credentials)
                self._abort_if_unique_id_configured()
                self._credentials = credentials
                self._services = {service.service_id: service for service in services}
                return await self._async_select_services()

        suggestions = {CONF_USERNAME: user_input[CONF_USERNAME]} if user_input else (
            {CONF_USERNAME: reauth_entry.data[CONF_USERNAME]} if reauth_entry else {}
        )
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(_SCHEMA, suggestions),
            errors=errors,
        )

    async def _async_read_qualifications(self, selected: tuple[str, ...]):
        reader = NeptuneAccount(self._credentials[CONF_USERNAME], self._credentials[CONF_PASSWORD], self.unique_id)
        try:
            return await reader.qualify(selected)
        finally:
            await reader.close()

    def _async_finish(self, settings: dict) -> ConfigFlowResult:
        return self.async_create_entry(title=NAME, data=self._credentials, options=settings)


class NeptuneOptionsFlow(_PlanSettingsFlow, OptionsFlowWithReload):
    def _account_reader(self) -> tuple[NeptuneAccount, bool]:
        entry: ConfigEntry[NeptuneCoordinator] = self.config_entry
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data.account, False
        return NeptuneAccount(entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD], entry.unique_id), True

    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        reader, temporary = self._account_reader()
        try:
            services = await reader.list_services()
        except ReadError as error:
            return self.async_abort(reason=_flow_error(error))
        finally:
            if temporary:
                await reader.close()
        if not services:
            return self.async_abort(reason="no_services")
        self._services = {service.service_id: service for service in services}
        self._previous_services = self.config_entry.options.get(CONF_SELECTED_SERVICES)
        self._previous_plans = self.config_entry.options.get(CONF_PREFERRED_PLANS, {})
        return await self._async_select_services()

    async def _async_read_qualifications(self, selected: tuple[str, ...]):
        reader, temporary = self._account_reader()
        try:
            return await reader.qualify(selected)
        finally:
            if temporary:
                await reader.close()

    def _async_finish(self, settings: dict) -> ConfigFlowResult:
        return self.async_create_entry(data=self.config_entry.options | settings)
