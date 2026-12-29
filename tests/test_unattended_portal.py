"""Offline acceptance checks across first read, restart, and routine polling."""

import unittest
from unittest.mock import Mock, call

from custom_components.neptune.client import (
    AccessDenied,
    PlanReadOutcome,
    PlanReader,
    PlanReading,
    ServiceUnavailable,
    SignInRequired,
    check_plan_read,
)
from custom_components.neptune.session import SessionExpired, SessionPlanReader, SignInProvider

_SERVICE_ID = "fictional-service"
_HOME = PlanReading(_SERVICE_ID, "Example home plan", False)
_AWAY = PlanReading(_SERVICE_ID, "Example away plan", True)


def _session(reading):
    reader = Mock(spec=PlanReader)
    reader.read_plan.return_value = reading
    return reader


class UnattendedPortalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.provider = Mock(spec=SignInProvider)

    async def test_restart_can_read_again_without_a_session_from_setup(self):
        setup_session = _session(_HOME)
        restart_session = _session(_AWAY)
        self.provider.sign_in.side_effect = [setup_session, restart_session]

        setup = SessionPlanReader(self.provider)
        self.assertIs(await check_plan_read(setup, _SERVICE_ID), PlanReadOutcome.VERIFIED)

        # A fresh lifecycle represents restart. The fake provider stands in for
        # already configured access; no session storage or user input is involved.
        restarted = SessionPlanReader(self.provider)
        self.assertIs(await check_plan_read(restarted, _SERVICE_ID), PlanReadOutcome.VERIFIED)
        self.assertEqual(await restarted.read_plan(_SERVICE_ID), _AWAY)
        self.assertEqual(self.provider.sign_in.await_args_list, [call(), call()])
        setup_session.read_plan.assert_awaited_once_with(_SERVICE_ID)
        self.assertEqual(restart_session.read_plan.await_args_list, [call(_SERVICE_ID)] * 2)

    async def test_confirmed_expiry_gets_one_replacement_and_reads_the_current_plan(self):
        first, replacement = _session(_HOME), _session(_AWAY)
        self.provider.sign_in.side_effect = [first, replacement]
        runtime = SessionPlanReader(self.provider)
        self.assertEqual(await runtime.read_plan(_SERVICE_ID), _HOME)

        first.read_plan.side_effect = SessionExpired()
        self.assertEqual(await runtime.read_plan(_SERVICE_ID), _AWAY)
        self.assertEqual(self.provider.sign_in.await_args_list, [call(), call()])
        self.assertEqual(first.read_plan.await_args_list, [call(_SERVICE_ID)] * 2)
        replacement.read_plan.assert_awaited_once_with(_SERVICE_ID)

    async def test_replacement_must_still_return_the_selected_service_and_valid_state(self):
        for reading, expected in (
            (PlanReading("other-fictional-service", "Example plan", True), PlanReadOutcome.WRONG_SUBSCRIPTION),
            (PlanReading(_SERVICE_ID, "Example plan", None), PlanReadOutcome.INVALID_READING),
        ):
            with self.subTest(expected=expected):
                first, replacement = _session(_HOME), _session(reading)
                self.provider.sign_in.reset_mock()
                self.provider.sign_in.side_effect = [first, replacement]
                runtime = SessionPlanReader(self.provider)
                self.assertIs(await check_plan_read(runtime, _SERVICE_ID), PlanReadOutcome.VERIFIED)

                first.read_plan.side_effect = SessionExpired()
                self.assertIs(await check_plan_read(runtime, _SERVICE_ID), expected)
                self.assertEqual(self.provider.sign_in.await_args_list, [call(), call()])
                replacement.read_plan.assert_awaited_once_with(_SERVICE_ID)

    async def test_read_failures_do_not_report_cached_success_or_trigger_login(self):
        for error, expected in (
            (SignInRequired, PlanReadOutcome.SIGN_IN_REQUIRED),
            (AccessDenied, PlanReadOutcome.ACCESS_DENIED),
            (ServiceUnavailable, PlanReadOutcome.UNAVAILABLE),
        ):
            with self.subTest(expected=expected):
                first = _session(_HOME)
                self.provider.sign_in.reset_mock()
                self.provider.sign_in.return_value = first
                runtime = SessionPlanReader(self.provider)
                self.assertIs(await check_plan_read(runtime, _SERVICE_ID), PlanReadOutcome.VERIFIED)

                first.read_plan.side_effect = error()
                self.assertIs(await check_plan_read(runtime, _SERVICE_ID), expected)
                self.provider.sign_in.assert_awaited_once_with()
                self.assertEqual(first.read_plan.await_args_list, [call(_SERVICE_ID)] * 2)
