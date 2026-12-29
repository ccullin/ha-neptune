"""Read the Internet service links in the server-rendered portal home page."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from .validation import valid_id, valid_label

PORTAL_ORIGIN = "https://www.neptune.net.au"
PORTAL_HOME = f"{PORTAL_ORIGIN}/portal"
_SERVICE_PATH = re.compile(r"/portal/internet/([^/]+)(?:/plan)?/?")
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})


class ServiceDiscoveryError(Exception):
    """Fixed diagnostics only: never include the response or service identifiers."""


@dataclass(frozen=True)
class InternetService:
    name: str = field(repr=False)
    service_id: str = field(repr=False)


@dataclass
class _Region:
    label: str | None
    labelled_by: str | None
    headings: list[tuple[str, list[str]]] = field(default_factory=list)
    links: list[tuple[str, list[str]]] = field(default_factory=list)

    def is_internet(self) -> bool:
        if self.labelled_by:
            headings = [text for key, text in self.headings if key == self.labelled_by]
            return len(headings) == 1 and _label(headings[0]) == "Internet"
        return self.label == "Internet"


@dataclass
class _Element:
    tag: str
    hidden: bool
    in_main: bool
    region: _Region | None
    text: list[str] | None = None


def _label(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


def _linked_service_id(href: str) -> str | None:
    if not href or "\\" in href or any(ord(char) < 33 for char in href):
        return None
    try:
        target = urlsplit(urljoin(PORTAL_HOME, href))
    except ValueError:
        return None
    if f"{target.scheme}://{target.netloc}" != PORTAL_ORIGIN:
        return None
    match = _SERVICE_PATH.fullmatch(target.path)
    return match[1] if match and valid_id(match[1]) else None


class _PortalHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.regions: list[_Region] = []
        self._stack: list[_Element] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag in _VOID:
            return
        if len(self._stack) >= 256:
            raise ServiceDiscoveryError("Unexpected portal page structure.")
        attributes = dict(attrs)
        parent = self._stack[-1] if self._stack else None
        role = attributes.get("role")
        hidden = (bool(parent and parent.hidden) or "hidden" in attributes
                  or attributes.get("aria-hidden") == "true" or tag in {"script", "style", "template", "noscript"})
        main = bool((parent and parent.in_main) or tag == "main" or role == "main")
        region = parent.region if parent else None
        text = None
        if not hidden and main:
            label, labelled_by = attributes.get("aria-label"), attributes.get("aria-labelledby")
            if (tag == "section" or role == "region") and (label or labelled_by):
                region = _Region(label, labelled_by)
                self.regions.append(region)
            if region is not None:
                if tag in _HEADINGS and (heading_id := attributes.get("id")):
                    text = []
                    region.headings.append((heading_id, text))
                elif tag == "a" and (service_id := _linked_service_id(attributes.get("href") or "")):
                    text = []
                    region.links.append((service_id, text))
        self._stack.append(_Element(tag, hidden, main, region, text))

    def handle_endtag(self, tag) -> None:
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                break

    def handle_data(self, data) -> None:
        if self._stack and not self._stack[-1].hidden:
            for element in self._stack:
                if element.text is not None:
                    element.text.append(data)


def parse_internet_services(body: bytes) -> tuple[InternetService, ...]:
    parser = _PortalHTML()
    try:
        parser.feed(body.decode("utf-8"))
        parser.close()
    except (ValueError, AssertionError):
        raise ServiceDiscoveryError("Unexpected portal page structure.") from None
    regions = [region for region in parser.regions if region.is_internet()]
    if len(regions) != 1:
        raise ServiceDiscoveryError("Expected one Internet section on the portal page.")

    names_by_id: dict[str, str] = {}
    for service_id, text in regions[0].links:
        name = _label(text)
        if not valid_label(name):
            raise ServiceDiscoveryError("An internet service link has no valid display name.")
        if names_by_id.setdefault(service_id, name) != name:
            raise ServiceDiscoveryError("An internet service has conflicting display names.")
    return tuple(InternetService(name, service_id) for service_id, name in names_by_id.items())


def select_service(services: Iterable[InternetService], name: str) -> InternetService:
    matches = [service for service in services if service.name == name]
    if not matches:
        raise ServiceDiscoveryError("No internet service matches that exact name.")
    if len(matches) != 1:
        raise ServiceDiscoveryError("Multiple internet services have that exact name.")
    return matches[0]
