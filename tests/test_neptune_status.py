import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tools import neptune_status

from .portal_fixtures import SERVICE, fixture, with_provider_hold


class FixtureStatusTests(unittest.TestCase):
    def run_status(self, name):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            code = neptune_status.main(["--fixture", name])
        self.assertNotIn(SERVICE, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def test_normal_status_has_reference_fields_without_service_id(self):
        code, output, error = self.run_status("normal")
        self.assertEqual((code, error), (0, ""))
        for line in (
            "Offline fixture (not live Neptune status)", "Service: Holiday House", "Current plan: NBN 500/50",
            "Plan ID: NBN-500-50", "Monthly cost: AUD $90.00", "Download: 500 Mbps", "Upload: 50 Mbps",
            "Pending plan: None", "Plan change in progress: No", "Away Mode: Off", "State: normal",
            "Provider plan-change hold: Clear",
        ):
            self.assertIn(line, output.splitlines())

    def test_away_position_is_observed_even_if_restoring_or_held(self):
        code, output, error = self.run_status("pending-restore")
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Away Mode: On", output.splitlines())
        self.assertIn("Plan change in progress: Yes", output.splitlines())
        self.assertIn("State: restoring normal", output.splitlines())
        code, output, error = self.run_status("held-away")
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Away Mode: On", output.splitlines())
        self.assertIn("Provider plan-change hold: Held", output.splitlines())
        self.assertNotIn("You can change your plan", output)

    def test_partial_pending_change_never_looks_idle(self):
        code, output, error = self.run_status("pending-partial")
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Pending plan: Away Mode", output.splitlines())
        self.assertIn("Plan change in progress: Yes", output.splitlines())
        self.assertIn("State: unknown", output.splitlines())

    def test_malformed_hold_is_unknown_and_corrupt_fixture_prints_no_status(self):
        with TemporaryDirectory() as temp, patch.object(neptune_status, "_FIXTURE_DIR", Path(temp)):
            normal = Path(temp) / "normal.data"
            normal.write_bytes(with_provider_hold(fixture("normal"), service=None, plan=""))
            code, output, error = self.run_status("normal")
            self.assertEqual((code, error), (0, ""))
            self.assertIn("Provider plan-change hold: Unknown", output.splitlines())
            normal.write_bytes(b"fictional private detail")
            self.assertEqual(self.run_status("normal"), (1, "", "Error: unexpected_response\n"))
            normal.unlink()
            self.assertEqual(self.run_status("normal"), (1, "", "Error: could not read the subscription fixture.\n"))

    def test_cli_rejects_invalid_source_and_service_selection_arguments(self):
        for args in (["--fixture", "../../capture"], ["--fixture", "normal", "--live"], ["--live"],
                     ["--fixture", "normal", "--service", "Example Home"], ["--fixture", "normal", "--list-services"],
                     ["--live", "--list-services", "--service", "Example Home"], ["--live", "--service", ""],
                     ["--live", "--list-services", "--plans"], ["--fixture", "normal", "--plans"]):
            with self.subTest(args=args), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
                neptune_status.main(args)
            self.assertEqual(caught.exception.code, 2)
