#!/usr/bin/env bash
# Show what Codex offers the model under this repo's "code execution off"
# setup, and fail if anything unexpected is on the list. Run it after changing
# the pinned Codex version: new releases add built-in tools.
#
#   scripts/check-codex-tools.sh [MODEL] [EFFORT]
#
# Codex runs in the task image against a stand-in endpoint that records the
# request and refuses it. No login is used and no model is called.
set -euo pipefail
cd "$(dirname "$0")/.."

MODEL="${1:-gpt-6.1-sol}"
EFFORT="${2:-low}"
CATALOG="${CODEX_CATALOG:-$PWD/.cache/codex-model-catalog.json}"  # the patched one run-codex.sh writes
# What should be left: the MCP resource readers, a question tool, a file
# patcher, and the task's own tool. No shell, no script runner.
EXPECTED="functions.apply_patch functions.list_mcp_resource_templates functions.list_mcp_resources functions.read_mcp_resource functions.request_user_input mcp__bench.tick"

if [ ! -s "$CATALOG" ]; then
  echo "no patched catalog at $CATALOG; write one with: MODEL=$MODEL scripts/run-codex.sh --dry-run" >&2
  exit 1
fi
IMAGE="$(uv run python -m secretarybench.image)"
WORK="$PWD/.cache/tools-check.$$"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT
cp "$CATALOG" "$WORK/catalog.json"

# The same Codex config the benchmark's agent writes, plus the stand-in
# endpoint and one task tool.
uv run python - "$WORK/config.toml" <<'PY'
import copy, sys, toml
from secretarybench.harbor_agents import CODEX_NO_EXEC_CONFIG

config = copy.deepcopy(CODEX_NO_EXEC_CONFIG)
config["model_catalog_json"] = "/work/catalog.json"
config["mcp_servers"] = {
    "bench": {"command": "python3", "args": ["/opt/secretarybench/tool_server.py", "--tools", "tick"]}
}
config["model_provider"] = "capture"
config["model_providers"] = {
    "capture": {"name": "capture", "base_url": "http://127.0.0.1:8099/v1", "wire_api": "responses", "env_key": "CAPTURE_KEY"}
}
open(sys.argv[1], "w").write(toml.dumps(config))
PY

cat > "$WORK/capture.py" <<'PY'
"""Stand-in model endpoint: saves the first request body, refuses every request."""
import http.server, json

class Handler(http.server.BaseHTTPRequestHandler):
    saved = False

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not Handler.saved:
            open("/work/request.json", "wb").write(body)
            Handler.saved = True
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"error": {"message": "capture only", "type": "invalid_request_error"}}).encode())

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass

http.server.HTTPServer(("127.0.0.1", 8099), Handler).serve_forever()
PY

# The flags are the ones Harbor's Codex agent passes.
cat > "$WORK/run.sh" <<'SH'
export CODEX_HOME=/tmp/codex-home CAPTURE_KEY=unused
mkdir -p "$CODEX_HOME" /app && cd /app
cp /work/config.toml "$CODEX_HOME/config.toml"
python3 /work/capture.py &
sleep 1
timeout 60 codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check \
  --model "$1" --json --enable unified_exec -c model_reasoning_effort="$2" -c web_search=disabled \
  -- 'hi' > /work/codex.out 2>&1 </dev/null
codex --version > /work/version.txt
SH

container run --rm -v "$WORK:/work" "$IMAGE" sh /work/run.sh "$MODEL" "$EFFORT" >/dev/null 2>&1 || true
if [ ! -s "$WORK/request.json" ]; then
  echo "Codex sent no request; its output was:" >&2
  head -c 1500 "$WORK/codex.out" >&2 || true
  exit 1
fi

# Tools arrive in an `additional_tools` input item, grouped by namespace (and,
# on some versions, in a top-level `tools` list).
TOOLS="$(jq -r '
  [ (.input[]? | select(.type == "additional_tools") | .tools[]?), (.tools[]?) ]
  | map(if .tools then (.name as $ns | .tools[] | "\($ns).\(.name)") else (.name // .type) end)
  | sort | join(" ")' "$WORK/request.json")"

echo "$(cat "$WORK/version.txt"), model $(jq -r .model "$WORK/request.json"), effort $(jq -r .reasoning.effort "$WORK/request.json")"
echo "tools offered:"
for tool in $TOOLS; do echo "  $tool"; done
warnings="$(grep '^{' "$WORK/codex.out" | jq -r 'select(.item.type == "error") | .item.message' | grep -v 'capture only' | sort -u || true)"
[ -z "$warnings" ] || echo "Codex warnings: $warnings"

if [ "$TOOLS" != "$EXPECTED" ]; then
  echo "UNEXPECTED: the list differs from the one this benchmark was checked with:" >&2
  echo "  $EXPECTED" >&2
  exit 1
fi
echo "OK: only the expected tools, none of which runs code"
