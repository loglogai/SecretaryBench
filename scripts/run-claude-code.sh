#!/usr/bin/env bash
# Run a Claude Code job through Harbor. MODEL picks configs/claude-code-$MODEL.yaml
# (default opus-5.5); extra arguments go to `harbor run`, e.g.
#   MODEL=fable-5.2 scripts/run-claude-code.sh -p tasks -i 'call-*' -k 3
#
# To continue an interrupted job:  scripts/run-claude-code.sh --resume jobs/<name>
set -euo pipefail
cd "$(dirname "$0")/.."

MODEL="${MODEL:-opus-5.5}"  # picks configs/claude-code-$MODEL.yaml

api_key="${ANTHROPIC_API_KEY:-}"
if [ -z "$api_key" ]; then
  echo "set ANTHROPIC_API_KEY in the environment before running" >&2
  exit 1
fi

# Harbor forwards some CLAUDE_*/ANTHROPIC_* variables into the container. Drop any
# ambient session settings so the harness under test runs on its defaults.
for name in $(env | sed -n -E 's/^((CLAUDE|ANTHROPIC)[A-Za-z0-9_]*)=.*/\1/p'); do
  unset "$name"
done

export ANTHROPIC_API_KEY="$api_key"
export HARBOR_TELEMETRY=0

source scripts/harbor-common.sh
run_harbor "configs/claude-code-$MODEL.yaml" "$@"
