#!/usr/bin/env bash
# End of a replay run (.github/workflows/replay.yml): store its log and result in the log repository as replay.log and replay.json, then post
# the separate `ci/replay` status. It never posts `ci/quality` or `ci/quality/<job>` and never writes a run summary.json.
#   SHA, RUN_DATE, TARGET_URL, SRC_REPO, SRC_TOKEN, LOG_REPO, LOG_TOKEN in the environment.
set -uo pipefail
bin=$(cd "$(dirname "$0")" && pwd)
label=replay
context=ci/replay
result="$RUNNER_TEMP/result.json"
if [ ! -f "$result" ]; then
  printf '{"label":"%s","state":"error","steps_ok":0,"steps_run":0,"seconds":0,"reason":"job did not reach its steps"}\n' "$label" >"$result"
fi
touch "$RUNNER_TEMP/job.log"
bash "$bin/push-log.sh" "${RUN_DATE:-$(date -u +%F)}" "$RUNNER_TEMP/job.log" "$label.log" "$result" "$label.json" || true
read -r state desc < <(python3 - "$result" <<'PY'
import json, sys
try:
    r = json.load(open(sys.argv[1]))
except ValueError:
    r = {}
state = r.get('state') if r.get('state') in ('success', 'failure', 'error') else 'error'
print(state, f"steps {r.get('steps_ok', 0)}/{r.get('steps_run', 0)} in {round(r.get('seconds', 0))}s")
PY
)
echo "result: ${state:-error}"
python3 "$bin/status.py" "${state:-error}" "$context" "${desc:-no result}"
