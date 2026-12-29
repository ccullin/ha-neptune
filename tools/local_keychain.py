"""Read the authorized macOS Keychain item for local diagnostics, not HA."""

import json
import subprocess
import sys
from dataclasses import dataclass

from custom_components.neptune.validation import valid_id

# Preserve the existing item's metadata so no credential migration is needed.
_SERVICE = "ha-neptune browser pilot"
_ACCOUNT = "local-test"


@dataclass(frozen=True, repr=False, eq=False)
class LocalCredentials:
    identifier: str
    password: str


class KeychainStopped(Exception):
    """A fixed category safe for CLI output, without a backend error message."""


def load_cli_credentials() -> LocalCredentials:
    """Read the authorized item via macOS Security with a bounded wait."""
    if sys.platform != "darwin":
        raise KeychainStopped("macos_keychain_required")
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", _SERVICE, "-a", _ACCOUNT, "-w"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=20, check=False,
        )
    except subprocess.TimeoutExpired:
        raise KeychainStopped("keychain_access_timed_out") from None
    except OSError:
        raise KeychainStopped("keychain_access_failed") from None
    if result.returncode:
        raise KeychainStopped("keychain_credentials_not_saved" if result.returncode == 44 else "keychain_access_failed")
    return _parse_credentials(result.stdout)


def _parse_credentials(payload: bytes) -> LocalCredentials:
    try:
        values = json.loads(payload)
    except (TypeError, ValueError, RecursionError):
        raise KeychainStopped("invalid_keychain_credentials") from None
    if not isinstance(values, list) or len(values) not in (2, 3):
        raise KeychainStopped("invalid_keychain_credentials")
    identifier, password = values[:2]
    if not isinstance(identifier, str) or not identifier or not isinstance(password, str) or not password:
        raise KeychainStopped("invalid_keychain_credentials")

    # Accept the legacy record shape without using it for service selection.
    if len(values) == 3:
        selector = values[2]
        if not valid_id(selector):
            name = selector.get("connection_name") if isinstance(selector, dict) and set(selector) == {"connection_name"} else None
            if not (isinstance(name, str) and 0 < len(name) <= 200 and name == name.strip() and name.isprintable()):
                raise KeychainStopped("invalid_keychain_credentials")
    return LocalCredentials(identifier, password)
