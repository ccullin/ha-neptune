"""Neptune's verified cookie-based Ory flow, over a dedicated async HTTP session."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID

import aiohttp
from yarl import URL

from .client import plan_data_url
from .decoder import MAX_BYTES, TaggedValue, decode
from .discovery import PORTAL_HOME, PORTAL_ORIGIN, InternetService, parse_internet_services
from .exceptions import AccessDenied, DecodeError, RateLimited, SessionExpired, SignInRequired
from .models import Subscription
from .parser import PLAN_ROUTE
from .plan_request import PlanChangeRequest, ReservePlanChange, Submission
from .plans import PlanContext, ServicePlanOptions, parse_plan_context, parse_plan_options, parse_plan_snapshot
from .transport import Response, Transport
from .validation import is_portal_login_redirect

_PORTAL = PORTAL_ORIGIN
_IDENTITY = "https://identity.neptune.net.au"
_ENTRY = f"{_PORTAL}/auth/ory/login"
_LOOKUP = f"{_IDENTITY}/self-service/login/flows"
_MAX_JSON = 128 * 1024
# Ory's ErrorValidationInvalidCredentials message ID.
_INVALID_CREDENTIALS = 4000006


class PortalAuthError(Exception):
    """Fixed diagnostics only: never include URLs, credentials, or bodies."""

    def __init__(self, stage: str, result: str, status: int | None = None) -> None:
        super().__init__(result)
        self.stage = stage
        self.result = result
        self.status = status


@dataclass(frozen=True)
class _Flow:
    action: str = field(repr=False)
    csrf: str = field(repr=False)


def _parts(url: str, stage: str, origin: str, path: str):
    if not isinstance(url, str) or len(url) > 16_384 or not url or any(
        not 33 <= ord(c) <= 126 or c == "\\" for c in url
    ) or "#" in url:
        raise PortalAuthError(stage, "unexpected_destination")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise PortalAuthError(stage, "unexpected_destination") from None
    if f"{parts.scheme}://{parts.netloc}" != origin or parts.path != path:
        raise PortalAuthError(stage, "unexpected_destination")
    return parts


def _params(query: str, stage: str) -> dict[str, str]:
    try:
        pairs = parse_qsl(query, strict_parsing=True, keep_blank_values=True, max_num_fields=12)
    except ValueError:
        raise PortalAuthError(stage, "unexpected_destination_parameters") from None
    result = dict(pairs)
    if len(result) != len(pairs):
        raise PortalAuthError(stage, "unexpected_destination_parameters")
    return result


def _callback(url: str, stage: str) -> str:
    parts = _parts(url, stage, _PORTAL, "/identity/callback")
    if _params(parts.query, stage) != {"redirect": "/portal"}:
        raise PortalAuthError(stage, "unexpected_portal_callback")
    return url


def _flow_id(rewrite: str) -> str:
    stage = "identity_entry"
    # A rewrite is metadata, not a URL to fetch. Only take its flow UUID.
    try:
        if len(rewrite) > 16_384 or not rewrite.isascii() or not rewrite.isprintable():
            raise ValueError
        value = _params(urlsplit(rewrite).query, stage).get("flow", "")
        if str(UUID(value)) != value:
            raise ValueError
    except ValueError:
        raise PortalAuthError(stage, "missing_or_invalid_flow_id") from None
    return value


def _json(reply: Response, stage: str) -> dict:
    if not _media_matches(reply.header("content-type"), "application/json"):
        raise PortalAuthError(stage, "unexpected_media_type", reply.status)
    try:
        data = json.loads(reply.body)
    except (ValueError, UnicodeError, RecursionError):
        raise PortalAuthError(stage, "invalid_json", reply.status) from None
    if not isinstance(data, dict):
        raise PortalAuthError(stage, "invalid_json_shape", reply.status)
    return data


def _media_matches(value: str, expected: str) -> bool:
    return value.partition(";")[0].strip().lower() == expected


def _has_errors(messages: object, message_id: int | None = None) -> bool:
    return isinstance(messages, list) and any(
        isinstance(m, dict) and m.get("type") == "error" and (message_id is None or m.get("id") == message_id)
        for m in messages
    )


def _flow(reply: Response, flow_id: str, method: str, stage: str) -> _Flow:
    if reply.status not in ((200,) if method == "identifier_first" else (200, 400)):
        raise PortalAuthError(stage, "login_flow_not_available", reply.status)
    data = _json(reply, stage)
    ui = data.get("ui")
    if data.get("type") != "browser" or data.get("id") != flow_id or not isinstance(ui, dict):
        raise PortalAuthError(stage, "unexpected_login_flow", reply.status)
    if data.get("continue_with") or data.get("requested_aal") not in (None, "", "aal1"):
        raise PortalAuthError(stage, "interactive_challenge_required", reply.status)
    if _has_errors(ui.get("messages")):
        result = "invalid_credentials" if _has_errors(ui.get("messages"), _INVALID_CREDENTIALS) else "authentication_failed"
        raise PortalAuthError(stage, result, reply.status)
    _callback(data.get("return_to"), stage)
    action = ui.get("action")
    parts = _parts(action, stage, _IDENTITY, "/self-service/login")
    if ui.get("method") != "POST" or _params(parts.query, stage) != {"flow": flow_id}:
        raise PortalAuthError(stage, "unexpected_form_destination", reply.status)
    nodes = ui.get("nodes")
    if not isinstance(nodes, list):
        raise PortalAuthError(stage, "unexpected_login_flow", reply.status)
    csrf, methods, fields = [], set(), set()
    for node in nodes:
        attrs = node.get("attributes") if isinstance(node, dict) else None
        if not isinstance(attrs, dict) or attrs.get("disabled") is True:
            continue
        name, value = attrs.get("name"), attrs.get("value")
        if name == "csrf_token" and attrs.get("type") == "hidden" and isinstance(value, str) and (
            0 < len(value) <= 8192 and value.isascii() and value.isprintable()
        ):
            csrf.append(value)
        elif name == "method" and isinstance(value, str):
            methods.add(value)
        elif name == "identifier" or (name == "password" and attrs.get("type") == "password"):
            fields.add(name)
        elif isinstance(name, str) and attrs.get("required") and name in {
            "totp_code", "lookup_secret", "webauthn_login", "passkey_login", "code", "captcha_token",
        }:
            raise PortalAuthError(stage, "interactive_challenge_required", reply.status)
    if method not in methods or "identifier" not in fields or (method == "password" and "password" not in fields):
        raise PortalAuthError(stage, "expected_login_method_not_offered", reply.status)
    if len(csrf) != 1:
        raise PortalAuthError(stage, "missing_or_invalid_csrf", reply.status)
    return _Flow(action, csrf[0])


def _retry_delay(header: str) -> float:
    value = header.strip()
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        return max(60, int(value))
    if 0 < len(value) <= 128:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is not None:
                return max(60, (when - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    return 120


async def _send(session: aiohttp.ClientSession, method: Literal["GET", "POST"], url: str, stage: str, *,
                accept: str = "text/html", form: Mapping[str, str] | bytes | None = None,
                body_statuses: tuple[int, ...] = (), limit: int = _MAX_JSON) -> Response:
    headers = {"Accept": accept, "Accept-Encoding": "identity"}
    if stage in ("service_discovery", "plan_read", "plan_qualification"):
        headers["Cache-Control"] = "no-cache"
    elif stage == "plan_change":
        headers.update({"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                        "Origin": _PORTAL, "Referer": url.removesuffix(".data")})
    try:
        async with session.request(method, URL(url, encoded=True), data=form, headers=headers,
                                   allow_redirects=False) as raw:
            # Never include request objects, cookie headers or raw bodies in diagnostics.
            selected = {name: raw.headers[name] for name in (
                "Content-Type", "Location", "X-Middleware-Rewrite", "CF-Mitigated"
            ) if name in raw.headers}
            challenged = raw.headers.get("CF-Mitigated", "").lower() == "challenge"
            if raw.status == 429 and not challenged:
                raise RateLimited(_retry_delay(raw.headers.get("Retry-After", "")))
            denied = challenged or raw.status in (401, 403)
            if denied and stage != "plan_read":
                result = "interactive_challenge_required" if challenged else "request_denied_or_challenged"
                raise PortalAuthError(stage, result, raw.status)
            body = bytearray()
            if not denied and raw.status in body_statuses and _media_matches(raw.headers.get("Content-Type", ""), accept):
                if raw.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise PortalAuthError(stage, "unexpected_content_encoding", raw.status)
                async for chunk in raw.content.iter_chunked(16_384):
                    if len(body) + len(chunk) > limit:
                        raise PortalAuthError(stage, "response_too_large", raw.status)
                    body.extend(chunk)
            return Response(raw.status, selected, bytes(body))
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        raise PortalAuthError(stage, "connection_failed") from None


def _has_cookie(session: aiohttp.ClientSession, url: str, name: str) -> bool:
    cookie = session.cookie_jar.filter_cookies(URL(url, encoded=True)).get(name)
    return cookie is not None and bool(cookie.value)


async def _start_login(session: aiohttp.ClientSession) -> tuple[str, _Flow]:
    entry = await _send(session, "GET", _ENTRY, "portal_entry")
    if entry.status != 302:
        raise PortalAuthError("portal_entry", "expected_portal_entry_redirect", entry.status)
    location = entry.header("Location")
    params = _params(_parts(location, "portal_entry", _IDENTITY, "/login").query, "portal_entry")
    if set(params) != {"return_to"}:
        raise PortalAuthError("portal_entry", "unexpected_identity_entry_parameters", entry.status)
    _callback(params["return_to"], "portal_entry")

    identity = await _send(session, "GET", location, "identity_entry")
    if identity.status != 200 or not _media_matches(identity.header("Content-Type"), "text/html"):
        raise PortalAuthError("identity_entry", "browser_flow_not_initialized", identity.status)
    flow_id = _flow_id(identity.header("X-Middleware-Rewrite"))
    lookup = await _send(session, "GET", f"{_LOOKUP}?{urlencode({'id': flow_id})}", "flow_lookup",
                         accept="application/json", body_statuses=(200,))
    return flow_id, _flow(lookup, flow_id, "identifier_first", "flow_lookup")


async def _sign_in(session: aiohttp.ClientSession, identifier: str, password: str) -> str | None:
    if not identifier or not password:
        raise PortalAuthError("local_credentials", "missing_credentials")
    flow_id, first = await _start_login(session)
    step = await _send(session, "POST", first.action, "identifier", accept="application/json", body_statuses=(200, 400),
                       form={"method": "identifier_first", "identifier": identifier, "csrf_token": first.csrf})
    second = _flow(step, flow_id, "password", "identifier")
    submitted = await _send(session, "POST", second.action, "password", accept="application/json", body_statuses=(200, 400),
                            form={"method": "password", "identifier": identifier, "password": password, "csrf_token": second.csrf})
    if submitted.status == 400 and _media_matches(submitted.header("Content-Type"), "application/json"):
        failed = _json(submitted, "password")
        ui = failed.get("ui")
        messages = ui.get("messages") if isinstance(ui, dict) else None
        if failed.get("type") == "browser" and failed.get("id") == flow_id and _has_errors(messages, _INVALID_CREDENTIALS):
            raise PortalAuthError("password", "invalid_credentials", submitted.status)
    if submitted.status != 200:
        raise PortalAuthError("password", "password_sign_in_not_completed", submitted.status)
    data = _json(submitted, "password")
    identity_session = data.get("session")
    if not isinstance(identity_session, dict) or identity_session.get("active") is not True:
        raise PortalAuthError("password", "active_identity_session_missing", submitted.status)
    steps = data.get("continue_with")
    if not isinstance(steps, list) or len(steps) != 1 or not isinstance(steps[0], dict) or (
        steps[0].get("action") != "redirect_browser_to"
    ):
        raise PortalAuthError("password", "unexpected_or_interactive_continuation", submitted.status)
    destination = _callback(steps[0].get("redirect_browser_to"), "portal_callback")
    # Let the jar select cookies for the approved handoff. The identity cookie
    # name is not a contract; the portal must issue its own cookie on callback.
    if _has_cookie(session, PORTAL_HOME, "auth-session"):
        raise PortalAuthError("portal_callback", "portal_cookie_present_before_callback")

    callback = await _send(session, "GET", destination, "portal_callback")
    if callback.status != 302 or callback.header("Location") not in ("/portal", PORTAL_HOME):
        raise PortalAuthError("portal_callback", "unexpected_callback_response", callback.status)
    if not _has_cookie(session, PORTAL_HOME, "auth-session"):
        raise PortalAuthError("portal_callback", "portal_cookie_missing", callback.status)
    identity = identity_session.get("identity")
    account_id = identity.get("id") if isinstance(identity, dict) else None
    try:
        return str(UUID(account_id)) if isinstance(account_id, str) else None
    except ValueError:
        return None


async def _portal_get(session: aiohttp.ClientSession, url: str, stage: str, *, accept: str = "text/html",
                      statuses: tuple[int, ...] = (200,)) -> Response:
    # A previously established cookie can age out of the jar locally. A server
    # denial or login redirect is not proof of ordinary expiry.
    if not _has_cookie(session, PORTAL_HOME, "auth-session"):
        raise SessionExpired("The local portal session expired.")
    reply = await _send(session, "GET", url, stage, accept=accept, body_statuses=statuses, limit=MAX_BYTES)
    if reply.status in (200, 202) and reply.header("CF-Mitigated").lower() != "challenge" and (
        not _has_cookie(session, PORTAL_HOME, "auth-session")
    ):
        raise SignInRequired("The portal cleared the authenticated session.")
    return reply


class _PortalTransport:
    def __init__(self, session: aiohttp.ClientSession, plan_url: str) -> None:
        self._session = session
        self._plan_url = plan_url

    async def request(self, method: Literal["GET"], url: str, *, headers: Mapping[str, str]) -> Response:
        if method != "GET" or url != self._plan_url:
            raise PortalAuthError("plan_read", "unexpected_portal_request")
        # Only fixed application headers are sent; never pass through caller auth.
        return await _portal_get(self._session, url, "plan_read", accept="text/x-script", statuses=(200, 202))


class PortalSession:
    """An authenticated account; selecting a service is a separate read operation."""

    def __init__(self, session: aiohttp.ClientSession, account_id: str | None = None, *,
                 allow_plan_changes: bool = False) -> None:
        self._session = session
        self.account_id = account_id
        self._allow_plan_changes = allow_plan_changes

    @property
    def supports_plan_changes(self) -> bool:
        return self._allow_plan_changes

    async def list_services(self) -> tuple[InternetService, ...]:
        reply = await _portal_get(self._session, PORTAL_HOME, "service_discovery")
        if 300 <= reply.status < 400 and is_portal_login_redirect(reply.header("Location")):
            raise SignInRequired("The portal requested sign-in.")
        if reply.status != 200 or not _media_matches(reply.header("Content-Type"), "text/html"):
            raise PortalAuthError("service_discovery", "unexpected_discovery_response", reply.status)
        return parse_internet_services(reply.body)

    def plan_transport(self, service_id: str) -> Transport:
        return _PortalTransport(self._session, plan_data_url(service_id))

    async def _plan_response(self, service_id: str) -> Response:
        url = plan_data_url(service_id)
        return await self.plan_transport(service_id).request("GET", url, headers={})

    async def plan_snapshot(self, service_id: str) -> tuple[Subscription, PlanContext | None]:
        return parse_plan_snapshot(await self._plan_response(service_id), service_id)

    async def plan_context(self, service_id: str) -> PlanContext:
        return parse_plan_context(await self._plan_response(service_id), service_id)

    async def qualify_context(self, context: PlanContext) -> ServicePlanOptions:
        url = plan_data_url(context.subscription.service_id)
        qualified = await _portal_get(self._session, context.qualification_url(url), "plan_qualification",
                                      accept="text/x-script", statuses=(200, 202))
        return parse_plan_options(qualified, context)

    async def plan_options(self, service_id: str) -> ServicePlanOptions:
        """Qualify plans for one service using a fresh, identity-checked subscription."""
        return await self.qualify_context(await self.plan_context(service_id))

    async def submit_plan_change(self, request: PlanChangeRequest, reserve: ReservePlanChange) -> Submission:
        """Send once; recognize access failures but never infer completion from the response."""
        if not self.supports_plan_changes:
            raise PortalAuthError("plan_change", "writes_disabled")
        url, form = request.url, request.encode()
        async with reserve(request) as mark_sending:
            if not _has_cookie(self._session, url, "auth-session"):
                # No send was possible. Exit the reservation before asking for sign-in.
                raise SignInRequired("The portal session is no longer available for submission.")
            mark_sending()
            return await self._post_plan_change(url, form)

    async def _post_plan_change(self, url: str, form: bytes) -> Submission:
        try:
            reply = await _send(self._session, "POST", url, "plan_change", accept="text/x-script",
                                form=form, body_statuses=(200, 202), limit=MAX_BYTES)
        except PortalAuthError as exc:
            if exc.result == "interactive_challenge_required" or exc.status == 403:
                raise AccessDenied() from None
            if exc.status == 401:
                raise SignInRequired() from None
            return Submission.UNVERIFIED
        if (300 <= reply.status < 400 and is_portal_login_redirect(reply.header("Location"))) or not _has_cookie(
            self._session, url, "auth-session"
        ):
            raise SignInRequired()
        _check_action_auth(reply.body)
        # No action response has been verified to prove rejection or acceptance.
        return Submission.UNVERIFIED


def _check_action_auth(body: bytes) -> None:
    """Recognize known Single Fetch auth signals; all other action data is untrusted."""
    if not body:
        return
    try:
        value = decode(body)
    except DecodeError:
        return
    if isinstance(value, TaggedValue) and value.tag == "SingleFetchRedirect":
        destination = value.values[0]
        if isinstance(destination, dict) and is_portal_login_redirect(destination.get("redirect")):
            raise SignInRequired()
    route = value.get(PLAN_ROUTE) if isinstance(value, dict) else None
    error = (route if isinstance(route, dict) else value)
    if isinstance(error, dict):
        error = error.get("error")
    if isinstance(error, TaggedValue) and error.tag == "ErrorResponse":
        if error.values[1] == 401:
            raise SignInRequired()
        if error.values[1] == 403:
            raise AccessDenied()


@asynccontextmanager
async def portal_session(identifier: str, password: str, *, allow_plan_changes: bool = False) -> AsyncIterator[PortalSession]:
    """Open an authenticated portal session, read-only unless explicitly opted in."""
    jar = aiohttp.CookieJar()
    try:
        async with aiohttp.ClientSession(cookie_jar=jar, trust_env=False, auto_decompress=False,
                                         timeout=aiohttp.ClientTimeout(total=15)) as session:
            account_id = await _sign_in(session, identifier, password)
            yield PortalSession(session, account_id, allow_plan_changes=allow_plan_changes)
    finally:
        jar.clear()
