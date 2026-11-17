#!/usr/bin/env bash
# Run a Codex job through Harbor. MODEL picks configs/codex-$MODEL.yaml; extra
# arguments go to `harbor run`, e.g.
#   MODEL=gpt-6-astra scripts/run-codex.sh -p tasks -i 'call-*' -k 3
#
# To continue an interrupted job:  scripts/run-codex.sh --resume jobs/<name>
set -euo pipefail
cd "$(dirname "$0")/.."

MODEL="${MODEL:-gpt-6.1-sol}"
CATALOG="$PWD/.cache/codex-model-catalog.json"

if [ -z "${OPENAI_API_KEY:-}" ]; then
  echo "set OPENAI_API_KEY in the environment before running" >&2
  exit 1
fi

# Patch a copy of Codex's model catalog so every model makes direct tool calls:
#   tool_mode                     code_mode_only -> direct (no script tool)
#   supports_search_tool          off, or MCP tools hide behind a tool search
#                                 that fails in direct mode
#   experimental_supported_tools  none (drops the clock and async-message tools)
#   multi_agent_version           removed (drops the sub-agent tools)
mkdir -p "$(dirname "$CATALOG")"
for attempt in 1 2 3 4; do
  codex debug models </dev/null 2>/dev/null | jq '
    .models |= map(
      .tool_mode = "direct"
      | .supports_search_tool = false
      | .experimental_supported_tools = []
      | del(.multi_agent_version))' > "$CATALOG.tmp.$$"
  listed="$(jq -r --arg model "$MODEL" '[.models[] | select(.slug == $model)] | length' "$CATALOG.tmp.$$")"
  [ "$listed" = 1 ] && break
  sleep 5
done
if [ "$listed" != 1 ]; then
  rm -f "$CATALOG.tmp.$$"
  echo "model $MODEL is not in Codex's model catalog (or the catalog could not be fetched)" >&2
  exit 1
fi
mv "$CATALOG.tmp.$$" "$CATALOG"

export SECRETARYBENCH_CODEX_CATALOG="$CATALOG"
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"  # so Harbor can import the agent
export HARBOR_TELEMETRY=0

source scripts/harbor-common.sh
run_harbor "configs/codex-$MODEL.yaml" "$@"
