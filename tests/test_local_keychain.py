import json
import subprocess
import unittest
from unittest.mock import patch

from tools import local_keychain

_IDENTIFIER = "fictional@example.invalid"
_PASSWORD = "fictional-passphrase"


class LocalKeychainTests(unittest.TestCase):
    def test_loads_credentials_only_and_both_legacy_record_formats(self):
        for extra in ([], ["fictional-subscription"], [{"connection_name": "Fictional connection"}]):
            with (self.subTest(extra=extra), patch.object(local_keychain.sys, "platform", "darwin"),
                  patch.object(local_keychain.subprocess, "run") as run):
                run.return_value = subprocess.CompletedProcess([], 0, json.dumps([_IDENTIFIER, _PASSWORD, *extra]).encode(), b"")
                credentials = local_keychain.load_cli_credentials()
                self.assertEqual((credentials.identifier, credentials.password), (_IDENTIFIER, _PASSWORD))
                self.assertFalse(hasattr(credentials, "service_id"))
                self.assertFalse(hasattr(credentials, "connection_name"))
                for value in (_IDENTIFIER, _PASSWORD):
                    self.assertNotIn(value, repr(credentials))
                    self.assertNotIn(value, str(run.call_args))
                run.assert_called_once_with(
                    ["/usr/bin/security", "find-generic-password", "-s", "ha-neptune browser pilot", "-a", "local-test", "-w"],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=20, check=False,
                )

    def test_rejects_malformed_records(self):
        for payload in (b"not JSON", b"[]", json.dumps([_IDENTIFIER, _PASSWORD, "../other"]).encode()):
            with (self.subTest(payload=payload), patch.object(local_keychain.sys, "platform", "darwin"),
                  patch.object(local_keychain.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, payload, b""))):
                with self.assertRaisesRegex(local_keychain.KeychainStopped, "invalid_keychain_credentials"):
                    local_keychain.load_cli_credentials()

    def test_normalizes_keychain_errors_without_including_subprocess_output(self):
        for code, result in ((44, "keychain_credentials_not_saved"), (1, "keychain_access_failed")):
            reply = subprocess.CompletedProcess([], code, _PASSWORD.encode(), _IDENTIFIER.encode())
            with (self.subTest(code=code), patch.object(local_keychain.sys, "platform", "darwin"),
                  patch.object(local_keychain.subprocess, "run", return_value=reply)):
                with self.assertRaises(local_keychain.KeychainStopped) as caught:
                    local_keychain.load_cli_credentials()
                self.assertEqual(str(caught.exception), result)
        with (patch.object(local_keychain.sys, "platform", "darwin"),
              patch.object(local_keychain.subprocess, "run", side_effect=subprocess.TimeoutExpired([], 20))):
            with self.assertRaisesRegex(local_keychain.KeychainStopped, "keychain_access_timed_out"):
                local_keychain.load_cli_credentials()

    def test_non_macos_does_not_attempt_keychain_access(self):
        with patch.object(local_keychain.sys, "platform", "linux"), patch.object(local_keychain.subprocess, "run") as run:
            with self.assertRaisesRegex(local_keychain.KeychainStopped, "macos_keychain_required"):
                local_keychain.load_cli_credentials()
            run.assert_not_called()
