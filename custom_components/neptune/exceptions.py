"""Normalized portal failures; none require exposing a response body."""

from .models import PlanReadOutcome


class ReadError(Exception):
    outcome = PlanReadOutcome.UNEXPECTED_RESPONSE


class SignInRequired(ReadError):
    """Authentication is required, but expiry has not necessarily been established."""

    outcome = PlanReadOutcome.SIGN_IN_REQUIRED


class InvalidCredentials(SignInRequired):
    """Ory explicitly rejected the supplied username/password."""


class SessionExpired(SignInRequired):
    """The provider explicitly reported an expired session that can be replaced."""

    outcome = PlanReadOutcome.SESSION_EXPIRED


class AccessDenied(ReadError):
    """Access was refused or challenged without a supported way to proceed."""

    outcome = PlanReadOutcome.ACCESS_DENIED


class ServiceUnavailable(ReadError):
    """A transport or provider failure prevented a fresh read."""

    outcome = PlanReadOutcome.UNAVAILABLE


class RateLimited(ServiceUnavailable):
    """Neptune asked this account to pause requests."""

    def __init__(self, retry_after: float = 120) -> None:
        self.retry_after = retry_after
        super().__init__("Neptune rate-limited requests.")


class TransportError(ServiceUnavailable):
    """A connection or request timeout prevented a read."""


class UnexpectedResponse(ReadError):
    """The portal did not return a usable subscription response."""


class DecodeError(UnexpectedResponse):
    """The Single Fetch response could not be decoded safely."""


class PortalLoaderError(UnexpectedResponse):
    """The service or plan loader reported an error."""

    outcome = PlanReadOutcome.PORTAL_LOADER_ERROR


class SubscriptionMismatch(UnexpectedResponse):
    """The portal did not identify the requested subscription in both loaders."""

    outcome = PlanReadOutcome.WRONG_SUBSCRIPTION


class HTTPError(UnexpectedResponse):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f"The portal returned HTTP {status}.")
