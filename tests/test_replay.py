"""The opt-in replay workflow stays apart from the quality gate: manual only, its own status context and concurrency group, no run summary,
no token in the step that runs source code, and the same lane checks as the database lane of quality.yml."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
import poll  # noqa: E402

def code(text: str) -> str:
    """The file without its comment lines: the comments explain the separation and name the quality contexts on purpose."""
    return '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('#'))


REPLAY = code((ROOT / '.github/workflows/replay.yml').read_text())
QUALITY = code((ROOT / '.github/workflows/quality.yml').read_text())
REPORT_PATH = ROOT / 'bin/report-replay.sh'
REPORT = code(REPORT_PATH.read_text())


def block(text: str, start: str, end: str) -> str:
    m = re.search(rf'^{re.escape(start)}\n(.*?)^{re.escape(end)}', text, re.M | re.S)
    if not m:
        raise AssertionError(f'block {start!r} not found')
    return m.group(1)


def step(text: str, name: str) -> str:
    """One named step, up to the next step of the same list."""
    m = re.search(rf'^( *)- name: {re.escape(name)}\n.*?(?=^\1- |\Z)', text, re.M | re.S)
    if not m:
        raise AssertionError(f'step {name!r} not found')
    return m.group(0)


def pins(text: str) -> set[str]:
    return set(re.findall(r'uses: (actions/setup-(?:node|python)@[0-9a-f]{40})', text))


class ReplayIsolationTests(unittest.TestCase):
    def test_manual_dispatch_only(self):
        triggers = block(REPLAY, 'on:', 'permissions:')
        self.assertIn('workflow_dispatch:', triggers)
        for other in ('schedule', 'push', 'pull_request', 'workflow_run', 'workflow_call'):
            self.assertNotIn(other, triggers)
        self.assertNotIn('pull_request', REPLAY)

    def test_own_status_context_never_the_quality_ones(self):
        self.assertNotIn('ci/quality', REPLAY)
        self.assertNotIn('ci/quality', REPORT)
        self.assertIn('status.py" pending ci/replay running', REPLAY)
        self.assertIn('context=ci/replay', REPORT)
        self.assertNotIn('report-job.sh', REPLAY)
        self.assertNotIn('report-run.sh', REPLAY)

    def test_never_writes_a_run_summary(self):
        self.assertNotIn('summary.json', REPLAY)
        self.assertNotIn('summary.json', REPORT)

    def test_poller_and_pulse_do_not_dispatch_it(self):
        self.assertEqual(poll.WORKFLOW, 'quality.yml')
        self.assertEqual(poll.CONTEXT, 'ci/quality')
        for name in ('bin/poll.py', 'bin/pulse.py', '.github/workflows/pulse.yml', '.github/workflows/pulse-watchdog.yml',
                     '.github/workflows/quality.yml', 'bin/report-job.sh', 'bin/report-run.sh'):
            self.assertNotIn('replay', (ROOT / name).read_text(), name)

    def test_concurrency_group_is_its_own(self):
        self.assertIn("group: ${{ format('replay-{0}', inputs.sha) }}", REPLAY)
        self.assertIn("format('test-{0}', inputs.sha)", QUALITY)
        self.assertIn('cancel-in-progress: false', REPLAY)

    def test_no_permissions_and_no_token_where_source_code_runs(self):
        self.assertIn('\npermissions: {}\n', REPLAY)
        self.assertNotIn('actions: write', REPLAY)
        run = step(REPLAY, 'Run')
        self.assertNotIn('secrets.', run)
        self.assertNotIn('TOKEN', run)
        self.assertNotIn('secrets.', block(REPLAY, '    env:\n      LABEL: replay', '    steps:'))

    def test_same_lane_as_the_quality_database_jobs(self):
        run = step(REPLAY, 'Run')
        self.assertIn('--workflow quality-full.yml --job replay --label "$LABEL"', run)
        self.assertIn('--pg-image postgres:17 --pg-container "$PG_CONTAINER"', run)
        self.assertIn('--node 24 --python 3.12', run)
        self.assertIn('LABEL: replay', REPLAY)
        self.assertIn("ports: ['55432:5432']", REPLAY)
        self.assertIn('image: postgres:17', REPLAY)
        self.assertTrue(pins(REPLAY))
        self.assertEqual(pins(REPLAY), pins(QUALITY))

    def test_report_posts_only_ci_replay_and_prints_fixed_lines(self):
        cases = [
            (None, 'error'),
            ({'label': 'replay', 'state': 'success', 'steps_ok': 4, 'steps_run': 4, 'seconds': 61.2, 'reason': ''}, 'success'),
            ({'label': 'replay', 'state': 'failure', 'steps_ok': 3, 'steps_run': 4, 'seconds': 9, 'reason': ''}, 'failure'),
        ]
        for result, state in cases:
            with tempfile.TemporaryDirectory() as tmp:
                if result is not None:
                    Path(tmp, 'result.json').write_text(json.dumps(result))
                env = {'PATH': os.environ.get('PATH', ''), 'RUNNER_TEMP': tmp, 'SHA': 'a' * 40, 'RUN_DATE': '2026-01-01'}
                out = subprocess.run(['bash', str(REPORT_PATH)], env=env, capture_output=True, text=True, timeout=60).stdout
                self.assertEqual(out.strip().split('\n'), ['log: not configured', f'result: {state}', 'status ci/replay: not configured'])
                self.assertTrue(Path(tmp, 'job.log').exists())
                if result is None:
                    self.assertEqual(json.loads(Path(tmp, 'result.json').read_text())['label'], 'replay')


if __name__ == '__main__':
    unittest.main()
