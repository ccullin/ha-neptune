"""Async read transport contract and an offline fixture adapter."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    body: bytes = field(default=b"", repr=False)

    def header(self, name: str) -> str:
        return next((value for key, value in self.headers.items() if key.lower() == name.lower()), "")


class Transport(Protocol):
    """A future HTTP adapter must verify TLS, never follow redirects, and not log raw data.

    Normalize connection failures to TransportError, OSError or TimeoutError.
    Only report SessionExpired when the provider explicitly establishes expiry.
    """

    async def request(self, method: Literal["GET"], url: str, *, headers: Mapping[str, str]) -> Response: ...


@dataclass(frozen=True)
class FixtureTransport:
    body: bytes = field(repr=False)

    async def request(self, method: Literal["GET"], url: str, *, headers: Mapping[str, str]) -> Response:
        if method != "GET":
            raise ValueError("Fixtures only support GET.")
        return Response(200, {"Content-Type": "text/x-script; charset=utf-8", "X-Remix-Response": "yes"}, self.body)
