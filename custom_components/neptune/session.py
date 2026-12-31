"""Own an authenticated read session and replace it once on confirmed expiry."""

from asyncio import Lock
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from time import monotonic
from typing import Generic, Protocol, TypeVar

from .client import PlanReader, PlanReading
from .exceptions import AccessDenied, RateLimited, ServiceUnavailable, SessionExpired, SignInRequired

_SIGN_IN_COOLDOWN_SECONDS = 60
_Session = TypeVar("_Session")
_Result = TypeVar("_Result")


class SessionManager(Generic[_Session]):
    """Serialize account reads and own the active session's context manager."""

    def __init__(self, open_session: Callable[[], AbstractAsyncContextManager[_Session]]) -> None:
        self._open_session = open_session
        self._lock = Lock()
        self._context: AbstractAsyncContextManager[_Session] | None = None
        self._session: _Session | None = None
        self._login_blocked: type[SignInRequired] | type[AccessDenied] | None = None
        self._retry_after: float | None = None
        self._rate_limited_until = 0.0
        self._closed = False

    @property
    def rate_limit_remaining(self) -> float:
        return max(0, self._rate_limited_until - monotonic())

    async def _sign_in(self) -> _Session:
        if self._retry_after is not None and monotonic() < self._retry_after:
            raise ServiceUnavailable()
        context = self._open_session()
        try:
            session = await context.__aenter__()
        except RateLimited:
            raise  # Let run() apply the provider's pause, not the generic sign-in cooldown.
        except ServiceUnavailable:
            self._retry_after = monotonic() + _SIGN_IN_COOLDOWN_SECONDS
            raise ServiceUnavailable() from None
        self._context = context
        self._session = session
        self._retry_after = None
        return session

    async def _discard(self) -> None:
        context, self._context, self._session = self._context, None, None
        if context is not None:
            await context.__aexit__(None, None, None)

    async def run(self, read: Callable[[_Session], Awaitable[_Result]]) -> _Result:
        async with self._lock:
            if self._closed:
                raise ServiceUnavailable()
            if self._login_blocked is not None:
                raise self._login_blocked()
            if delay := self.rate_limit_remaining:
                raise RateLimited(delay)
            attempts = 2 if self._session is not None else 1
            for _ in range(attempts):
                try:
                    session = self._session if self._session is not None else await self._sign_in()
                    return await read(session)
                except RateLimited as exc:
                    self._rate_limited_until = monotonic() + exc.retry_after
                    raise
                except SessionExpired:
                    await self._discard()
                except (SignInRequired, AccessDenied) as exc:
                    self._login_blocked = type(exc)
                    await self._discard()
                    raise self._login_blocked() from None
            # A freshly issued session failed. Stop until the entry is reconfigured.
            self._login_blocked = SignInRequired
            raise SignInRequired()

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            await self._discard()


class SignInProvider(Protocol):
    async def sign_in(self) -> PlanReader:
        """Open a new authenticated reader, or raise a normalized provider error."""
        ...


class SessionPlanReader:
    """Single-service adapter to the same lifecycle used for account polling."""

    def __init__(self, provider: SignInProvider) -> None:
        @asynccontextmanager
        async def open_reader():
            yield await provider.sign_in()

        self._manager = SessionManager(open_reader)

    async def read_plan(self, service_id: str) -> PlanReading:
        return await self._manager.run(lambda reader: reader.read_plan(service_id))
