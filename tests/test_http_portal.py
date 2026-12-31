import json
import unittest
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from contextlib import asynccontextmanager, redirect_stderr, redirect_stdout
from html import escape
from http.cookies import SimpleCookie
from importlib.util import find_spec
from io import StringIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

if find_spec("aiohttp") is None:
    raise unittest.SkipTest("aiohttp not installed (see requirements-live.txt)")

from custom_components.neptune.client import NeptuneClient, plan_data_url
from custom_components.neptune.discovery import ServiceDiscoveryError
from custom_components.neptune.exceptions import RateLimited, SessionExpired, SignInRequired, SubscriptionMismatch
from custom_components.neptune.http_portal import PortalAuthError, PortalSession, portal_session
from tools import local_keychain, neptune_status

from .plan_fixtures import QUALIFY_ROUTE, normal_plan, plan_page, qualified
from .portal_fixtures import SERVICE, fixture

_IDENTITY = "https://identity.neptune.net.au"
_PORTAL = "https://www.neptune.net.au"
_FLOW = "00000000-0000-0000-0000-000000000001"
_CALLBACK = _PORTAL + "/identity/callback?redirect=%2Fportal"
_ENTRY = _IDENTITY + "/login?" + urlencode({"return_to": _CALLBACK})
_ACTION = _IDENTITY + "/self-service/login?flow=" + _FLOW
_EMAIL = "fictional@example.invalid"
_PASSWORD = "fictional-password"


def flow(method, csrf, *, action=_ACTION):
    inputs = [{"name": "identifier", "type": "text"}]
    if method == "password":
        inputs.append({"name": "password", "type": "password"})
    return {
        "type": "browser", "id": _FLOW, "state": "choose_method", "return_to": _CALLBACK,
        "ui": {"action": action, "method": "POST", "nodes": [
            {"attributes": {"name": "method", "value": method}},
            {"attributes": {"name": "csrf_token", "type": "hidden", "value": csrf}},
            *({"attributes": item} for item in inputs),
        ]},
    }


def continuation(url=_CALLBACK):
    return {"session": {"active": True, "identity": {"id": _FLOW}},
            "continue_with": [{"action": "redirect_browser_to", "redirect_browser_to": url}]}


class Reply:
    def __init__(self, status, headers=None, *, data=None, body=b"", cookies=None):
        self.status = status
        self.headers = dict(headers or {})
        self.cookies = SimpleCookie(cookies)
        if data is not None:
            self.headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode()
        self.body = body
        self.content = self

    async def iter_chunked(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i:i + size]


def replies():
    return [
        Reply(302, {"Location": _ENTRY}),
        Reply(200, {"Content-Type": "text/html", "X-Middleware-Rewrite": "/login?flow=" + _FLOW},
              cookies="csrf_test=sample; Path=/; Secure"),
        Reply(200, data=flow("identifier_first", "fictional-first-csrf")),
        Reply(400, data=flow("password", "fictional-second-csrf")),
        Reply(200, data=continuation(), cookies="ory_session=sample; Domain=neptune.net.au; Path=/; Secure"),
        Reply(302, {"Location": "/portal"}, cookies="auth-session=sample; Path=/; Secure"),
        Reply(200, {"Content-Type": "text/x-script; charset=utf-8"}, body=fixture("away")),
    ]


class FakeHTTP:
    def __init__(self, sequence):
        self.sequence = sequence
        self.calls = []
        self.closed = False

    def __call__(self, *, cookie_jar, trust_env, auto_decompress, timeout):
        self.cookie_jar = cookie_jar
        assert not trust_env and not auto_decompress and timeout.total > 0
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True

    @asynccontextmanager
    async def request(self, method, url, *, data, headers, allow_redirects):
        self.calls.append((method, str(url), data, headers, set(self.cookie_jar.filter_cookies(url))))
        assert allow_redirects is False
        reply = self.sequence[len(self.calls) - 1]
        if isinstance(reply, Exception):
            raise reply
        self.cookie_jar.update_cookies(reply.cookies, url)
        yield reply


class HTTPPortalTests(unittest.IsolatedAsyncioTestCase):
    async def read(self, http):
        with patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http):
            async with portal_session(_EMAIL, _PASSWORD) as portal:
                self.assertEqual(portal.account_id, _FLOW)
                return await NeptuneClient(portal.plan_transport(SERVICE)).get_subscription(SERVICE)

    async def test_full_verified_flow_uses_one_jar_no_redirects_and_shared_parser(self):
        http = FakeHTTP(replies())
        reading = await self.read(http)
        self.assertEqual(reading.service_id, SERVICE)
        self.assertTrue(reading.away_active)
        self.assertTrue(http.closed)
        self.assertFalse(list(http.cookie_jar))
        self.assertEqual([(m, u) for m, u, *_ in http.calls], [
            ("GET", _PORTAL + "/auth/ory/login"), ("GET", _ENTRY),
            ("GET", _IDENTITY + "/self-service/login/flows?id=" + _FLOW),
            ("POST", _ACTION), ("POST", _ACTION), ("GET", _CALLBACK), ("GET", plan_data_url(SERVICE)),
        ])
        self.assertEqual(http.calls[3][2], {"method": "identifier_first", "identifier": _EMAIL, "csrf_token": "fictional-first-csrf"})
        self.assertEqual(http.calls[4][2], {"method": "password", "identifier": _EMAIL, "password": _PASSWORD,
                                           "csrf_token": "fictional-second-csrf"})
        self.assertEqual(http.calls[4][3]["Accept"], "application/json")
        self.assertIn("csrf_test", http.calls[2][4])
        self.assertNotIn("csrf_test", http.calls[5][4])
        self.assertIn("ory_session", http.calls[5][4])
        self.assertIn("auth-session", http.calls[6][4])
        self.assertEqual(http.calls[6][3]["Accept"], "text/x-script")
        self.assertEqual(http.calls[6][3]["Cache-Control"], "no-cache")

    async def test_challenge_or_denial_stops_without_sending_credentials(self):
        for reply, result in ((Reply(403), "request_denied_or_challenged"),
                              (Reply(200, {"CF-Mitigated": "challenge"}), "interactive_challenge_required"),
                              (Reply(429, {"CF-Mitigated": "challenge"}), "interactive_challenge_required")):
            http = FakeHTTP([reply])
            with self.assertRaisesRegex(PortalAuthError, result):
                await self.read(http)
            self.assertEqual(len(http.calls), 1)

    async def test_rate_limit_respects_retry_after_seconds_and_http_date(self):
        future = format_datetime(datetime.now(UTC) + timedelta(minutes=10), usegmt=True)
        for header, minimum, maximum in (("", 120, 120), ("240", 240, 240), (future, 590, 600)):
            http = FakeHTTP([Reply(429, {"Retry-After": header})])
            with self.assertRaises(RateLimited) as caught:
                await self.read(http)
            self.assertLessEqual(minimum, caught.exception.retry_after)
            self.assertLessEqual(caught.exception.retry_after, maximum)
            self.assertEqual(len(http.calls), 1)

    async def test_password_error_requires_explicit_ory_invalid_credentials_message(self):
        for message_id, result in ((4000006, "invalid_credentials"), (4000003, "password_sign_in_not_completed")):
            sequence = replies()[:5]
            failed = flow("password", "fictional-csrf")
            failed["ui"]["messages"] = [{"id": message_id, "type": "error", "text": "never print this"}]
            sequence[4] = Reply(400, data=failed)
            http = FakeHTTP(sequence)
            with self.assertRaisesRegex(PortalAuthError, result) as caught:
                await self.read(http)
            self.assertEqual(len(http.calls), 5)
            self.assertNotIn("never print this", str(caught.exception))

    async def test_only_local_cookie_expiry_is_safe_to_replace(self):
        http = FakeHTTP(replies())
        with patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http):
            async with portal_session(_EMAIL, _PASSWORD) as portal:
                http.cookie_jar.clear()
                with self.assertRaises(SessionExpired):
                    await portal.list_services()
                self.assertEqual(len(http.calls), 6)

    async def test_rejects_untrusted_entry_action_and_continuation(self):
        cases = (
            (0, Reply(302, {"Location": _ENTRY.replace("identity.neptune.net.au", "example.invalid")}), "portal_entry"),
            (2, Reply(200, data=flow("identifier_first", "sample", action=_ACTION.replace("identity.neptune.net.au", "example.invalid"))), "flow_lookup"),
            (3, Reply(400, data=flow("password", "sample", action=_ACTION + "&flow=" + _FLOW)), "identifier"),
            (4, Reply(200, data=continuation(_CALLBACK.replace("www.neptune.net.au", "example.invalid"))), "portal_callback"),
            (4, Reply(200, data=continuation(_CALLBACK.replace("%2Fportal", "%2F%2Fexample.invalid"))), "portal_callback"),
        )
        for index, reply, stage in cases:
            with self.subTest(index=index, stage=stage):
                sequence = replies()
                sequence[index] = reply
                http = FakeHTTP(sequence)
                with self.assertRaises(PortalAuthError) as caught:
                    await self.read(http)
                self.assertEqual(caught.exception.stage, stage)
                self.assertEqual(len(http.calls), index + 1)
                self.assertNotIn("example.invalid", str(caught.exception))

    async def test_does_not_send_password_for_error_or_mfa_flow(self):
        for change, outcome in (({"requested_aal": "aal2"}, "interactive_challenge_required"),
                                ({"ui": flow("password", "sample")["ui"] | {"messages": [{"type": "error"}]}},
                                 "authentication_failed")):
            sequence = replies()
            sequence[3] = Reply(400, data=flow("password", "sample") | change)
            http = FakeHTTP(sequence)
            with self.assertRaisesRegex(PortalAuthError, outcome):
                await self.read(http)
            self.assertEqual(len(http.calls), 4)

    async def test_cookie_callback_and_exact_service_are_required(self):
        for index, reply, outcome in (
            (5, Reply(401), "request_denied_or_challenged"),
            (5, Reply(302, {"Location": "/portal"}), "portal_cookie_missing"),
            (5, Reply(302, {"Location": "/other"}), "unexpected_callback_response"),
        ):
            with self.subTest(outcome=outcome):
                sequence = replies()
                sequence[index] = reply
                http = FakeHTTP(sequence)
                with self.assertRaisesRegex(PortalAuthError, outcome):
                    await self.read(http)
                self.assertEqual(len(http.calls), index + 1)
        http = FakeHTTP(replies())
        with patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http):
            async with portal_session(_EMAIL, _PASSWORD) as portal:
                with self.assertRaisesRegex(PortalAuthError, "unexpected_portal_request"):
                    await NeptuneClient(portal.plan_transport(SERVICE)).get_subscription("different-service")
                self.assertEqual(len(http.calls), 6)

    async def test_callback_can_accept_a_server_specific_identity_cookie_name(self):
        sequence = replies()
        sequence[4] = Reply(200, data=continuation(), cookies="ory_session-example=sample; Domain=neptune.net.au; Path=/; Secure")
        http = FakeHTTP(sequence)
        self.assertTrue((await self.read(http)).away_active)
        self.assertIn("ory_session-example", http.calls[5][4])


    async def test_discovery_does_not_follow_a_redirect_or_accept_non_html(self):
        cases = ((Reply(302, {"Location": "/auth/ory/login"}), SignInRequired),
                 (Reply(302, {"Location": "/something-else"}), PortalAuthError),
                 (Reply(200, {"Content-Type": "application/json"}), PortalAuthError))
        for reply, expected in cases:
            http = FakeHTTP(replies()[:6] + [reply])
            with patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http):
                async with portal_session(_EMAIL, _PASSWORD) as portal:
                    with self.assertRaises(expected) as caught:
                        await portal.list_services()
                    self.assertIs(type(caught.exception), expected)
            self.assertEqual(len(http.calls), 7)

    async def test_discovery_rejects_html_without_the_internet_section(self):
        reply = Reply(200, {"Content-Type": "text/html"}, body=b"<main>Please sign in.</main>")
        http = FakeHTTP(replies()[:6] + [reply])
        with patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http):
            async with portal_session(_EMAIL, _PASSWORD) as portal:
                with self.assertRaisesRegex(ServiceDiscoveryError, "Expected one Internet section"):
                    await portal.list_services()
        self.assertEqual(len(http.calls), 7)


    async def test_qualification_stops_at_denial_challenge_or_login_redirect(self):
        for response, error in (
            (Reply(403), PortalAuthError),
            (Reply(200, {"CF-Mitigated": "challenge"}), PortalAuthError),
            (Reply(302, {"Location": "/auth/ory/login"}), SignInRequired),
        ):
            with self.subTest(error=error):
                reading = Reply(200, {"Content-Type": "text/x-script"}, body=plan_page())
                http = FakeHTTP(replies()[:6] + [reading, response])
                with patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http):
                    async with portal_session(_EMAIL, _PASSWORD) as portal:
                        with self.assertRaises(error):
                            await portal.plan_options(SERVICE)
                self.assertEqual(len(http.calls), 8)
                self.assertTrue(http.closed)

    async def test_qualification_never_requests_plans_if_subscription_id_does_not_match(self):
        http = FakeHTTP(replies()[:6] + [Reply(200, {"Content-Type": "text/x-script"}, body=plan_page())])
        with patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http):
            async with portal_session(_EMAIL, _PASSWORD) as portal:
                with self.assertRaises(SubscriptionMismatch):
                    await portal.plan_options("different-service")
        self.assertEqual(len(http.calls), 7)
        self.assertTrue(http.closed)


def discovered_services(*records):
    links = "".join(f'<a href="/portal/internet/{service_id}">{escape(name)}</a>' for service_id, name in records)
    page = f'<main><section aria-labelledby="internet"><h2 id="internet">Internet</h2>{links}</section></main>'
    return Reply(200, {"Content-Type": "text/html"}, body=page.encode())


class LiveCLITests(unittest.TestCase):
    def run_live(self, args, *records, read_plan=False, read_options=False):
        sequence = replies()
        plan_data = sequence[6:] if read_plan else []
        if read_options:
            plan_data = [
                Reply(200, {"Content-Type": "text/x-script"}, body=plan_page("away")),
                Reply(200, {"Content-Type": "text/x-script"}, body=qualified(normal_plan())),
            ]
        http = FakeHTTP(sequence[:6] + [discovered_services(*records)] + plan_data)
        credentials = local_keychain.LocalCredentials(_EMAIL, _PASSWORD)
        with (patch.dict("os.environ", {}, clear=True),
              patch.object(local_keychain, "load_cli_credentials", return_value=credentials),
              patch("custom_components.neptune.http_portal.aiohttp.ClientSession", http),
              patch("custom_components.neptune.http_portal.PortalSession", wraps=PortalSession) as portal_factory,
              redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err):
            code = neptune_status.main(["--live", *args])
        self.assertIs(portal_factory.call_args.kwargs["allow_plan_changes"], False)
        output, error = out.getvalue(), err.getvalue()
        for secret in (SERVICE, "second-service", _EMAIL, _PASSWORD, "Holiday House", "fictional-second-csrf"):
            self.assertNotIn(secret, output + error)
        self.assertEqual(http.calls[6][:2], ("GET", _PORTAL + "/portal"))
        self.assertIn("auth-session", http.calls[6][4])
        self.assertTrue(http.closed)
        self.assertFalse(list(http.cookie_jar))
        return code, output, error, http

    def test_live_cli_lists_multiple_services_without_reading_a_plan(self):
        code, output, error, http = self.run_live(["--list-services"], (SERVICE, "Example Home"),
                                                  ("second-service", "Example Office"))
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(output.splitlines(), ["Internet services:", "- Example Home", "- Example Office"])
        self.assertEqual(len(http.calls), 7)

    def test_live_cli_resolves_exact_name_and_verifies_plan_without_printing_identifiers(self):
        code, output, error, http = self.run_live(["--service", "Example Home"],
                                                  ("second-service", "example home"), (SERVICE, "Example Home"),
                                                  read_plan=True)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(http.calls[7][:2], ("GET", plan_data_url(SERVICE)))
        self.assertIn("auth-session", http.calls[7][4])
        for line in ("Subscription ID verified: Yes", "Service: Example Home", "Current plan: Away Mode", "Away Mode: On"):
            self.assertIn(line, output.splitlines())

    def test_live_cli_qualifies_only_the_selected_service_without_a_portal_post(self):
        code, output, error, http = self.run_live(["--service", "Example Home", "--plans"],
                                                  ("second-service", "Other Home"), (SERVICE, "Example Home"),
                                                  read_options=True)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(http.calls[7][:2], ("GET", plan_data_url(SERVICE)))
        method, url, body, headers, cookies = http.calls[8]
        parts = urlsplit(url)
        self.assertEqual((method, parts.path, body), ("GET", f"/portal/internet/{SERVICE}/qualify.data", None))
        self.assertEqual(parse_qs(parts.query)["_routes"], [QUALIFY_ROUTE])
        self.assertEqual(headers["Cache-Control"], "no-cache")
        self.assertIn("auth-session", cookies)
        for method, url, *_ in http.calls:
            if urlsplit(url).netloc == "www.neptune.net.au":
                self.assertEqual(method, "GET")
        for line in ("NBN-750-50", "AUD $100.00/month", "Provider restriction: no restriction reported", "already active"):
            self.assertIn(line, output)
        for private in ("fixture-location", "fixture-box"):
            self.assertNotIn(private, output + error)

    def test_live_cli_rejects_missing_and_ambiguous_names_without_reading_a_plan(self):
        for name, message in (("example home", "No internet service"), ("Example Home", "Multiple internet services")):
            with self.subTest(name=name):
                code, output, error, http = self.run_live(["--service", name], (SERVICE, "Example Home"),
                                                          ("second-service", "Example Home"))
                self.assertEqual((code, output), (1, ""))
                self.assertIn(message, error)
                self.assertEqual(len(http.calls), 7)
