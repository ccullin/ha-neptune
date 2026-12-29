import asyncio
import json
import unittest
from unittest.mock import patch

from custom_components.neptune.client import NeptuneClient, PlanReading, PlanReadOutcome, check_plan_read
from custom_components.neptune.decoder import Special
from custom_components.neptune.exceptions import (
    AccessDenied, DecodeError, HTTPError, PortalLoaderError, SessionExpired, SignInRequired, SubscriptionMismatch,
    TransportError, UnexpectedResponse,
)
from custom_components.neptune.models import AWAY_PLAN_ID, PlanState
from custom_components.neptune.parser import PLAN_ROUTE, SERVICE_ROUTE, parse_subscription
from custom_components.neptune.session import SessionPlanReader
from custom_components.neptune.transport import FixtureTransport, Response

from .portal_fixtures import SERVICE, MockTransport, fixture, portal, with_provider_hold


class ParserTests(unittest.TestCase):
    def test_active_and_pending_plan(self):
        sub = parse_subscription(fixture("pending-away"), SERVICE)
        self.assertEqual(sub.service_label, "Holiday House")
        self.assertEqual(sub.current_plan.neptune_id, "NBN-500-50")
        self.assertEqual((sub.current_plan.cost, sub.current_plan.down_mbps, sub.current_plan.up_mbps), (90, 500, 50))
        self.assertEqual(sub.pending_change.plan.neptune_id, AWAY_PLAN_ID)
        self.assertEqual(sub.pending_change.started_at, 1798126408)
        self.assertIs(sub.state, PlanState.SWITCHING_TO_AWAY)
        self.assertIs(parse_subscription(fixture("pending-restore"), SERVICE).state, PlanState.RESTORING_NORMAL)
        self.assertIs(parse_subscription(fixture("away"), SERVICE).state, PlanState.AWAY)
        self.assertIs(parse_subscription(fixture("normal"), SERVICE).state, PlanState.NORMAL)

    def test_missing_fields_or_invalid_types_never_look_idle(self):
        normal = fixture("normal")
        pending = fixture("pending-away")
        for data in (pending.replace(b'"pending_plan_id"', b'"unknown"'),
                     pending.replace(b'1798126408', b'"not a timestamp"'),
                     normal.replace(b'"sub"', b'"other"'), normal.replace(b'"Holiday House"', b'false'),
                     normal.replace(b'"cost",90', b'"cost",true'), normal.replace(b'"plan",', b'"other",')):
            with self.subTest(data=data), self.assertRaises(UnexpectedResponse):
                parse_subscription(data, SERVICE)

    def test_missing_labels_and_pending_plan_details(self):
        normal = fixture("normal").replace(b'"label"', b'"unused_service_name"').replace(
            b'"plan_label"', b'"unused_plan_name"')
        sub = parse_subscription(normal, SERVICE)
        self.assertIsNone(sub.service_label)
        self.assertEqual(sub.current_plan.label, "NBN 500/50")
        sub = parse_subscription(fixture("pending-partial"), SERVICE)
        self.assertEqual(sub.pending_change.reported_plan_id, AWAY_PLAN_ID)
        self.assertEqual(sub.pending_change.label, "Away Mode")
        self.assertIsNone(sub.pending_change.plan)
        self.assertIs(sub.state, PlanState.UNKNOWN)

    def test_provider_hold_is_extracted_verbatim_from_either_route(self):
        reason = "You can change your plan again from 26 Dec 2026."
        self.assertEqual(parse_subscription(fixture("held-away"), SERVICE).plan_change_held_reason, reason)
        for parent, plan in ((reason, ...), (..., reason), ("Other hold", reason), (reason, None)):
            with self.subTest(parent=parent, plan=plan):
                data = with_provider_hold(fixture("away"), service=parent, plan=plan)
                self.assertEqual(parse_subscription(data, SERVICE).plan_change_held_reason, reason)

    def test_omitted_and_empty_hold_fields_mean_clear(self):
        for parent, plan in ((..., ...), ("", ""), ("", ...), (..., "")):
            with self.subTest(parent=parent, plan=plan):
                data = with_provider_hold(fixture("normal"), service=parent, plan=plan)
                self.assertEqual(parse_subscription(data, SERVICE).plan_change_held_reason, "")

    def test_invalid_hold_values_do_not_mean_clear(self):
        for parent, plan in ((None, None), (Special.UNDEFINED, Special.UNDEFINED),
                             (..., None), (None, ""), ("", False), (42, ...)):
            with self.subTest(parent=parent, plan=plan):
                data = with_provider_hold(fixture("normal"), service=parent, plan=plan)
                self.assertIsNone(parse_subscription(data, SERVICE).plan_change_held_reason)

    def test_missing_or_invalid_subscription_objects_cannot_imply_eligibility(self):
        for route in (SERVICE_ROUTE, PLAN_ROUTE):
            for invalid in (..., -5, "data"):
                wire = json.loads(fixture("normal"))
                envelope = wire[wire[0][f"_{wire.index(route)}"]]
                data = wire[envelope[f'_{wire.index("data")}']]
                key = f'_{wire.index("sub")}'
                if invalid is ...:
                    del data[key]
                else:
                    data[key] = wire.index(invalid) if isinstance(invalid, str) else invalid
                with self.subTest(route=route, invalid=invalid), self.assertRaises(UnexpectedResponse):
                    parse_subscription(json.dumps(wire).encode(), SERVICE)

    def test_subscription_id_must_match_in_both_routes(self):
        for route in (SERVICE_ROUTE, PLAN_ROUTE):
            for missing in (False, True):
                wire = json.loads(fixture("normal"))
                envelope = wire[wire[0][f"_{wire.index(route)}"]]
                data = wire[envelope[f'_{wire.index("data")}']]
                sub = wire[data[f'_{wire.index("sub")}']]
                key = f'_{wire.index("id")}'
                if missing:
                    del sub[key]
                else:
                    sub[key] = len(wire)
                    wire.append("SUBSCRIPTION#different-fixture-service")
                with self.subTest(route=route, missing=missing), self.assertRaises(SubscriptionMismatch):
                    parse_subscription(json.dumps(wire).encode(), SERVICE)

    def test_wrong_subscription_id(self):
        with self.assertRaises(SubscriptionMismatch):
            parse_subscription(fixture("normal"), "some-other-service")


def loader_error(route, status=None, *, in_data=False):
    """Insert a fictional loader error into a reference subscription."""
    wire = json.loads(fixture("normal"))
    envelope = wire[wire[0][f"_{wire.index(route)}"]]
    target = wire[envelope[f'_{wire.index("data")}']] if in_data else envelope
    key_index = len(wire)
    wire += ["error", "fictional private detail"]
    if status is None:
        error_index = key_index + 1
    else:
        status_index = len(wire)
        wire += [status, ["ErrorResponse", key_index + 1, status_index, -5]]
        error_index = status_index + 1
    target[f"_{key_index}"] = error_index
    return portal(json.dumps(wire).encode())


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_subscription_with_one_exact_get(self):
        transport = MockTransport("pending-away")
        sub = await NeptuneClient(transport).get_subscription(SERVICE)
        self.assertEqual(sub.current_plan.label, "NBN 500/50")
        self.assertEqual(sub.pending_change.plan.label, "Away Mode")
        self.assertIs(sub.state, PlanState.SWITCHING_TO_AWAY)
        self.assertEqual(transport.requests, [(
            "GET", f"https://www.neptune.net.au/portal/internet/{SERVICE}/plan.data",
            {"Accept": "text/x-script", "Cache-Control": "no-cache"},
        )])

    async def test_fixture_transport_uses_the_same_verified_reader(self):
        client = NeptuneClient(FixtureTransport(fixture("away")))
        self.assertEqual(await client.read_plan(SERVICE), PlanReading(SERVICE, "Away Mode", True))
        self.assertIs(await check_plan_read(client, "different-service"), PlanReadOutcome.WRONG_SUBSCRIPTION)

    async def test_failures_are_distinct_and_do_not_retry(self):
        for reply, expected, outcome in (
            (SessionExpired(), SessionExpired, PlanReadOutcome.SESSION_EXPIRED),
            (Response(401), SignInRequired, PlanReadOutcome.SIGN_IN_REQUIRED),
            (loader_error(PLAN_ROUTE, 401), SignInRequired, PlanReadOutcome.SIGN_IN_REQUIRED),
            (Response(403), AccessDenied, PlanReadOutcome.ACCESS_DENIED),
            (loader_error(SERVICE_ROUTE, 403), AccessDenied, PlanReadOutcome.ACCESS_DENIED),
            (Response(503, {"CF-Mitigated": "challenge"}), AccessDenied, PlanReadOutcome.ACCESS_DENIED),
            (OSError("fictional private detail"), TransportError, PlanReadOutcome.UNAVAILABLE),
            (TimeoutError(), TransportError, PlanReadOutcome.UNAVAILABLE),
            (Response(302, {"Location": "https://example.invalid/"}), UnexpectedResponse,
             PlanReadOutcome.UNEXPECTED_RESPONSE),
            (portal(b'[["SingleFetchRedirect",1],{"_2":3},"redirect","/login"]', 202), UnexpectedResponse,
             PlanReadOutcome.UNEXPECTED_RESPONSE),
            (Response(503), HTTPError, PlanReadOutcome.UNEXPECTED_RESPONSE),
            (Response(200, {"Content-Type": "text/html"}), UnexpectedResponse, PlanReadOutcome.UNEXPECTED_RESPONSE),
            (portal(fixture("normal"), 202), UnexpectedResponse, PlanReadOutcome.UNEXPECTED_RESPONSE),
            (portal(b"not a Turbo Stream"), DecodeError, PlanReadOutcome.UNEXPECTED_RESPONSE),
        ):
            with self.subTest(reply=reply):
                transport = MockTransport(reply, reply)
                client = NeptuneClient(transport)
                with self.assertRaises(expected) as failure:
                    await client.get_subscription(SERVICE)
                self.assertIs(type(failure.exception), expected)
                self.assertNotIn("fictional private detail", str(failure.exception))
                self.assertEqual(transport.methods, ["GET"])
                self.assertIs(await check_plan_read(client, SERVICE), outcome)
                self.assertEqual(transport.methods, ["GET", "GET"])

    async def test_loader_errors_identify_only_the_failed_loader(self):
        for route, label in ((SERVICE_ROUTE, "service"), (PLAN_ROUTE, "plan")):
            for in_data in (False, True):
                with self.subTest(route=route, in_data=in_data):
                    reply = loader_error(route, in_data=in_data)
                    client = NeptuneClient(MockTransport(reply, reply))
                    with self.assertRaisesRegex(PortalLoaderError, f"{label} loader") as failure:
                        await client.get_subscription(SERVICE)
                    self.assertNotIn("fictional private detail", str(failure.exception))
                    self.assertIs(await check_plan_read(client, SERVICE), PlanReadOutcome.PORTAL_LOADER_ERROR)

    async def test_bare_client_times_out_without_retry(self):
        never = asyncio.Event()
        transport = MockTransport(never.wait)
        with patch("custom_components.neptune.client._REQUEST_TIMEOUT", 0.01), self.assertRaises(TransportError):
            await NeptuneClient(transport).get_subscription(SERVICE)
        self.assertEqual(transport.methods, ["GET"])

    async def test_invalid_service_id_does_not_call_transport(self):
        transport = MockTransport()
        with self.assertRaisesRegex(ValueError, "invalid_service_id"):
            await NeptuneClient(transport).get_subscription("../../invalid")
        self.assertEqual(transport.methods, [])

    async def test_session_reader_replaces_only_an_explicitly_expired_portal_session(self):
        for failure, expected, replaced in (
            (SessionExpired(), PlanReadOutcome.VERIFIED, True),
            (Response(401), PlanReadOutcome.SIGN_IN_REQUIRED, False),
            (Response(403), PlanReadOutcome.ACCESS_DENIED, False),
            (Response(503, {"cf-mitigated": "challenge"}), PlanReadOutcome.ACCESS_DENIED, False),
            (Response(302), PlanReadOutcome.UNEXPECTED_RESPONSE, False),
            (OSError(), PlanReadOutcome.UNAVAILABLE, False),
        ):
            with self.subTest(failure=failure):
                first = MockTransport("normal", failure)
                replacement = MockTransport("away")

                class Provider:
                    count = 0

                    async def sign_in(self):
                        self.count += 1
                        return NeptuneClient(first if self.count == 1 else replacement)

                provider = Provider()
                reader = SessionPlanReader(provider)
                self.assertFalse((await reader.read_plan(SERVICE)).away_active)
                self.assertIs(await check_plan_read(reader, SERVICE), expected)
                self.assertEqual(provider.count, 2 if replaced else 1)
                self.assertEqual(first.methods, ["GET", "GET"])
                self.assertEqual(replacement.methods, ["GET"] if replaced else [])
