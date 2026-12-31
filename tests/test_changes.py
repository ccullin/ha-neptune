"""End-to-end change checks with a socket-free replacement for the HTTP session."""

import asyncio
import unittest
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch
from urllib.parse import parse_qs

from custom_components.neptune.account import NeptuneAccount
from custom_components.neptune.changes import Attempt, AwayModeChanges, ChangeBlocked, ChangeJournal, Reason
from custom_components.neptune.client import plan_data_url
from custom_components.neptune.exceptions import AccessDenied, RateLimited, SignInRequired, SubscriptionMismatch, UnexpectedResponse
from custom_components.neptune.http_portal import PortalAuthError, portal_session
from custom_components.neptune.models import AWAY_PLAN_ID
from custom_components.neptune.plan_request import PlanChangeRequest
from custom_components.neptune.plans import parse_plan_context, parse_plan_options
from tests.plan_fixtures import normal_plan, plan_page, qualified
from tests.portal_fixtures import SERVICE, portal
from tests.test_http_portal import FakeHTTP, Reply, discovered_services, replies

_TARGET = "TEST-NORMAL"
_NOW = 1800000000


def data(body, status=200):
    return Reply(status, {"Content-Type": "text/x-script"}, body=body)


def reads(page, catalogue=...):
    sequence = [discovered_services((SERVICE, "Example fixture")), data(page)]
    if catalogue is not None:
        sequence.append(data(qualified(normal_plan(_TARGET)) if catalogue is ... else catalogue))
    return sequence


class MemoryStore:
    def __init__(self):
        self.data = None
        self.fail = False

    async def load(self):
        return deepcopy(self.data)

    async def save(self, data):
        if self.fail:
            raise OSError
        self.data = deepcopy(data)


class IsolatedHTTP(FakeHTTP):
    paused = False

    def __init__(self, sequence, storage):
        super().__init__(sequence)
        self.storage = storage
        self.sending = asyncio.Event()
        self.release = asyncio.Event()

    @asynccontextmanager
    async def request(self, method, url, **kwargs):
        if method == "POST" and str(url).endswith("/plan.data"):
            # Make ordering (durability before possible send) an assertion at the wire boundary.
            assert any(value["unresolved_target"] for value in self.storage.data["attempts"].values())
            self.sending.set()
            if self.paused:
                await self.release.wait()
        async with super().request(method, url, **kwargs) as reply:
            yield reply

    @property
    def posts(self):
        return [call for call in self.calls if call[:2] == ("POST", plan_data_url(SERVICE))]


class ChangeTests(unittest.IsolatedAsyncioTestCase):
    @contextmanager
    def scenario(self, sequence, *, store=None, instant=_NOW, enabled=True, target=_TARGET):
        store = store if store is not None else MemoryStore()
        http = IsolatedHTTP(replies()[:6] + sequence, store)
        journal = ChangeJournal(store)
        api = NeptuneAccount("fictional", "fictional", None, allow_plan_changes=enabled)
        self.addAsyncCleanup(api.close)
        controller = AwayModeChanges(api, journal, frozenset({SERVICE}), {SERVICE: target}, lambda: None,
                                     clock=lambda: instant)

        # Exercise the real account and portal factory, including authentication,
        # against an in-memory transport that cannot open a socket.
        with patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http):
            yield controller, http, store

    async def test_poll_qualifies_the_single_subscription_read_without_writing(self):
        sequence = reads(plan_page())[1:]  # Account polling already discovered this service.
        with self.scenario(sequence) as (ctrl, http, store):
            snapshot = await ctrl.account.control_snapshot(SERVICE)
            self.assertTrue(snapshot.context_verified)
            options, supported = snapshot.qualified
            self.assertTrue(supported)
            self.assertIs(options.subscription, snapshot.subscription)
            self.assertEqual([call[0] for call in http.calls[6:]], ["GET", "GET"])
            self.assertEqual(http.calls[6][1], plan_data_url(SERVICE))
            self.assertIn("/qualify.data?", http.calls[7][1])
            self.assertFalse(http.posts)
            self.assertIsNone(store.data)

    async def test_away_submission_uses_one_same_origin_form_and_uncached_confirmation(self):
        with self.scenario(reads(plan_page()) + [Reply(200), data(plan_page("away"))]) as (ctrl, http, _):
            await ctrl.change(SERVICE, True)
            (method, url, form, headers, cookies), = http.posts
            self.assertEqual((method, url), ("POST", plan_data_url(SERVICE)))
            self.assertEqual(parse_qs(form.decode()), {"subId": [f"SUBSCRIPTION#{SERVICE}"],
                                                       "planID": [AWAY_PLAN_ID], "action": ["update"]})
            self.assertEqual(headers, {"Accept": "text/x-script", "Accept-Encoding": "identity",
                                       "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                                       "Origin": "https://www.neptune.net.au", "Referer": url.removesuffix(".data")})
            self.assertIn("auth-session", cookies)
            self.assertEqual(http.calls[-1][:2], ("GET", url))
            self.assertEqual(http.calls[-1][3]["Cache-Control"], "no-cache")
            self.assertIsNone(ctrl.journal.attempt(SERVICE))

    async def test_restore_uses_exact_preference_and_normal_form_and_waits_for_pending_to_clear(self):
        # Even an already-active target does not complete if a pending transition is reported.
        still_pending = plan_page("pending-restore", details={"plan": {
            "neptune_id": _TARGET, "cost": 90, "down_mbps": 750, "up_mbps": 50, "billing_cycle": "monthly",
        }})
        with self.scenario(reads(plan_page("away")) + [Reply(202), data(plan_page("pending-restore")),
                           data(still_pending), data(plan_page("custom-normal"))]) as (ctrl, http, _):
            self.assertTrue(await ctrl.change(SERVICE, False))
            record = ctrl.journal.attempt(SERVICE)
            self.assertEqual(record.unresolved_target, _TARGET)
            still_pending = await ctrl.account.read_change_subscription(SERVICE)
            await ctrl.journal.reconcile(still_pending, record)
            self.assertIs(ctrl.journal.attempt(SERVICE), record)
            complete = await ctrl.account.read_change_subscription(SERVICE)
            await ctrl.journal.reconcile(complete, record)
            self.assertIsNone(ctrl.journal.attempt(SERVICE))
            self.assertEqual(len(http.posts), 1)
            self.assertEqual(parse_qs(http.posts[0][2].decode()), {
                "subId": [f"SUBSCRIPTION#{SERVICE}"], "planID": [_TARGET], "action": ["update"],
                "includeESLA": ["false"], "ntdVersion": ["V2"],
            })
            self.assertEqual([call[0] for call in http.calls[-4:]], ["POST", "GET", "GET", "GET"])

    async def test_away_noop_even_with_provider_hold_and_disabled_transport(self):
        with self.scenario(reads(plan_page("held-away"), None), enabled=False) as (ctrl, http, store):
            await ctrl.change(SERVICE, True)
            self.assertEqual(len(http.calls), 8)
            self.assertFalse(http.posts)
            self.assertIsNone(store.data)

    async def test_normal_noop_ignores_a_different_or_missing_preferred_normal_plan(self):
        for target in (_TARGET, None):
            sequence = reads(plan_page(), None) * 2
            with self.scenario(sequence, target=target) as (ctrl, http, store):
                await ctrl.change(SERVICE, False)
                await ctrl.change(SERVICE, False)
                self.assertEqual(len(http.calls), len(http.sequence))
                self.assertFalse(http.posts)
                self.assertIsNone(store.data)

    async def test_preflight_blocks_without_a_post_or_local_reservation(self):
        cases = (
            (plan_page("held-normal"), ..., True, Reason.PROVIDER_HOLD),
            (plan_page(details={"ntd_step_up": {"held_reason": "test"}}), ..., True, Reason.EQUIPMENT_HOLD),
            (plan_page(details={"status": 5}), ..., True, Reason.SERVICE_NOT_READY),
            (plan_page(details={"plan_change_held_reason": None}), ..., True, Reason.UNKNOWN_RESTRICTION),
            (plan_page("pending-away"), None, True, Reason.PENDING),
            (plan_page("pending-away"), None, False, Reason.PENDING),
            (plan_page(away_quote=None), ..., True, Reason.NOT_OFFERED),
            (plan_page(away_quote={"cents": 500, "billing": "daily"}), ..., True, Reason.REVIEW_REQUIRED),
            (plan_page("away"), qualified(normal_plan("OTHER")), False, Reason.NOT_OFFERED),
            (plan_page("away", details={"technology_type": "HFC"}),
             qualified(normal_plan(_TARGET)).replace(b"fixture-box", b"another-box"), False, Reason.FORM_UNKNOWN),
        )
        for page, catalogue, away, reason in cases:
            with self.subTest(reason=reason):
                with self.scenario(reads(page, catalogue)) as (ctrl, http, store):
                    with self.assertRaisesRegex(ChangeBlocked, reason.value):
                        await ctrl.change(SERVICE, away)
                    self.assertFalse(http.posts)
                    self.assertIsNone(store.data)

    async def test_missing_preference_unselected_service_and_production_gate(self):
        with self.scenario(reads(plan_page()), enabled=False, target=None) as (ctrl, http, _):
            with self.assertRaisesRegex(ChangeBlocked, Reason.NOT_SELECTED):
                await ctrl.change("another-service", True)
            self.assertFalse(http.calls)
            with self.assertRaisesRegex(ChangeBlocked, Reason.DISABLED):
                await ctrl.change(SERVICE, True)
            self.assertFalse(http.posts)
        with self.scenario(reads(plan_page("away"), None), target=None) as (ctrl, http, _):
            with self.assertRaisesRegex(ChangeBlocked, Reason.MISSING_PREFERENCE):
                await ctrl.change(SERVICE, False)
            self.assertFalse(http.posts)

    async def test_default_auth_session_cannot_submit_even_if_called_directly(self):
        def unexpected_reservation(request):
            self.fail("The read-only transport must not reserve or send.")

        http = FakeHTTP(replies()[:6])
        with patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http):
            async with portal_session("fictional", "fictional") as portal:
                self.assertFalse(portal.supports_plan_changes)
                with self.assertRaisesRegex(PortalAuthError, "writes_disabled"):
                    await portal.submit_plan_change(PlanChangeRequest(SERVICE, AWAY_PLAN_ID), unexpected_reservation)
        self.assertEqual(len(http.calls), 6)

    async def test_malformed_preflight_wrong_service_and_contradictory_pending_block(self):
        for page, catalogue, error in (
            (plan_page().replace(SERVICE.encode(), b"wrong-service"), None, SubscriptionMismatch),
            (plan_page(parent={"pending_plan_id": _TARGET}), None, UnexpectedResponse),
            (plan_page(), b"malformed", UnexpectedResponse),
        ):
            with self.subTest(error=error):
                with self.scenario(reads(page, catalogue)) as (ctrl, http, _):
                    with self.assertRaises(error):
                        await ctrl.change(SERVICE, True)
                    self.assertFalse(http.posts)

    async def test_failed_persistence_and_malformed_journal_fail_closed(self):
        for malformed in (False, True):
            store = MemoryStore()
            store.fail = not malformed
            if malformed:
                store.data = {"version": 1, "attempts": {"bad": {"at": 123, "unresolved_target": AWAY_PLAN_ID}}}
            with self.scenario(reads(plan_page()), store=store) as (ctrl, http, _):
                with self.assertRaisesRegex(ChangeBlocked, Reason.STORAGE):
                    await ctrl.change(SERVICE, True)
                self.assertFalse(http.posts)
                self.assertTrue(ctrl.journal.failed)

    async def test_unverified_action_responses_never_replay_but_exact_get_can_confirm(self):
        for response in (TimeoutError(), Reply(302, {"Location": "https://example.invalid/no-follow"}),
                         Reply(200, {"Content-Type": "text/html"}), Reply(422)):
            with self.scenario(reads(plan_page()) + [response, data(plan_page("away"))]) as (ctrl, http, _):
                await ctrl.change(SERVICE, True)
                self.assertEqual(len(http.posts), 1)
                self.assertEqual(http.calls[-1][:2], ("GET", plan_data_url(SERVICE)))

    async def test_auth_failures_stop_without_more_reads_posts_or_signin(self):
        page = plan_page()
        for response, error, after_post in (
            (Reply(401), SignInRequired, False),
            (Reply(403), AccessDenied, True),
            (Reply(200, {"CF-Mitigated": "challenge"}), AccessDenied, True),
            (Reply(302, {"Location": "/auth/ory/login"}), SignInRequired, True),
            (data(b'[["SingleFetchRedirect",1],{"_2":3},"redirect","/auth/ory/login"]', 202),
             SignInRequired, True),
        ):
            sequence = reads(page) + [response] if after_post else reads(page, None) + [response]
            with self.scenario(sequence) as (ctrl, http, store):
                with self.assertRaises(error):
                    await ctrl.change(SERVICE, True)
                self.assertEqual(len(http.posts), int(after_post))
                self.assertEqual(bool(store.data), after_post)
                self.assertEqual(len(http.calls), len(http.sequence))

    async def test_http_error_rate_limit_and_conflicting_pending_remain_unconfirmed(self):
        for response, observed, reason in (
            (Reply(422), [data(plan_page())], Reason.UNCONFIRMED),
            (Reply(429), [], Reason.RATE_LIMITED),
            (Reply(200), [data(plan_page("pending-restore"))], Reason.UNCONFIRMED),
        ):
            with self.scenario(reads(plan_page()) + [response, *observed]) as (ctrl, http, _):
                with self.assertRaisesRegex(ChangeBlocked, reason.value):
                    await ctrl.change(SERVICE, True)
                self.assertEqual(len(http.posts), 1)
                self.assertEqual(ctrl.journal.attempt(SERVICE).unresolved_target, AWAY_PLAN_ID)
                self.assertEqual(len(http.calls), len(http.sequence))

    async def test_matching_pending_returns_normally_without_releasing_the_reservation(self):
        for page in ("pending-away", "pending-partial"):
            with self.subTest(page=page):
                pending = plan_page(page)
                sequence = reads(plan_page()) + [Reply(200), data(pending)] + reads(pending, None)
                with self.scenario(sequence) as (ctrl, http, store):
                    self.assertTrue(await ctrl.change(SERVICE, True))
                    reserved = ctrl.journal.attempt(SERVICE)
                    self.assertEqual(reserved.unresolved_target, AWAY_PLAN_ID)
                    reopened = ChangeJournal(store)
                    await reopened.load()
                    self.assertEqual(reopened.attempt(SERVICE), reserved)
                    with self.assertRaisesRegex(ChangeBlocked, Reason.PENDING):
                        await ctrl.change(SERVICE, True)
                    self.assertEqual(len(http.posts), 1)
                    self.assertIs(ctrl.journal.attempt(SERVICE), reserved)
                    self.assertEqual(len(http.calls), len(http.sequence))

    async def test_retry_after_blocks_reads_and_explicit_actions_on_the_existing_session(self):
        sequence = reads(plan_page()) + [Reply(429, {"Retry-After": "240"}), data(plan_page("away"))]
        with self.scenario(sequence) as (ctrl, http, _), patch("custom_components.neptune.session.monotonic") as clock:
            clock.return_value = 100.0
            with self.assertRaisesRegex(ChangeBlocked, Reason.RATE_LIMITED):
                await ctrl.change(SERVICE, True)
            self.assertEqual(ctrl.account.rate_limit_remaining, 240)
            clock.return_value += 180
            with self.assertRaises(RateLimited):
                await ctrl.account.control_snapshot(SERVICE)
            with self.assertRaisesRegex(ChangeBlocked, Reason.RATE_LIMITED):
                await ctrl.change(SERVICE, False)
            self.assertEqual(len(http.calls), len(http.sequence) - 1)
            clock.return_value += 60
            sub = await ctrl.account.read_change_subscription(SERVICE)
            await ctrl.journal.reconcile(sub, ctrl.journal.attempt(SERVICE))
            self.assertIsNone(ctrl.journal.attempt(SERVICE))
            self.assertEqual(len(http.posts), 1)

    async def test_concurrent_duplicate_and_cancelled_operation_hold_a_durable_reservation(self):
        with self.scenario(reads(plan_page())) as (ctrl, http, store):
            http.paused = True
            task = asyncio.create_task(ctrl.change(SERVICE, True))
            await asyncio.wait_for(http.sending.wait(), 1)
            with self.assertRaisesRegex(ChangeBlocked, Reason.BUSY):
                await ctrl.change(SERVICE, True)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        with self.scenario(reads(plan_page(), None) * 2, store=store) as (ctrl, http, _):
            for requested in (True, False):
                with self.assertRaisesRegex(ChangeBlocked, Reason.UNCONFIRMED):
                    await ctrl.change(SERVICE, requested)
            self.assertFalse(http.posts)

    async def test_cancel_during_persistence_releases_known_unsent_reservation(self):
        saving, release = asyncio.Event(), asyncio.Event()

        class SlowStore(MemoryStore):
            async def save(self, data):
                saving.set()
                await release.wait()
                await super().save(data)

        store = SlowStore()
        with self.scenario(reads(plan_page()), store=store) as (ctrl, http, _):
            task = asyncio.create_task(ctrl.change(SERVICE, True))
            await asyncio.wait_for(saving.wait(), 1)
            task.cancel()
            await asyncio.sleep(0)  # Let cancellation reach the operation while storage is still blocked.
            sibling = asyncio.create_task(ctrl.journal.replace("second-service", None, Attempt(_NOW + 1, _TARGET)))
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await sibling
            self.assertFalse(http.sending.is_set())
        reopened = ChangeJournal(store)
        await reopened.load()
        self.assertIsNone(reopened.attempt(SERVICE))
        self.assertEqual(reopened.attempt("second-service"), Attempt(_NOW + 1, _TARGET))
        self.assertNotIn(SERVICE, repr(store.data))
        with self.scenario(reads(plan_page()) + [Reply(200), data(plan_page("away"))], store=store) as (ctrl, http, _):
            await ctrl.change(SERVICE, True)
            self.assertEqual(len(http.posts), 1)

    async def test_expired_cookie_before_post_clears_known_unsent_reservation(self):
        with self.scenario(reads(plan_page())) as (ctrl, http, store):
            save = store.save

            async def expire_cookie(payload):
                await save(payload)
                http.cookie_jar.clear()

            store.save = expire_cookie
            with self.assertRaises(SignInRequired):
                await ctrl.change(SERVICE, True)
            self.assertFalse(http.sending.is_set())
            self.assertEqual(store.data["attempts"], {})

    async def test_restart_reconciles_exact_target_then_allows_reverse_with_no_local_delay(self):
        with self.scenario(reads(plan_page()) + [TimeoutError(), data(plan_page())]) as (ctrl, _, store):
            with self.assertRaisesRegex(ChangeBlocked, Reason.UNCONFIRMED):
                await ctrl.change(SERVICE, True)
        away = plan_page("away", details={"plan_change_started_at": _NOW})
        sequence = reads(away, None) + reads(away) + [Reply(200), data(plan_page("custom-normal"))]
        with self.scenario(sequence, store=store, instant=_NOW + 1) as (ctrl, http, _):
            await ctrl.change(SERVICE, True)  # A no-op can reconcile an exact prior success.
            self.assertIsNone(ctrl.journal.attempt(SERVICE))
            await ctrl.change(SERVICE, False)
            self.assertEqual(len(http.posts), 1)

    async def test_legacy_confirmed_attempt_and_provider_start_do_not_impose_a_delay(self):
        store = MemoryStore()
        store.data = {"version": 1, "attempts": {ChangeJournal._key(SERVICE): {"at": _NOW, "unresolved_target": None}}}
        page = plan_page(details={"plan_change_started_at": _NOW})
        with self.scenario(reads(page) + [Reply(200), data(plan_page("away"))], store=store) as (ctrl, http, _):
            await ctrl.change(SERVICE, True)
            self.assertEqual(len(http.posts), 1)

    async def test_dashboard_deadline_comes_only_from_verified_provider_options(self):
        with self.scenario([]) as (ctrl, _, _):
            context = parse_plan_context(portal(plan_page(details={"plan_change_started_at": _NOW})), SERVICE)
            options = parse_plan_options(portal(qualified(normal_plan(_TARGET))), context)
            current = context.subscription
            attrs = ctrl.eligibility(SERVICE, current, (options, True)).attributes()
            self.assertTrue(attrs["plan_change_allowed"])
            self.assertIsNone(attrs["next_change_at"])
            options_with_deadline = replace(options, provider_next_change_at=_NOW)
            attrs = ctrl.eligibility(SERVICE, current, (options_with_deadline, True)).attributes()
            self.assertEqual(attrs["next_change_at"], "2027-01-15T08:00:00+00:00")