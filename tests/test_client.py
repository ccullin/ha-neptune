import unittest
from unittest.mock import AsyncMock, Mock

from custom_components.neptune.client import (
    AccessDenied,
    PlanReadOutcome,
    PlanReader,
    PlanReading,
    ServiceUnavailable,
    SignInRequired,
    check_plan_read,
)

_SERVICE_ID = "test-subscription"


class CheckPlanReadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.reader = Mock(spec=PlanReader)
        self.assertIsInstance(self.reader.read_plan, AsyncMock)

    async def test_checks_one_read_for_the_selected_service(self):
        self.reader.read_plan.return_value = PlanReading(_SERVICE_ID, "Example plan", False)
        self.assertIs(await check_plan_read(self.reader, _SERVICE_ID), PlanReadOutcome.VERIFIED)
        self.reader.read_plan.assert_awaited_once_with(_SERVICE_ID)

    async def test_invalid_service_id_does_not_call_reader(self):
        for bad_id in ("", "../other", "example/extra", "a" * 129):
            with self.subTest(bad_id=bad_id):
                self.assertIs(
                    await check_plan_read(self.reader, bad_id), PlanReadOutcome.INVALID_SERVICE_ID
                )
        self.reader.read_plan.assert_not_awaited()

    async def test_wrong_service_cannot_verify_the_read(self):
        self.reader.read_plan.return_value = PlanReading("other-test-subscription", "Example plan", True)
        self.assertIs(await check_plan_read(self.reader, _SERVICE_ID), PlanReadOutcome.WRONG_SUBSCRIPTION)
        self.reader.read_plan.assert_awaited_once_with(_SERVICE_ID)

    async def test_missing_or_malformed_plan_data(self):
        for reading in (
            None,
            PlanReading(_SERVICE_ID, "  ", False),
            PlanReading(_SERVICE_ID, "Example plan", "false"),
            PlanReading(None, "Example plan", True),
        ):
            with self.subTest(reading=reading):
                self.reader.read_plan.return_value = reading
                self.assertIs(await check_plan_read(self.reader, _SERVICE_ID), PlanReadOutcome.INVALID_READING)

    async def test_distinguishes_reauth_denial_and_outage_without_retrying(self):
        for error, outcome in (
            (SignInRequired, PlanReadOutcome.SIGN_IN_REQUIRED),
            (AccessDenied, PlanReadOutcome.ACCESS_DENIED),
            (ServiceUnavailable, PlanReadOutcome.UNAVAILABLE),
        ):
            with self.subTest(error=error):
                self.reader.read_plan.reset_mock()
                self.reader.read_plan.side_effect = error("not returned to caller")
                self.assertIs(await check_plan_read(self.reader, _SERVICE_ID), outcome)
                self.reader.read_plan.assert_awaited_once_with(_SERVICE_ID)
