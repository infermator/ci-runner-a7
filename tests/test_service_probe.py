import base64
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import service_probe  # noqa: E402


NOW = dt.datetime(2026, 12, 6, 21, tzinfo=dt.timezone.utc)


def run(hours: int, state="success") -> dict:
    stamp = (NOW - dt.timedelta(hours=hours)).isoformat()
    return {"created_at": stamp, "updated_at": stamp, "status": "completed" if state else "queued", "conclusion": state}


class ServiceProbeTests(unittest.TestCase):
    def test_fetch_pins_the_script_to_the_resolved_source_commit(self):
        source = b"console.log('test')\n"
        sha = "a" * 40
        responses = [{"default_branch": "main"}, {"commit": {"sha": sha}},
                     {"type": "file", "encoding": "base64", "size": len(source),
                      "content": base64.b64encode(source).decode()}]
        with tempfile.TemporaryDirectory() as path, mock.patch.object(service_probe, "api", side_effect=responses) as api:
            root = Path(path)
            service_probe.fetch_probe("owner/source", "token", root)
            self.assertEqual((root / "probe-source.mjs").read_bytes(), source)
            self.assertEqual((root / "probe-sha").read_text().strip(), sha)
        api.assert_called_with("GET", f"/repos/owner/source/contents/{service_probe.PROBE_PATH}?ref={sha}", "token")

    def test_result_requires_independent_full_journeys_and_a_successful_process(self):
        result = {"schema": 1, "status": "pass", "placement": "offhost", "verifiedAvailability": True, "summaries": [{}]}
        with tempfile.TemporaryDirectory() as path:
            receipt = Path(path) / "probe.json"
            receipt.write_text(json.dumps(result))
            self.assertTrue(service_probe.verified_probe(receipt, 0))
            self.assertFalse(service_probe.verified_probe(receipt, 124))
            for invalid in ({"placement": "unknown"}, {"verifiedAvailability": False}, {"summaries": []},
                            {"checkScope": "readiness-only"}):
                with self.subTest(invalid=invalid):
                    receipt.write_text(json.dumps({**result, **invalid}))
                    self.assertFalse(service_probe.verified_probe(receipt, 0))

    def test_missed_heartbeats_do_not_turn_green_for_a_queued_attempt(self):
        self.assertEqual(service_probe.heartbeat([], NOW), (True, False))
        self.assertEqual(service_probe.heartbeat([run(6), run(1, "failure")], NOW), (False, True))
        self.assertEqual(service_probe.heartbeat([run(8), run(1, None)], NOW), (False, False))
        self.assertEqual(service_probe.heartbeat([run(8)], NOW), (True, False))
        self.assertEqual(service_probe.heartbeat([run(-1), run(8)], NOW), (True, False))

    def test_watchdog_dispatches_due_probe_and_reports_first_heartbeat_missing(self):
        with mock.patch.object(service_probe, "api", side_effect=[{"workflow_runs": []}, None]) as api:
            self.assertFalse(service_probe.watchdog("owner/runner", "token", "main", NOW, dispatch=True))
        self.assertEqual(api.call_args_list, [
            mock.call("GET", "/repos/owner/runner/actions/workflows/service-probe.yml/runs?branch=main&per_page=20&exclude_pull_requests=true", "token"),
            mock.call("POST", "/repos/owner/runner/actions/workflows/service-probe.yml/dispatches", "token", {"ref": "main"}),
        ])

    def test_secondary_watchdog_checks_freshness_without_queuing_a_duplicate(self):
        with mock.patch.object(service_probe, "api", return_value={"workflow_runs": []}) as api:
            self.assertFalse(service_probe.watchdog("owner/runner", "token", "main", NOW, dispatch=False))
        api.assert_called_once()

    def test_watchdog_only_schedules_on_manual_dispatch_of_the_default_branch(self):
        workflow = (ROOT / ".github/workflows/pulse-watchdog.yml").read_text()
        self.assertIn("\n  workflow_dispatch:\n  workflow_run:\n", workflow)
        self.assertIn("if: github.event_name == 'workflow_run' || "
                      "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)", workflow)
        self.assertIn("if: always() && (github.event_name == 'workflow_dispatch' || "
                      "github.event.workflow_run.head_branch == github.event.repository.default_branch)", workflow)
        self.assertIn("SERVICE_PROBE_MODE: ${{ github.event_name == 'workflow_dispatch' && 'schedule' || 'heartbeat' }}", workflow)
        self.assertIn('service_probe.py" "$SERVICE_PROBE_MODE"', workflow)
        self.assertIn("actions: write", workflow)
        self.assertNotIn("secrets.", workflow)


if __name__ == "__main__":
    unittest.main()
