#!/usr/bin/env python3
"""Private-source probe preparation, result validation, and public-run heartbeat."""

import base64
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote, urlencode

from poll import ApiError, api

WORKFLOW = "service-probe.yml"
PROBE_PATH = "scripts/check-catalog-performance.mjs"
MAX_SOURCE_BYTES = 64 * 1024
MAX_RESULT_BYTES = 64 * 1024
RUN_INTERVAL = dt.timedelta(hours=3)
HEARTBEAT_LIMIT = dt.timedelta(hours=7)
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
SHA = re.compile(r"[0-9a-f]{40}")


def fetch_probe(repo: str, token: str, root: Path) -> None:
    if not REPO.fullmatch(repo) or not token:
        raise ValueError("source not configured")
    default_branch = api("GET", f"/repos/{repo}", token)["default_branch"]
    sha = api("GET", f"/repos/{repo}/branches/{quote(default_branch, safe='')}", token)["commit"]["sha"]
    if not SHA.fullmatch(sha):
        raise ValueError("invalid source reference")
    source = api("GET", f"/repos/{repo}/contents/{PROBE_PATH}?ref={sha}", token)
    if source.get("type") != "file" or source.get("encoding") != "base64" or not 1 <= source["size"] <= MAX_SOURCE_BYTES:
        raise ValueError("invalid probe source")
    decoded = base64.b64decode("".join(source["content"].split()), validate=True)
    if len(decoded) != source["size"]:
        raise ValueError("incomplete probe source")
    (root / "probe-source.mjs").write_bytes(decoded)
    (root / "probe-sha").write_text(f"{sha}\n", encoding="ascii")


def verified_probe(path: Path, exit_code: int) -> bool:
    if exit_code:
        return False
    try:
        with path.open("rb") as source:
            data = source.read(MAX_RESULT_BYTES + 1)
        if len(data) > MAX_RESULT_BYTES:
            return False
        result = json.loads(data)
    except (OSError, ValueError):
        return False
    return (isinstance(result, dict) and result.get("schema") == 1 and result.get("status") == "pass"
            and result.get("placement") == "offhost" and result.get("verifiedAvailability") is True
            and result.get("checkScope") != "readiness-only" and bool(result.get("summaries")))


def timestamp(value) -> dt.datetime | None:
    try:
        stamp = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo is not None else None


def heartbeat(runs: list, now: dt.datetime) -> tuple[bool, bool]:
    """Return whether a probe is due and whether there is an independently verified result."""
    attempts = [timestamp(run.get("created_at")) for run in runs]
    latest = max((stamp for stamp in attempts if stamp is not None and stamp <= now), default=None)
    active = any(run.get("status") in {"queued", "in_progress", "pending", "requested", "waiting"} for run in runs)
    due = not active and (latest is None or now - latest >= RUN_INTERVAL)
    successes = (timestamp(run.get("updated_at")) for run in runs
                 if run.get("status") == "completed" and run.get("conclusion") == "success")
    fresh = any(stamp is not None and dt.timedelta() <= now - stamp <= HEARTBEAT_LIMIT for stamp in successes)
    return due, fresh


def watchdog(repo: str, token: str, ref: str, now: dt.datetime, *, dispatch: bool) -> bool:
    if not REPO.fullmatch(repo) or not token or not ref:
        raise ValueError("runner not configured")
    path = f"/repos/{repo}/actions/workflows/{WORKFLOW}"
    query = urlencode({"branch": ref, "per_page": 20, "exclude_pull_requests": "true"})
    runs = api("GET", f"{path}/runs?{query}", token)["workflow_runs"]
    due, fresh = heartbeat(runs, now)
    if due and dispatch:
        api("POST", f"{path}/dispatches", token, {"ref": ref})
        print("probe heartbeat: dispatched", flush=True)
    print("probe heartbeat: " + ("current" if fresh else "no verified success in the last 7 hours"), flush=True)
    return fresh


def main(args: list[str]) -> int:
    mode = args[0] if args else ""
    try:
        if mode in {"schedule", "heartbeat"}:
            fresh = watchdog(os.environ["SELF_REPO"], os.environ["DISPATCH_TOKEN"], os.environ["SELF_REF"],
                             dt.datetime.now(dt.timezone.utc), dispatch=mode == "schedule")
            return 0 if fresh else 1
        root = Path(os.environ["RUNNER_TEMP"])
        if mode == "fetch":
            fetch_probe(os.environ["SRC_REPO"], os.environ["SRC_TOKEN"], root)
            print("probe: source fetched", flush=True)
            return 0
        if mode == "result":
            passed = verified_probe(root / "probe.json", int(args[1]))
            (root / "probe-state").write_text("success\n" if passed else "failure\n", encoding="ascii")
            print("probe: " + ("verified" if passed else "failed"), flush=True)
            return 0 if passed else 1
    except (ApiError, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        print("probe: required evidence unavailable", flush=True)
        return 1
    print("probe: invalid command", flush=True)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
