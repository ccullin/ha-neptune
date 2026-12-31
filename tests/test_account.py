import asyncio
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

from custom_components.neptune.account import NeptuneAccount, NoInternetServices, validate_account
from custom_components.neptune.discovery import InternetService
from custom_components.neptune.exceptions import (
    AccessDenied, InvalidCredentials, RateLimited, ServiceUnavailable, SessionExpired, SignInRequired,
)
from custom_components.neptune.http_portal import PortalAuthError
from custom_components.neptune.transport import FixtureTransport

from .portal_fixtures import SERVICE, fixture

_OTHER = "second-fictional-service"
_IDENTITY = "00000000-0000-0000-0000-000000000011"
_UNIQUE_ID = f"ory:{_IDENTITY}"


class Portal:
    account_id = _IDENTITY
    services = (InternetService("Example Home", SERVICE), InternetService("Example Office", _OTHER))
    failure = None

    def __init__(self):
        self.reads = []

    async def list_services(self):
        if self.failure:
            raise self.failure
        return self.services

    def plan_transport(self, service_id):
        self.reads.append(service_id)
        body = fixture("away") if service_id == SERVICE else fixture("normal").replace(SERVICE.encode(), _OTHER.encode())
        return FixtureTransport(body)


class Auth:
    def __init__(self, *portals):
        self.portals = list(portals)
        self.opened = 0
        self.closed = 0
        self.write_capabilities = []

    @asynccontextmanager
    async def __call__(self, username, password, *, allow_plan_changes):
        self.write_capabilities.append(allow_plan_changes)
        portal = self.portals[self.opened]
        self.opened += 1
        await asyncio.sleep(0)
        if isinstance(portal, Exception):
            raise portal
        try:
            yield portal
        finally:
            self.closed += 1


class AccountTests(unittest.IsolatedAsyncioTestCase):
    def runtime(self, *portals, allow_plan_changes=False):
        auth = Auth(*portals)
        self.enterContext(patch("custom_components.neptune.account.portal_session", auth))
        account = NeptuneAccount("test@example.invalid", "fictional", _UNIQUE_ID, allow_plan_changes=allow_plan_changes)
        self.addAsyncCleanup(account.close)
        return auth, account

    async def test_setup_validates_both_plans_and_closes_temporary_session(self):
        portal = Portal()
        auth = Auth(portal)
        with patch("custom_components.neptune.account.portal_session", auth):
            self.assertEqual(await validate_account("test@example.invalid", "fictional"), _UNIQUE_ID)
        self.assertEqual(portal.reads, [SERVICE, _OTHER])
        self.assertEqual((auth.opened, auth.closed), (1, 1))
        self.assertEqual(auth.write_capabilities, [False])

    async def test_setup_rejects_empty_account_and_has_stable_fallback(self):
        empty = Portal()
        empty.services = ()
        unidentified = Portal()
        unidentified.account_id = None
        auth = Auth(empty, unidentified, unidentified)
        with patch("custom_components.neptune.account.portal_session", auth):
            with self.assertRaises(NoInternetServices):
                await validate_account("test@example.invalid", "fictional")
            account = await validate_account("test@example.invalid", "fictional")
            self.assertTrue(account.startswith("username:"))
            self.assertEqual(account, await validate_account("Test@Example.Invalid", "fictional"))
        self.assertEqual(auth.closed, 3)

    async def test_concurrent_reads_reuse_one_session_and_replace_only_once_on_expiry(self):
        first, replacement = Portal(), Portal()
        auth, account = self.runtime(first, replacement, allow_plan_changes=True)
        for readings in await asyncio.gather(account.read(), account.read()):
            self.assertTrue(readings[SERVICE].subscription.away_active)
            self.assertFalse(readings[_OTHER].subscription.away_active)
        self.assertEqual((auth.opened, auth.closed), (1, 0))
        first.failure = SessionExpired()
        await asyncio.gather(account.read(), account.read())
        self.assertEqual((auth.opened, auth.closed), (2, 1))
        self.assertEqual(auth.write_capabilities, [True, True])
        self.assertEqual(replacement.reads, [SERVICE, _OTHER] * 2)
        await account.close()
        self.assertEqual(auth.closed, 2)
        with self.assertRaises(ServiceUnavailable):
            await account.read()

    async def test_outage_keeps_session_while_denial_closes_it_and_blocks_sign_in(self):
        portal = Portal()
        auth, account = self.runtime(portal)
        await account.read()
        portal.failure = PortalAuthError("service_discovery", "connection_failed")
        with self.assertRaises(ServiceUnavailable):
            await account.read()
        portal.failure = None
        self.assertEqual(len(await account.read()), 2)
        self.assertEqual((auth.opened, auth.closed), (1, 0))
        portal.failure = PortalAuthError("service_discovery", "interactive_challenge_required", 403)
        for _ in range(2):
            with self.assertRaises(AccessDenied):
                await account.read()
        self.assertEqual((auth.opened, auth.closed), (1, 1))

    async def test_sign_in_rate_limit_retains_provider_pause(self):
        auth, account = self.runtime(RateLimited(250), Portal())
        with patch("custom_components.neptune.session.monotonic") as clock:
            clock.return_value = 1000
            with self.assertRaises(RateLimited):
                await account.read()
            clock.return_value += 61  # Longer than the generic sign-in cooldown.
            with self.assertRaises(RateLimited):
                await account.read()
            self.assertEqual(auth.opened, 1)
            clock.return_value += 189
            self.assertEqual(len(await account.read()), 2)
            self.assertEqual(auth.opened, 2)

    async def test_invalid_credentials_and_account_replacement_fail_closed(self):
        with patch("custom_components.neptune.account.portal_session", Auth(PortalAuthError("password", "invalid_credentials", 400))):
            with self.assertRaises(InvalidCredentials):
                await validate_account("test@example.invalid", "fictional")
        different = Portal()
        different.account_id = "00000000-0000-0000-0000-000000000099"
        auth, account = self.runtime(different)
        with self.assertRaises(SignInRequired):
            await account.read()
        self.assertEqual(different.reads, [])
        self.assertEqual((auth.opened, auth.closed), (1, 1))
