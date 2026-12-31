"""Neptune integration tests against Home Assistant Core, with no live transport."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
import voluptuous as vol

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState  # noqa: E402
from homeassistant.const import (  # noqa: E402
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import Context  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, Unauthorized  # noqa: E402
from homeassistant.helpers import device_registry as dr, entity_registry as er  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed  # noqa: E402

from custom_components.neptune import account, session  # noqa: E402
from custom_components.neptune.const import CONF_PREFERRED_PLANS, CONF_SELECTED_SERVICES, DOMAIN, NAME, SCAN_INTERVAL  # noqa: E402
from custom_components.neptune.discovery import InternetService  # noqa: E402
from custom_components.neptune.exceptions import AccessDenied, RateLimited, SessionExpired, SignInRequired, UnexpectedResponse  # noqa: E402
from custom_components.neptune.http_portal import PortalAuthError  # noqa: E402
from custom_components.neptune.models import AWAY_PLAN_ID  # noqa: E402
from custom_components.neptune.plan_request import Submission  # noqa: E402
from custom_components.neptune.plans import parse_plan_context, parse_plan_options, parse_plan_snapshot  # noqa: E402
from custom_components.neptune.transport import FixtureTransport  # noqa: E402
from tests.plan_fixtures import normal_plan, plan_page, qualified  # noqa: E402
from tests.portal_fixtures import SERVICE, fixture, portal, with_provider_hold  # noqa: E402

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enable_custom_integrations")]

_SECOND = "example-second"
_ACCOUNT = "00000000-0000-0000-0000-000000000023"
_CREDS = {CONF_USERNAME: "fictional@example.invalid", CONF_PASSWORD: "fictional-password"}
_BOTH = {CONF_SELECTED_SERVICES: [SERVICE, _SECOND],
         CONF_PREFERRED_PLANS: {SERVICE: "TEST-NORMAL", _SECOND: "NBN-500-50"}}


class ProviderSession:
    def __init__(self, provider, allow_plan_changes):
        self._provider = provider
        self.supports_plan_changes = allow_plan_changes

    def __getattr__(self, name):
        return getattr(self._provider, name)

    async def submit_plan_change(self, request, reserve):
        assert self.supports_plan_changes
        return await self._provider.submit_plan_change(request, reserve)


class Provider:
    def __init__(self):
        self.account_id = _ACCOUNT
        self.opened = 0
        self.closed = 0
        self.auth_failure = None
        self.read_failure = None
        self.discovery_reads = 0
        self.plan_reads = []
        self.qualification_reads = []
        self.write_capabilities = []
        self.context_failure = None
        self.control_fields = {}
        self.qualification_failure = None
        self.on_submit = None
        self.submissions = []
        self.offers = {
            SERVICE: [normal_plan(), normal_plan("NBN-2000-200", down_mbps=2000),
                      normal_plan("NBN-1000-100", remaining_downstream_bandwidth=0)],
            _SECOND: [normal_plan("NBN-100-20", down_mbps=100, up_mbps=20)],
        }
        self.services = (InternetService("Example Home", SERVICE), InternetService("Example Office", _SECOND))
        standard = fixture("normal").replace(SERVICE.encode(), _SECOND.encode())
        self.bodies = {SERVICE: fixture("away"), _SECOND: with_provider_hold(standard, service=None, plan=None)}

    @asynccontextmanager
    async def session(self, username, password, *, allow_plan_changes):
        self.opened += 1
        self.write_capabilities.append(allow_plan_changes)
        if self.auth_failure:
            raise self.auth_failure
        try:
            yield ProviderSession(self, allow_plan_changes)
        finally:
            self.closed += 1

    async def list_services(self):
        self.discovery_reads += 1
        if self.read_failure:
            failure, self.read_failure = self.read_failure, None
            raise failure
        return self.services

    def plan_transport(self, service_id):
        self.plan_reads.append(service_id)
        return FixtureTransport(self.bodies[service_id])

    def _plan_response(self, service_id):
        self.plan_reads.append(service_id)
        if self.context_failure:
            raise self.context_failure
        return portal(plan_page(body=self.bodies[service_id], details=self.control_fields))

    async def plan_context(self, service_id):
        return parse_plan_context(self._plan_response(service_id), service_id)

    async def plan_snapshot(self, service_id):
        return parse_plan_snapshot(self._plan_response(service_id), service_id)

    async def qualify_context(self, context):
        if self.qualification_failure:
            raise self.qualification_failure
        service_id = context.subscription.service_id
        self.qualification_reads.append(service_id)
        return parse_plan_options(portal(qualified(*self.offers[service_id])), context)

    async def plan_options(self, service_id):
        return await self.qualify_context(await self.plan_context(service_id))

    async def submit_plan_change(self, request, reserve):
        assert self.on_submit is not None
        async with reserve(request) as mark_sending:
            mark_sending()
            self.submissions.append(request)
            return await self.on_submit(request)


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir):
    """Isolate the real plan-change journal in each HA test."""
    return hass_tmp_config_dir


@pytest.fixture
def advance_poll(hass, monkeypatch):
    """Run real HA-scheduled refreshes with an advanced monotonic clock."""
    original_time = hass.loop.time
    elapsed = 0.0

    def clock():
        return original_time() + elapsed

    monkeypatch.setattr(hass.loop, "time", clock)
    monkeypatch.setattr(hass.loop, "slow_callback_duration", 3600)
    monkeypatch.setattr(session, "monotonic", clock)

    async def advance(seconds):
        nonlocal elapsed
        elapsed += seconds
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    return advance


@pytest.fixture
def provider(monkeypatch):
    fake = Provider()
    monkeypatch.setattr(account, "portal_session", fake.session)
    return fake


async def setup_entry(hass, options=None):
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, data=_CREDS, unique_id=f"ory:{_ACCOUNT}",
                            options=_BOTH if options is None else options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def user_flow(hass, credentials=_CREDS):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(result["flow_id"], credentials)


def entity_id(hass, platform, service_id, key):
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{service_id}_{key}")


async def configure(hass, result, *, options=False, **fields):
    manager = hass.config_entries.options if options else hass.config_entries.flow
    return await manager.async_configure(result["flow_id"], fields)


def schema_field(result, key):
    return next((field, selector) for field, selector in result["data_schema"].schema.items() if field.schema == key)


async def test_config_flow_sets_up_both_devices_and_rejects_duplicate_account(hass, provider):
    result = await user_flow(hass)
    assert result["step_id"] == "services"
    result = await configure(hass, result, selected_services=[])
    assert result["errors"] == {CONF_SELECTED_SERVICES: "select_services"}
    result = await configure(hass, result, selected_services=[SERVICE, _SECOND])
    assert result["step_id"] == "preferred_plan"
    field, selector = schema_field(result, "preferred_plan")
    assert "suggested_value" not in (field.description or {})
    assert [offer["value"] for offer in selector.config["options"]] == ["NBN-750-50"]
    result = await configure(hass, result, preferred_plan="NBN-750-50")
    field, selector = schema_field(result, "preferred_plan")
    assert field.description["suggested_value"] == "NBN-500-50"
    assert [offer["value"] for offer in selector.config["options"]] == ["NBN-500-50", "NBN-100-20"]
    assert "AUD $90.00/month" in selector.config["options"][0]["label"]
    result = await configure(hass, result, preferred_plan="NBN-500-50")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.unique_id == f"ory:{_ACCOUNT}"
    assert entry.state is ConfigEntryState.LOADED
    # Onboarding stays read-only; only the loaded entry's session enables submission.
    assert (provider.opened, provider.closed) == (3, 2)
    assert provider.write_capabilities == [False, False, True]
    assert entry.options == {CONF_SELECTED_SERVICES: [SERVICE, _SECOND],
                             CONF_PREFERRED_PLANS: {SERVICE: "NBN-750-50", _SECOND: "NBN-500-50"}}
    assert provider.qualification_reads == [SERVICE, _SECOND, SERVICE, _SECOND]
    assert provider.plan_reads == [SERVICE, _SECOND, SERVICE, _SECOND]  # One GET per service for the runtime poll.
    assert entry.runtime_data.update_interval == SCAN_INTERVAL

    registry = dr.async_get(hass)
    assert registry.async_get_device_by_identifier((DOMAIN, SERVICE), entry.entry_id).name == "Example Home"
    assert registry.async_get_device_by_identifier((DOMAIN, _SECOND), entry.entry_id).name == "Example Office"
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(entities) == 2 and all(entity.domain == "switch" for entity in entities)
    switch = hass.states.get(entity_id(hass, "switch", SERVICE, "away_mode"))
    assert switch.state == STATE_ON
    assert switch.attributes["current_plan"] == "Away Mode"
    assert switch.attributes["service_name"] == "Example Home"
    assert switch.attributes["pending_plan"] is None
    assert switch.attributes["plan_change_reason"] is None
    assert switch.attributes["plan_change_allowed"]
    blocked_switch = hass.states.get(entity_id(hass, "switch", _SECOND, "away_mode"))
    assert blocked_switch.state == STATE_OFF
    assert blocked_switch.attributes["monthly_cost"] == 90
    assert blocked_switch.attributes["download_mbps"] == 500
    assert blocked_switch.attributes["upload_mbps"] == 50
    assert not blocked_switch.attributes["plan_change_allowed"]
    assert blocked_switch.attributes["plan_change_reason"] == "provider_restriction_unknown"
    assert not provider.submissions

    duplicate = await user_flow(hass, _CREDS | {CONF_USERNAME: "alias@example.invalid"})
    assert duplicate["type"] is FlowResultType.ABORT
    assert duplicate["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert provider.opened == provider.closed


async def test_single_service_skips_selection_and_requires_explicit_plan_from_away(hass, provider):
    provider.services = provider.services[:1]
    result = await user_flow(hass)
    assert result["step_id"] == "preferred_plan"
    field, _ = schema_field(result, "preferred_plan")
    assert "suggested_value" not in (field.description or {})
    assert not hass.config_entries.async_entries(DOMAIN)
    result = await configure(hass, result, preferred_plan="NBN-750-50")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert result["result"].options[CONF_SELECTED_SERVICES] == [SERVICE]
    assert provider.plan_reads == [SERVICE, SERVICE]
    assert provider.qualification_reads == [SERVICE, SERVICE]


async def test_no_qualified_plan_refuses_setup(hass, provider):
    provider.services = provider.services[:1]
    provider.offers[SERVICE] = [normal_plan("NBN-2000-200", down_mbps=2000)]
    result = await user_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_qualified_plans"
    assert not hass.config_entries.async_entries(DOMAIN)
    assert provider.plan_reads == [SERVICE]


async def test_options_deselect_and_restore_service_using_stable_registry_ids(hass, provider):
    entry = await setup_entry(hass)
    assert entry.version == 3
    assert entry.options == _BOTH
    assert entity_id(hass, "switch", SERVICE, "away_mode") is not None
    device_registry = dr.async_get(hass)
    away_device = device_registry.async_get_device_by_identifier((DOMAIN, SERVICE), entry.entry_id)
    away_entity = entity_id(hass, "switch", SERVICE, "away_mode")

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "services"
    result = await configure(hass, result, options=True, selected_services=[_SECOND])
    result = await configure(hass, result, options=True, preferred_plan="NBN-500-50")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.options == {CONF_SELECTED_SERVICES: [_SECOND], CONF_PREFERRED_PLANS: {_SECOND: "NBN-500-50"}}
    assert device_registry.async_get_device_by_identifier((DOMAIN, SERVICE), entry.entry_id) is None
    assert entity_id(hass, "sensor", SERVICE, "current_plan") is None
    assert entity_id(hass, "switch", SERVICE, "away_mode") is None
    assert entity_id(hass, "switch", _SECOND, "away_mode") is not None
    assert hass.states.get(away_entity) is None
    assert provider.plan_reads == [SERVICE, _SECOND, _SECOND, _SECOND]
    assert (provider.opened, provider.closed) == (2, 1)  # Options reused the account's runtime session.
    assert not provider.submissions

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure(hass, result, options=True, selected_services=[SERVICE, _SECOND])
    result = await configure(hass, result, options=True, preferred_plan="NBN-750-50")
    result = await configure(hass, result, options=True, preferred_plan="NBN-500-50")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert device_registry.async_get_device_by_identifier((DOMAIN, SERVICE), entry.entry_id).id == away_device.id
    assert entity_id(hass, "switch", SERVICE, "away_mode") == away_entity
    assert hass.states.get(away_entity).state == STATE_ON
    assert entry.options[CONF_PREFERRED_PLANS][SERVICE] == "NBN-750-50"


async def test_upgrade_preserves_switch_and_device_and_removes_only_native_retired_entities(hass, provider):
    entry = MockConfigEntry(domain=DOMAIN, version=2, title=NAME, data=_CREDS,
                            unique_id=f"ory:{_ACCOUNT}", options=_BOTH)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, SERVICE)})
    registry = er.async_get(hass)
    switch = registry.async_get_or_create("switch", DOMAIN, f"{SERVICE}_away_mode", config_entry=entry,
                                          device_id=device.id, suggested_object_id="custom_away_switch")
    sensor = registry.async_get_or_create("sensor", DOMAIN, f"{SERVICE}_current_plan", config_entry=entry,
                                          device_id=device.id)
    binary = registry.async_get_or_create("binary_sensor", DOMAIN, f"{SERVICE}_away_mode", config_entry=entry,
                                          device_id=device.id)
    unrelated = registry.async_get_or_create("sensor", "rest", "legacy_bridge")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 3 and entry.options == _BOTH
    assert not registry.async_get(sensor.entity_id) and not registry.async_get(binary.entity_id)
    assert registry.async_get(unrelated.entity_id)
    assert registry.async_get(switch.entity_id).device_id == device.id
    assert hass.states.get(switch.entity_id).state == STATE_ON
    assert not provider.submissions


async def test_upgrade_without_service_selection_never_guesses_a_service_or_plan(hass, provider):
    entry = await setup_entry(hass, {})
    assert entry.version == 3 and entry.options == {}
    assert not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert not provider.opened and not provider.submissions


async def test_options_never_substitute_disappeared_preference_or_add_unselected_services(hass, provider):
    options = {CONF_SELECTED_SERVICES: [_SECOND], CONF_PREFERRED_PLANS: {_SECOND: "NBN-100-20"}}
    entry = MockConfigEntry(domain=DOMAIN, version=2, title=NAME, data=_CREDS, unique_id=f"ory:{_ACCOUNT}", options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entity_id(hass, "sensor", SERVICE, "current_plan") is None
    assert provider.plan_reads == [_SECOND]
    provider.offers[_SECOND] = []  # The active normal plan is still displayable, but the configured target vanished.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure(hass, result, options=True, selected_services=[_SECOND])
    assert result["step_id"] == "preferred_plan"
    assert result["errors"] == {"preferred_plan": "plan_unavailable"}
    field, selector = schema_field(result, "preferred_plan")
    assert "suggested_value" not in (field.description or {})
    assert [plan["value"] for plan in selector.config["options"]] == ["NBN-500-50"]
    assert entry.options == options  # Just opening the options flow changed nothing.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.options == options
    assert provider.plan_reads == [_SECOND, _SECOND, _SECOND]


@pytest.mark.parametrize(("failure", "error"), [
    (PortalAuthError("password", "invalid_credentials", 400), "invalid_auth"),
    (PortalAuthError("portal_entry", "interactive_challenge_required", 403), "access_denied"),
    (PortalAuthError("identity_entry", "connection_failed"), "cannot_connect"),
    (PortalAuthError("flow_lookup", "invalid_json", 200), "unexpected_response"),
    (None, "no_services"),
])
async def test_config_flow_normalizes_failures(hass, provider, failure, error):
    provider.auth_failure = failure
    provider.services = ()
    result = await user_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert not hass.config_entries.async_entries(DOMAIN)
    assert not provider.plan_reads


async def test_coordinator_updates_with_stable_ids_reuses_cookies_and_unloads(hass, provider):
    third = "example-third"
    entry = await setup_entry(hass, _BOTH | {CONF_SELECTED_SERVICES: [SERVICE, _SECOND, third]})
    coordinator = entry.runtime_data
    original_entity = entity_id(hass, "switch", SERVICE, "away_mode")
    original_device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, SERVICE), entry.entry_id)
    provider.services = (InternetService("Renamed Home", SERVICE),)
    provider.bodies[SERVICE] = fixture("custom-normal")
    await coordinator.async_refresh()
    assert provider.opened == 1
    assert original_entity == entity_id(hass, "switch", SERVICE, "away_mode")
    assert hass.states.get(original_entity).attributes["current_plan"] == "Example Normal"
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, SERVICE), entry.entry_id)
    assert device.id == original_device.id
    assert device.name == "Renamed Home"
    assert hass.states.get(entity_id(hass, "switch", _SECOND, "away_mode")).state == STATE_UNAVAILABLE

    provider.services += (InternetService("Example New Service", third),)
    provider.bodies[third] = fixture("normal").replace(SERVICE.encode(), third.encode())
    provider.offers[third] = [normal_plan()]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert dr.async_get(hass).async_get_device_by_identifier((DOMAIN, third), entry.entry_id).name == "Example New Service"
    assert len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)) == 3

    provider.read_failure = PortalAuthError("service_discovery", "connection_failed")
    await coordinator.async_refresh()
    assert hass.states.get(original_entity).state == STATE_UNAVAILABLE
    await coordinator.async_refresh()
    assert hass.states.get(original_entity).attributes["current_plan"] == "Example Normal"
    assert provider.opened == 1

    provider.read_failure = SessionExpired()
    await coordinator.async_refresh()
    assert hass.states.get(original_entity).attributes["current_plan"] == "Example Normal"
    assert (provider.opened, provider.closed) == (2, 1)
    assert not provider.submissions
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert provider.closed == 2


async def test_one_snapshot_preserves_confirmed_state_and_recovers_eligibility(hass, provider, caplog):
    provider.bodies[SERVICE] = fixture("normal")
    entry = await setup_entry(hass, _CONTROL)
    coord = entry.runtime_data
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    normal = hass.states.get(switch)
    assert normal.state == STATE_OFF and normal.attributes["plan_change_allowed"]

    provider.control_fields = {"loc_id": None}
    await coord.async_refresh()
    state = hass.states.get(switch)
    assert state.state == STATE_OFF and state.attributes["current_plan"] == normal.attributes["current_plan"]
    assert state.attributes["plan_change_reason"] == "data_unavailable"
    assert "control context: unexpected_response" in caplog.text

    provider.control_fields = {}
    provider.qualification_failure = UnexpectedResponse("do not log this payload")
    await coord.async_refresh()
    state = hass.states.get(switch)
    assert state.state == STATE_OFF and not state.attributes["plan_change_allowed"]
    assert "qualification: unexpected_response" in caplog.text
    assert "do not log this payload" not in caplog.text and SERVICE not in caplog.text

    provider.qualification_failure = None
    provider.bodies[SERVICE] = with_provider_hold(
        fixture("normal"), service=..., plan="You can change your plan again from 31 Dec 2026.",
    )
    await coord.async_refresh()
    held = hass.states.get(switch)
    assert held.state == STATE_OFF and held.attributes["plan_change_reason"] == "provider_plan_hold"
    assert held.attributes["next_change_date"] == "2026-12-31" and held.attributes["next_change_at"] is None
    assert held.attributes["provider_restriction_reason"] == "You can change your plan again from 31 Dec 2026."

    provider.bodies[SERVICE] = fixture("normal")
    await coord.async_refresh()
    clear = hass.states.get(switch)
    assert clear.state == STATE_OFF and clear.attributes["plan_change_allowed"]
    assert clear.attributes["next_change_date"] is None and clear.attributes["provider_restriction_reason"] is None
    assert provider.plan_reads == [SERVICE] * 5
    assert provider.opened == 1 and not provider.submissions


@pytest.mark.parametrize(("failure", "reauth"), [(AccessDenied(), False), (SignInRequired(), True)])
async def test_qualification_auth_failure_keeps_verified_state_and_stops_access(hass, provider, failure, reauth):
    entry = await setup_entry(hass)
    coord = entry.runtime_data
    provider.plan_reads.clear()
    provider.qualification_failure = failure
    await coord.async_refresh()
    await hass.async_block_till_done()
    first = hass.states.get(entity_id(hass, "switch", SERVICE, "away_mode"))
    second = hass.states.get(entity_id(hass, "switch", _SECOND, "away_mode"))
    assert first.state == STATE_ON and not first.attributes["plan_change_allowed"]
    assert second.state == STATE_UNAVAILABLE
    assert coord.update_interval is None and provider.plan_reads == [SERVICE]
    assert provider.opened == provider.closed == 1 and not provider.submissions
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(flow["context"]["source"] == SOURCE_REAUTH for flow in flows) is reauth


async def test_access_denial_halts_polling_without_retry_or_reauth(hass, provider):
    entry = await setup_entry(hass)
    coordinator = entry.runtime_data
    provider.read_failure = PortalAuthError("service_discovery", "request_denied_or_challenged", 403)
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert coordinator.update_interval is None
    await coordinator.async_refresh()
    assert provider.opened == provider.closed == 1
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_access_denial_at_setup_does_not_schedule_an_authentication_retry(hass, provider):
    provider.auth_failure = PortalAuthError("portal_entry", "interactive_challenge_required", 403)
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, data=_CREDS, unique_id=f"ory:{_ACCOUNT}", options=_BOTH)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert provider.opened == 1
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_invalid_credentials_start_native_reauth(hass, provider):
    provider.auth_failure = PortalAuthError("password", "invalid_credentials", 400)
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, data=_CREDS, unique_id=f"ory:{_ACCOUNT}", options=_BOTH)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(flow["context"]["source"] == SOURCE_REAUTH for flow in flows)
    assert provider.opened == 1


async def test_reauth_updates_credentials_for_same_account_and_reloads(hass, provider):
    entry = await setup_entry(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id}, data=entry.data,
    )
    assert result["step_id"] == "reauth_confirm"
    updated = _CREDS | {CONF_PASSWORD: "replacement-fictional-password"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], updated)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data == updated
    assert entry.unique_id == f"ory:{_ACCOUNT}"
    assert entry.state is ConfigEntryState.LOADED
    assert provider.opened == 3
    assert provider.closed == 2
    assert not provider.submissions


async def test_reauth_rejects_a_different_account(hass, provider):
    entry = await setup_entry(hass)
    provider.account_id = "00000000-0000-0000-0000-000000000024"
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id}, data=entry.data,
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _CREDS | {CONF_USERNAME: "other@example.invalid"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data == _CREDS


_CONTROL = {CONF_SELECTED_SERVICES: [SERVICE], CONF_PREFERRED_PLANS: {SERVICE: "TEST-NORMAL"}}


async def switch_action(hass, switch, action):
    await hass.services.async_call("switch", action, {"entity_id": switch}, blocking=True)


async def test_switch_never_optimistic_and_confirmed_change_does_not_block_reverse(hass, provider):
    provider.offers[SERVICE] = [normal_plan("TEST-NORMAL")]
    started, release = asyncio.Event(), asyncio.Event()

    async def submit(request):
        assert request.target == "TEST-NORMAL"
        assert await hass.async_add_executor_job(Path(hass.config.path(".storage", "neptune.plan_change_journal")).is_file)
        started.set()
        await release.wait()
        provider.bodies[SERVICE] = fixture("custom-normal")
        return Submission.UNVERIFIED

    provider.on_submit = submit
    entry = await setup_entry(hass, _CONTROL)
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    assert hass.states.get(switch).attributes["plan_change_allowed"]
    operation = asyncio.create_task(switch_action(hass, switch, "turn_off"))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        state = hass.states.get(switch)
        assert state.state == STATE_ON
        assert state.attributes["plan_change_in_progress"]
        assert state.attributes["plan_change_reason"] == "local_submission_in_progress"
        assert state.attributes["pending_plan"] == "Example Normal"
        assert state.attributes["current_plan"] == "Away Mode"
        with pytest.raises(HomeAssistantError) as error:
            await switch_action(hass, switch, "turn_off")
        assert error.value.translation_key == "local_operation_in_progress"
    finally:
        release.set()
        await operation
    assert len(provider.submissions) == 1
    assert hass.states.get(switch).state == STATE_OFF
    attrs = hass.states.get(switch).attributes
    assert attrs["current_plan"] == "Example Normal" and attrs["pending_plan"] is None
    assert attrs["plan_change_allowed"]
    assert attrs["plan_change_reason"] is None
    assert attrs["next_change_at"] is None
    assert not attrs["plan_change_in_progress"]

    async def restore_away(request):
        assert request.target == AWAY_PLAN_ID
        provider.bodies[SERVICE] = fixture("away")
        return Submission.UNVERIFIED

    provider.on_submit = restore_away
    await hass.config_entries.async_unload(entry.entry_id)
    hass.data.pop("neptune.plan_change_journal")  # Re-read durable storage, not the in-memory journal.
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await switch_action(hass, switch, "turn_on")
    assert hass.states.get(switch).state == STATE_ON
    assert len(provider.submissions) == 2


async def test_async_pending_keeps_switch_off_then_poll_reconciles_after_reload(hass, provider):
    provider.bodies[SERVICE] = fixture("normal")
    provider.offers[SERVICE] = [normal_plan("TEST-NORMAL")]

    async def submit(request):
        assert request.target == AWAY_PLAN_ID
        provider.bodies[SERVICE] = fixture("pending-away")
        return Submission.UNVERIFIED

    provider.on_submit = submit
    entry = await setup_entry(hass, _CONTROL)
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    await switch_action(hass, switch, "turn_on")  # Matching pending readback is not a service error.
    pending = hass.states.get(switch)
    assert pending.state == STATE_OFF
    assert pending.attributes["plan_change_in_progress"]
    assert not pending.attributes["plan_change_allowed"]
    assert pending.attributes["plan_change_reason"] == "provider_change_pending"
    assert pending.attributes["pending_plan"] == "Away Mode"
    assert pending.attributes["current_plan"] == "NBN 500/50"
    assert pending.attributes["next_change_at"] is None
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(switch).state == STATE_OFF
    assert hass.states.get(switch).attributes["plan_change_in_progress"]
    assert entry.runtime_data.changes.journal.attempt(SERVICE).unresolved_target == AWAY_PLAN_ID
    with pytest.raises(HomeAssistantError) as error:
        await switch_action(hass, switch, "turn_on")
    assert error.value.translation_key == "provider_change_pending"
    assert len(provider.submissions) == 1

    provider.bodies[SERVICE] = fixture("away")
    await entry.runtime_data.async_refresh()
    state = hass.states.get(switch)
    assert state.state == STATE_ON
    assert not state.attributes["plan_change_in_progress"]
    assert state.attributes["plan_change_allowed"]
    assert state.attributes["next_change_at"] is None
    assert len(provider.submissions) == 1


@pytest.mark.parametrize(("failure", "key", "reauth"), [
    (SignInRequired(), "change_auth_required", True),
    (AccessDenied(), "change_access_denied", False),
])
async def test_switch_auth_failures_stop_and_use_native_ha_handling(hass, provider, failure, key, reauth):
    provider.offers[SERVICE] = [normal_plan("TEST-NORMAL")]
    entry = await setup_entry(hass, _CONTROL)
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    provider.context_failure = failure
    with pytest.raises(HomeAssistantError) as error:
        await switch_action(hass, switch, "turn_off")
    await hass.async_block_till_done()
    assert error.value.translation_key == key
    assert hass.states.get(switch).state == STATE_UNAVAILABLE
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(flow["context"]["source"] == SOURCE_REAUTH for flow in flows) is reauth
    assert entry.runtime_data.update_interval is None
    assert not provider.submissions
    assert provider.opened == provider.closed == 1


async def test_switch_uses_fresh_qualification_after_advisory_becomes_stale(hass, provider):
    provider.offers[SERVICE] = [normal_plan("TEST-NORMAL")]
    entry = await setup_entry(hass, _CONTROL)
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    assert hass.states.get(switch).attributes["plan_change_allowed"]
    provider.offers[SERVICE] = []
    with pytest.raises(HomeAssistantError) as error:
        await switch_action(hass, switch, "turn_off")
    assert error.value.translation_key == "target_not_qualified"
    await entry.runtime_data.async_refresh()
    assert hass.states.get(switch).attributes["plan_change_reason"] == "target_not_qualified"
    assert hass.states.get(switch).state == STATE_ON
    assert not provider.submissions


async def test_recovery_clears_only_local_record_and_requires_admin_confirmation(
    hass, provider, hass_admin_user, hass_read_only_user,
):
    provider.bodies[SERVICE] = fixture("normal")  # A different normal plan from the preference.

    async def unknown_reply(request):
        return Submission.UNVERIFIED  # Provider doesn't confirm either outcome.

    provider.on_submit = unknown_reply
    entry = await setup_entry(hass, _CONTROL)
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    with pytest.raises(HomeAssistantError) as error:
        await switch_action(hass, switch, "turn_on")
    assert error.value.translation_key == "local_submission_unconfirmed"

    await hass.config_entries.async_unload(entry.entry_id)
    hass.data.pop("neptune.plan_change_journal")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(switch).attributes["plan_change_in_progress"]
    with pytest.raises(HomeAssistantError) as error:
        await switch_action(hass, switch, "turn_off")
    assert error.value.translation_key == "local_submission_unconfirmed"

    async def acknowledge(user_id, confirmed=True):
        await hass.services.async_call(
            DOMAIN, "acknowledge_plan_change_resolved", {"entity_id": switch, "confirmed_with_neptune": confirmed},
            blocking=True, context=Context(user_id=user_id),
        )

    with pytest.raises(vol.Invalid):
        await acknowledge(hass_admin_user.id, False)
    with pytest.raises(Unauthorized):
        await acknowledge(hass_read_only_user.id)
    with pytest.raises(Unauthorized):
        await acknowledge(None)
    assert hass.states.get(switch).attributes["plan_change_in_progress"]

    # Refuse to clear when a fresh read reports pending, even if the dashboard was stale.
    provider.bodies[SERVICE] = fixture("pending-away")
    with pytest.raises(HomeAssistantError) as error:
        await acknowledge(hass_admin_user.id)
    assert error.value.translation_key == "provider_change_pending"
    assert hass.states.get(switch).attributes["plan_change_in_progress"]

    # Neptune confirms no request is outstanding. The provider hold still applies to future changes.
    provider.bodies[SERVICE] = fixture("held-normal")
    await acknowledge(hass_admin_user.id)
    assert entry.runtime_data.changes.journal.attempt(SERVICE) is None
    state = hass.states.get(switch)
    assert state.state == STATE_OFF
    assert not state.attributes["plan_change_in_progress"]
    assert state.attributes["plan_change_reason"] == "provider_plan_hold"
    with pytest.raises(HomeAssistantError) as error:
        await switch_action(hass, switch, "turn_on")
    assert error.value.translation_key == "provider_plan_hold"
    await switch_action(hass, switch, "turn_off")
    await switch_action(hass, switch, "turn_off")
    assert len(provider.submissions) == 1


async def test_routine_30_minute_poll_uses_provider_hold_not_the_display_date(hass, provider, advance_poll):
    normal = fixture("normal")

    def hold(date):
        return with_provider_hold(normal, service=..., plan=f"You can change your plan again from {date}.")

    provider.bodies[SERVICE] = hold("1 Jan 2000")
    entry = await setup_entry(hass, _CONTROL)
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    assert entry.runtime_data.update_interval == SCAN_INTERVAL
    assert hass.states.get(switch).attributes["next_change_date"] == "2000-01-01"
    assert not hass.states.get(switch).attributes["plan_change_allowed"]

    await advance_poll(1790)
    assert provider.plan_reads == [SERVICE]
    await advance_poll(11)
    assert provider.plan_reads == [SERVICE] * 2
    assert not hass.states.get(switch).attributes["plan_change_allowed"]

    # A new far-future date is still just display text; clearing the actual hold
    # does not wait for that date. The backend never schedules a change.
    provider.bodies[SERVICE] = hold("31 Dec 2099")
    await advance_poll(1801)
    assert hass.states.get(switch).attributes["next_change_date"] == "2099-12-31"
    assert not hass.states.get(switch).attributes["plan_change_allowed"]
    provider.bodies[SERVICE] = normal
    await advance_poll(1801)
    assert hass.states.get(switch).attributes["plan_change_allowed"]
    assert hass.states.get(switch).attributes["next_change_date"] is None
    assert not provider.submissions


async def test_adaptive_poll_publishes_late_completion_for_only_watched_service(hass, provider, advance_poll):
    provider.bodies[SERVICE] = fixture("normal")
    provider.offers[SERVICE] = [normal_plan("TEST-NORMAL")]
    entry = await setup_entry(hass)
    coord = entry.runtime_data
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    other = entity_id(hass, "switch", _SECOND, "away_mode")
    initial_other = hass.states.get(other).attributes.copy()

    async def send(request):
        assert request.target == AWAY_PLAN_ID
        provider.bodies[SERVICE] = fixture("pending-away")
        return Submission.UNVERIFIED

    provider.on_submit = send
    await switch_action(hass, switch, "turn_on")
    state = hass.states.get(switch)
    assert state.state == STATE_OFF and state.attributes["pending_plan"] == "Away Mode"
    assert not state.attributes["plan_change_allowed"]
    assert coord.update_interval == timedelta(seconds=30)
    assert provider.plan_reads == [SERVICE, _SECOND, SERVICE, SERVICE]
    assert provider.qualification_reads == [SERVICE, _SECOND, SERVICE]  # Submission preflight only.
    assert provider.discovery_reads == 2  # Setup and preflight, not readback.

    # Stay pending longer than the old initial verification window.
    for _ in range(6):
        await advance_poll(31)
    assert hass.states.get(switch).state == STATE_OFF
    assert coord.update_interval == timedelta(seconds=60)
    assert provider.plan_reads[4:] == [SERVICE] * 6
    assert provider.qualification_reads == [SERVICE, _SECOND, SERVICE]
    assert provider.discovery_reads == 2
    assert hass.states.get(other).attributes == initial_other

    provider.bodies[SERVICE] = fixture("away")
    await advance_poll(61)
    state = hass.states.get(switch)
    assert state.state == STATE_ON and not state.attributes["plan_change_in_progress"]
    assert state.attributes["plan_change_allowed"]
    assert coord.changes.journal.attempt(SERVICE) is None
    assert coord.update_interval == SCAN_INTERVAL
    assert provider.qualification_reads == [SERVICE, _SECOND, SERVICE, SERVICE]
    assert len(provider.submissions) == 1 and provider.opened == 1


async def test_other_services_keep_their_routine_poll_during_a_long_pending_change(hass, provider, advance_poll):
    provider.bodies[SERVICE] = fixture("pending-away")
    entry = await setup_entry(hass)
    provider.bodies[_SECOND] = fixture("away").replace(SERVICE.encode(), _SECOND.encode())
    await advance_poll(1790)
    assert provider.plan_reads == [SERVICE, _SECOND, SERVICE]
    assert entry.runtime_data.update_interval.total_seconds() == pytest.approx(10, abs=1)
    await advance_poll(11)
    assert provider.plan_reads[-2:] == [SERVICE, _SECOND]
    assert provider.qualification_reads == [_SECOND, _SECOND]
    assert hass.states.get(entity_id(hass, "switch", _SECOND, "away_mode")).state == STATE_ON
    assert entry.runtime_data.update_interval == timedelta(seconds=300)
    assert not provider.submissions


async def test_restart_discovers_pending_without_a_local_attempt(hass, provider, advance_poll):
    provider.bodies[SERVICE] = fixture("pending-away")
    entry = await setup_entry(hass, _CONTROL)
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    assert entry.runtime_data.update_interval == timedelta(seconds=30)
    assert entry.runtime_data.changes.journal.attempt(SERVICE) is None
    assert hass.states.get(switch).attributes["plan_change_reason"] == "provider_change_pending"
    assert not provider.qualification_reads

    provider.bodies[SERVICE] = fixture("away")
    await advance_poll(31)
    assert hass.states.get(switch).state == STATE_ON
    assert entry.runtime_data.update_interval == SCAN_INTERVAL
    assert not provider.submissions


async def test_pending_recovers_from_transient_failure_and_obeys_retry_after(hass, provider, advance_poll):
    provider.bodies[SERVICE] = fixture("pending-away")
    entry = await setup_entry(hass, _CONTROL)
    coord = entry.runtime_data
    switch = entity_id(hass, "switch", SERVICE, "away_mode")
    provider.context_failure = UnexpectedResponse("simulated transient read error")
    await advance_poll(31)
    assert hass.states.get(switch).state == STATE_UNAVAILABLE
    assert coord.update_interval == timedelta(seconds=30)

    provider.context_failure = RateLimited(150)
    await advance_poll(31)
    assert coord.update_interval.total_seconds() == pytest.approx(150, abs=1)
    count = len(provider.plan_reads)
    await coord.async_request_refresh()  # Cards cannot bypass the provider's pause.
    await advance_poll(70)
    assert len(provider.plan_reads) == count

    provider.context_failure = None
    provider.bodies[SERVICE] = fixture("away")
    await advance_poll(81)
    assert len(provider.plan_reads) == count + 1
    assert hass.states.get(switch).state == STATE_ON
    assert coord.update_interval == SCAN_INTERVAL
    assert provider.opened == 1 and not provider.submissions


async def test_standard_update_entity_refreshes_immediately_and_coalesces_tabs(hass, provider):
    assert await async_setup_component(hass, "homeassistant", {})
    await setup_entry(hass)
    first = entity_id(hass, "switch", SERVICE, "away_mode")
    second = entity_id(hass, "switch", _SECOND, "away_mode")
    provider.bodies[SERVICE] = fixture("normal")
    await asyncio.gather(*(hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": switch}, blocking=True,
    ) for switch in (first, second, first, second)))
    assert hass.states.get(first).state == STATE_OFF
    assert provider.plan_reads == [SERVICE, _SECOND] * 2
    assert provider.discovery_reads == 2 and provider.opened == 1
    assert not provider.submissions
