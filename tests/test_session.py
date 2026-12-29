import asyncio
import unittest
from unittest.mock import Mock, patch

from custom_components.neptune.client import (
    AccessDenied,
    PlanReader,
    PlanReading,
    ServiceUnavailable,
    SignInRequired,
)
from custom_components.neptune.session import SessionExpired, SessionPlanReader, SignInProvider

_SERVICE_ID = "test-subscription"
_PLAN = PlanReading(_SERVICE_ID, "Example plan", False)


class SessionPlanReaderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.old = Mock(spec=PlanReader)
        self.old.read_plan.return_value = _PLAN
        self.new = Mock(spec=PlanReader)
        self.new.read_plan.return_value = _PLAN
        self.provider = Mock(spec=SignInProvider)
        self.provider.sign_in.side_effect = [self.old, self.new]
        self.reader = SessionPlanReader(self.provider)

    async def test_reuses_session_without_a_calendar_based_login(self):
        for now in (0, 31 * 86400):
            with patch("custom_components.neptune.session.monotonic", return_value=now):
                self.assertEqual(await self.reader.read_plan(_SERVICE_ID), _PLAN)
        self.provider.sign_in.assert_awaited_once_with()
        self.assertEqual(self.old.read_plan.await_count, 2)

    async def test_expiry_replaces_session_once_even_with_overlapping_reads(self):
        await self.reader.read_plan(_SERVICE_ID)

        async def expired(_):
            await asyncio.sleep(0)
            raise SessionExpired()

        self.old.read_plan.side_effect = expired
        readings = await asyncio.gather(self.reader.read_plan(_SERVICE_ID), self.reader.read_plan(_SERVICE_ID))
        self.assertEqual(readings, [_PLAN, _PLAN])
        self.assertEqual(self.provider.sign_in.await_count, 2)  # initial plus replacement
        self.assertEqual(self.old.read_plan.await_count, 2)  # initial plus expiry
        self.assertEqual(self.new.read_plan.await_count, 2)  # read replay plus second caller

    async def test_rejecting_replacement_requires_user_action_without_repeating_login(self):
        await self.reader.read_plan(_SERVICE_ID)
        self.old.read_plan.side_effect = SessionExpired()
        self.new.read_plan.side_effect = SessionExpired()
        for _ in range(2):
            with self.assertRaises(SignInRequired):
                await self.reader.read_plan(_SERVICE_ID)
        self.assertEqual(self.provider.sign_in.await_count, 2)
        self.new.read_plan.assert_awaited_once_with(_SERVICE_ID)

    async def test_first_session_rejected_does_not_retry_sign_in(self):
        self.old.read_plan.side_effect = SessionExpired()
        with self.assertRaises(SignInRequired):
            await self.reader.read_plan(_SERVICE_ID)
        self.provider.sign_in.assert_awaited_once_with()

    async def test_read_outage_does_not_sign_in_again(self):
        await self.reader.read_plan(_SERVICE_ID)
        self.old.read_plan.side_effect = ServiceUnavailable()
        with self.assertRaises(ServiceUnavailable):
            await self.reader.read_plan(_SERVICE_ID)
        self.old.read_plan.side_effect = None
        self.assertEqual(await self.reader.read_plan(_SERVICE_ID), _PLAN)
        self.provider.sign_in.assert_awaited_once_with()

    async def test_access_denied_or_interactive_prompt_does_not_sign_in_again(self):
        for error in (AccessDenied, SignInRequired):
            with self.subTest(error=error):
                self.provider.sign_in.reset_mock()
                self.provider.sign_in.side_effect = [self.old]
                self.old.read_plan.side_effect = error()
                reader = SessionPlanReader(self.provider)
                for _ in range(2):
                    with self.assertRaises(error):
                        await reader.read_plan(_SERVICE_ID)
                self.provider.sign_in.assert_awaited_once_with()

    async def test_interactive_sign_in_failure_stays_blocked(self):
        self.provider.sign_in.side_effect = SignInRequired()
        for _ in range(2):
            with self.assertRaises(SignInRequired):
                await self.reader.read_plan(_SERVICE_ID)
        self.provider.sign_in.assert_awaited_once_with()

    async def test_transient_sign_in_failure_waits_before_trying_again(self):
        self.provider.sign_in.side_effect = [ServiceUnavailable(), self.old]
        for now in (1, 60):
            with patch("custom_components.neptune.session.monotonic", return_value=now):
                with self.assertRaises(ServiceUnavailable):
                    await self.reader.read_plan(_SERVICE_ID)
        self.provider.sign_in.assert_awaited_once_with()
        with patch("custom_components.neptune.session.monotonic", return_value=61):
            self.assertEqual(await self.reader.read_plan(_SERVICE_ID), _PLAN)
        self.assertEqual(self.provider.sign_in.await_count, 2)
