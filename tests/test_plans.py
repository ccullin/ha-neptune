import unittest
from urllib.parse import parse_qs, urlsplit

from custom_components.neptune.client import plan_data_url
from custom_components.neptune.decoder import Special
from custom_components.neptune.exceptions import AccessDenied, PortalLoaderError, SubscriptionMismatch, UnexpectedResponse
from custom_components.neptune.models import AWAY_PLAN_ID
from custom_components.neptune.plans import (
    ProviderRestriction, TargetEligibility, parse_plan_context, parse_plan_options, parse_plan_snapshot, provider_hold_date,
)

from .plan_fixtures import QUALIFY_ROUTE, normal_plan, plan_page, qualified, wire
from .portal_fixtures import SERVICE, portal

_TARGET = "NBN-750-50"


class PlanOptionsTests(unittest.TestCase):
    def options(self, *, name="normal", details=None, parent=None, quote=..., plans=None, billing_cycle="monthly"):
        sub = portal(plan_page(name, details=details, parent=parent, away_quote=quote, billing_cycle=billing_cycle))
        context = parse_plan_context(sub, SERVICE)
        return parse_plan_options(portal(qualified(*(plans if plans is not None else [normal_plan()]))), context)

    def test_qualification_query_comes_from_both_id_verified_subscription(self):
        context = parse_plan_context(portal(plan_page("away")), SERVICE)
        parts = urlsplit(context.qualification_url(plan_data_url(SERVICE)))
        self.assertEqual(parts.netloc, "www.neptune.net.au")
        self.assertEqual(parts.path, f"/portal/internet/{SERVICE}/qualify.data")
        self.assertEqual(parse_qs(parts.query), {
            "loc_id": ["fixture-location"], "tech_type": ["FTTP"], "infra_id": ["fixture-box"],
            "current_plan_id": [AWAY_PLAN_ID], "_routes": [QUALIFY_ROUTE],
        })
        with self.assertRaises(SubscriptionMismatch):
            parse_plan_context(portal(plan_page()), "different-service")
        with self.assertRaises(UnexpectedResponse):
            parse_plan_context(portal(plan_page(details={"loc_id": "unexpected?parameter"})), SERVICE)
        with self.assertRaisesRegex(UnexpectedResponse, "disagree about a pending plan"):
            parse_plan_context(portal(plan_page(parent={"pending_plan_id": "paid-target"})), SERVICE)

    def test_current_plan_survives_context_errors_but_not_conflicting_current_plan(self):
        for response in (plan_page(details={"loc_id": None}), plan_page(parent={"pending_plan_id": AWAY_PLAN_ID})):
            subscription, context = parse_plan_snapshot(portal(response), SERVICE)
            self.assertEqual(subscription.current_plan.neptune_id, "NBN-500-50")
            self.assertIsNone(context)
            with self.assertRaises(UnexpectedResponse):
                parse_plan_context(portal(response), SERVICE)
        with self.assertRaises(UnexpectedResponse):
            parse_plan_snapshot(portal(plan_page(parent={"plan": {"neptune_id": AWAY_PLAN_ID}})), SERVICE)

    def test_provider_date_only_accepts_verified_wording_and_real_dates(self):
        for message, expected in (
            ("You can change your plan again from 31 Dec 2026.", "2026-12-31"),
            ("You can change your plan again from 1 Jan 2027", "2027-01-01"),
            ("You can change your plan again from 31 Feb 2026.", None),
            ("Try again from 31 Dec 2026.", None),
            ("You can change your plan again from 31 Dec 2026 at 9 am.", None),
            (None, None),
        ):
            with self.subTest(message=message):
                self.assertEqual(provider_hold_date(message), expected)

    def test_unrestricted_service_has_a_quote_and_qualified_normal_plans(self):
        options = self.options()
        self.assertIs(options.provider_restriction, ProviderRestriction.CLEAR)
        self.assertIs(options.eligibility_for(_TARGET), TargetEligibility.NO_REPORTED_BLOCKER)
        self.assertIs(options.eligibility_for(AWAY_PLAN_ID), TargetEligibility.NO_REPORTED_BLOCKER)
        self.assertEqual((options.away_plan.cost, options.away_plan.billing_cycle), (45, "monthly"))
        self.assertIsNone(options.away_plan.down_mbps)  # No speeds in the quote for an inactive Away plan.
        self.assertIsNone(options.provider_next_change_at)
        self.assertEqual(options.ntd_version, "V2")
        offer = options.normal_plans[0]
        self.assertEqual((offer.name, offer.plan_id, offer.cost, offer.down_mbps, offer.up_mbps),
                         ("Example Normal", _TARGET, 100, 750, 50))
        self.assertIs(options.eligibility_for(options.subscription.current_plan.neptune_id), TargetEligibility.ALREADY_ACTIVE)
        self.assertIs(options.eligibility_for("NBN-25-10"), TargetEligibility.NOT_OFFERED)
        on_away = self.options(name="away", plans=[normal_plan("NBN-25-10")])
        self.assertEqual(on_away.away_plan.down_mbps, 5)
        self.assertIs(on_away.eligibility_for(_TARGET), TargetEligibility.NOT_OFFERED)

    def test_preference_choices_exclude_away_and_ineligible_offers(self):
        offers = [normal_plan(), normal_plan("NBN-2000-200", down_mbps=2000),
                  normal_plan("NBN-500-200", down_mbps=500, up_mbps=200, remaining_upstream_bandwidth=0),
                  normal_plan("NBN-DAILY", billing_cycle="daily", daily_price_cents=123)]
        for name, cycle, expected in (
            ("normal", "monthly", ["NBN-500-50", _TARGET]),
            ("normal", "daily", [_TARGET]),
            ("normal", None, [_TARGET]),
            ("away", "monthly", [_TARGET]),
            ("held-away", "monthly", [_TARGET]),
        ):
            with self.subTest(subscription=name, cycle=cycle):
                options = self.options(name=name, plans=offers, billing_cycle=cycle)
                self.assertEqual([offer.plan_id for offer in options.preferred_normal_choices()], expected)
        # The synthetic active-plan exception must not override a catalog restriction.
        options = self.options(plans=[normal_plan("NBN-500-50", down_mbps=2000)])
        self.assertEqual(options.preferred_normal_choices(), ())

    def test_preserves_explicit_holds_and_pending_without_guessing_a_date(self):
        for kwargs, restriction, eligibility in (
            ({"name": "held-away"}, ProviderRestriction.PLAN_HOLD, TargetEligibility.RESTRICTED),
            ({"parent": {"plan_change_held_reason": "fictional date only"}}, ProviderRestriction.PLAN_HOLD, TargetEligibility.RESTRICTED),
            ({"details": {"ntd_step_up": {"held_reason": "fictional hold"}}}, ProviderRestriction.EQUIPMENT_HOLD, TargetEligibility.RESTRICTED),
            ({"details": {"plan_change_held_reason": Special.UNDEFINED}}, ProviderRestriction.UNKNOWN, TargetEligibility.UNKNOWN_RESTRICTION),
            ({"details": {"status": 5}}, ProviderRestriction.SERVICE_NOT_READY, TargetEligibility.RESTRICTED),
            ({"name": "pending-partial"}, ProviderRestriction.CLEAR, TargetEligibility.PENDING),
        ):
            with self.subTest(eligibility=eligibility):
                options = self.options(**kwargs)
                self.assertIs(options.provider_restriction, restriction)
                self.assertIs(options.eligibility_for(_TARGET), eligibility)
                self.assertIsNone(options.provider_next_change_at)

    def test_local_review_is_not_a_provider_restriction(self):
        for kwargs in (
            {"plans": [normal_plan(down_mbps=2000)]},
            {"plans": [normal_plan(remaining_downstream_bandwidth=0)]},
            {"plans": [normal_plan(cost=None)]},
            {"details": {"relocating_to": "fictional-move"}},
        ):
            options = self.options(**kwargs)
            self.assertIs(options.provider_restriction, ProviderRestriction.CLEAR)
            self.assertIs(options.eligibility_for(_TARGET), TargetEligibility.REVIEW_REQUIRED)
        self.assertIs(self.options(quote=None).eligibility_for(AWAY_PLAN_ID), TargetEligibility.NOT_OFFERED)
        daily = self.options(quote={"cents": 150, "billing": "daily"})
        self.assertEqual((daily.away_plan.cost, daily.away_plan.billing_cycle), (1.5, "daily"))
        self.assertIs(daily.eligibility_for(AWAY_PLAN_ID), TargetEligibility.REVIEW_REQUIRED)
        context = parse_plan_context(portal(plan_page()), SERVICE)
        no_box = parse_plan_options(portal(wire({QUALIFY_ROUTE: {"data": {"plans": [normal_plan()], "ntds": []}}})), context)
        self.assertIs(no_box.eligibility_for(_TARGET), TargetEligibility.REVIEW_REQUIRED)
        self.assertIs(no_box.eligibility_for(AWAY_PLAN_ID), TargetEligibility.NO_REPORTED_BLOCKER)

    def test_unexpected_qualification_response_does_not_produce_eligibility(self):
        context = parse_plan_context(portal(plan_page()), SERVICE)
        for response, error in (
            (portal(qualified(), 403), AccessDenied),
            (portal(qualified(), 202), UnexpectedResponse),
            (portal(wire({QUALIFY_ROUTE: {"data": {"plans": []}}})), PortalLoaderError),
            (portal(wire({QUALIFY_ROUTE: {"data": {"plans": [], "ntds": [False]}}})), UnexpectedResponse),
            (portal(wire({"routes/other": {"data": {"plans": [], "ntds": []}}})), UnexpectedResponse),
            (portal(qualified(normal_plan(), normal_plan())), UnexpectedResponse),
            (portal(qualified(normal_plan(cost="USD 1"))), UnexpectedResponse),
            (portal(qualified(normal_plan(plan_id=AWAY_PLAN_ID))), UnexpectedResponse),
        ):
            with self.subTest(error=error), self.assertRaises(error):
                parse_plan_options(response, context)
