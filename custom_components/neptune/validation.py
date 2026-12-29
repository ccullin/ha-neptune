"""Validate values used by the read request and subscription parser."""

import re
import unicodedata
from urllib.parse import urlsplit

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def is_portal_login_redirect(value: object) -> bool:
    """Recognize the portal's sign-in redirect; never use it as a request URL."""
    if not isinstance(value, str):
        return False
    try:
        target = urlsplit(value)
    except ValueError:
        return False
    return target.path == "/auth/ory/login" and (target.scheme, target.netloc) in (
        ("", ""), ("https", "www.neptune.net.au"),
    )


def valid_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def valid_label(value: object) -> bool:
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= 200
            and not any(unicodedata.category(char).startswith("C") or char in "\u2028\u2029"
                        for char in value))
