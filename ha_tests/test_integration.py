"""Neptune integration tests against Home Assistant Core, with no live transport."""

from contextlib import asynccontextmanager

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState  # noqa: E402
from homeassistant.const import (  # noqa: E402
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.helpers import device_registry as dr, entity_registry as er  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.neptune import account  # noqa: E402
from custom_components.neptune.const import DOMAIN, NAME, SCAN_INTERVAL  # noqa: E402
from custom_components.neptune.discovery import InternetService  # noqa: E402
from custom_components.neptune.exceptions import SessionExpired  # noqa: E402
from custom_components.neptune.http_portal import PortalAuthError  # noqa: E402
from custom_components.neptune.transport import FixtureTransport  # noqa: E402
from tests.portal_fixtures import SERVICE, fixture, with_provider_hold  # noqa: E402

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enable_custom_integrations")]

_SECOND = "example-second"
_ACCOUNT = "00000000-0000-0000-0000-000000000023"
_CREDS = {CONF_USERNAME: "fictional@example.invalid", CONF_PASSWORD: "fictional-password"}


class Provider:
    def __init__(self):
        self.account_id = _ACCOUNT
        self.opened = 0
        self.closed = 0
        self.auth_failure = None
        self.read_failure = None
        self.plan_reads = []
        self.services = (InternetService("Example Home", SERVICE), InternetService("Example Office", _SECOND))
        standard = fixture("normal").replace(SERVICE.encode(), _SECOND.encode())
        self.bodies = {SERVICE: fixture("away"), _SECOND: with_provider_hold(standard, service=None, plan=None)}

    @asynccontextmanager
    async def session(self, username, password):
        self.opened += 1
        if self.auth_failure:
            raise self.auth_failure
        try:
            yield self
        finally:
            self.closed += 1

    async def list_services(self):
        if self.read_failure:
            failure, self.read_failure = self.read_failure, None
            raise failure
        return self.services

    def plan_transport(self, service_id):
        self.plan_reads.append(service_id)
        return FixtureTransport(self.bodies[service_id])


@pytest.fixture
def provider(monkeypatch):
    fake = Provider()
    monkeypatch.setattr(account, "portal_session", fake.session)
    return fake


async def setup_entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, data=_CREDS, unique_id=f"ory:{_ACCOUNT}")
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


async def test_config_flow_sets_up_both_devices_and_rejects_duplicate_account(hass, provider):
    result = await user_flow(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.unique_id == f"ory:{_ACCOUNT}"
    assert entry.state is ConfigEntryState.LOADED
    # Validation closes its own session; the entry owns a separate live session.
    assert (provider.opened, provider.closed) == (2, 1)
    assert provider.plan_reads == [SERVICE, _SECOND] * 2
    assert entry.runtime_data.update_interval == SCAN_INTERVAL

    registry = dr.async_get(hass)
    assert registry.async_get_device_by_identifier((DOMAIN, SERVICE), entry.entry_id).name == "Example Home"
    assert registry.async_get_device_by_identifier((DOMAIN, _SECOND), entry.entry_id).name == "Example Office"
    assert len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)) == 16
    assert hass.states.get(entity_id(hass, "sensor", SERVICE, "current_plan")).state == "Away Mode"
    assert hass.states.get(entity_id(hass, "binary_sensor", SERVICE, "away_mode")).state == STATE_ON
    assert hass.states.get(entity_id(hass, "binary_sensor", _SECOND, "away_mode")).state == STATE_OFF
    cost = hass.states.get(entity_id(hass, "sensor", _SECOND, "monthly_cost"))
    assert float(cost.state) == 90
    assert cost.attributes["unit_of_measurement"] == "AUD"
    speed = hass.states.get(entity_id(hass, "sensor", _SECOND, "download_speed"))
    assert float(speed.state) == 500
    assert speed.attributes["unit_of_measurement"] == "Mbit/s"
    assert hass.states.get(entity_id(hass, "sensor", SERVICE, "pending_plan")).state == STATE_UNKNOWN
    assert hass.states.get(entity_id(hass, "binary_sensor", _SECOND, "provider_plan_change_hold")).state == STATE_UNKNOWN
    assert not any(item.domain == "switch" for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id))

    duplicate = await user_flow(hass, _CREDS | {CONF_USERNAME: "alias@example.invalid"})
    assert duplicate["type"] is FlowResultType.ABORT
    assert duplicate["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert provider.opened == provider.closed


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
    entry = await setup_entry(hass)
    coordinator = entry.runtime_data
    original_entity = entity_id(hass, "sensor", SERVICE, "current_plan")
    original_device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, SERVICE), entry.entry_id)
    provider.services = (InternetService("Renamed Home", SERVICE),)
    provider.bodies[SERVICE] = fixture("custom-normal")
    await coordinator.async_refresh()
    assert provider.opened == 1
    assert original_entity == entity_id(hass, "sensor", SERVICE, "current_plan")
    assert hass.states.get(original_entity).state == "Example Normal"
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, SERVICE), entry.entry_id)
    assert device.id == original_device.id
    assert device.name == "Renamed Home"
    assert hass.states.get(entity_id(hass, "sensor", _SECOND, "current_plan")).state == STATE_UNAVAILABLE

    third = "example-third"
    provider.services += (InternetService("Example New Service", third),)
    provider.bodies[third] = fixture("normal").replace(SERVICE.encode(), third.encode())
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert dr.async_get(hass).async_get_device_by_identifier((DOMAIN, third), entry.entry_id).name == "Example New Service"
    assert len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)) == 24

    provider.read_failure = PortalAuthError("service_discovery", "connection_failed")
    await coordinator.async_refresh()
    assert hass.states.get(original_entity).state == STATE_UNAVAILABLE
    await coordinator.async_refresh()
    assert hass.states.get(original_entity).state == "Example Normal"
    assert provider.opened == 1

    provider.read_failure = SessionExpired()
    await coordinator.async_refresh()
    assert hass.states.get(original_entity).state == "Example Normal"
    assert (provider.opened, provider.closed) == (2, 1)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert provider.closed == 2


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
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, data=_CREDS, unique_id=f"ory:{_ACCOUNT}")
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert provider.opened == 1
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_invalid_credentials_start_native_reauth(hass, provider):
    provider.auth_failure = PortalAuthError("password", "invalid_credentials", 400)
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, data=_CREDS, unique_id=f"ory:{_ACCOUNT}")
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
