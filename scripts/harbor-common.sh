# Shared by the run scripts. Source it after the harness's credentials are set.

# Every task runs in one prebuilt image, so Harbor never builds during a job.
# This builds it if it is missing, which is only after the image's sources
# change; otherwise it returns at once.
ensure_image() {
  uv run python -m secretarybench.image >/dev/null
}

# run_harbor CONFIG [--resume JOB_DIR] [harbor args...]
#   Starts a job from CONFIG, or with --resume continues an interrupted one:
#   trials that never finished run again, and so do trials that ended in a
#   harness error or that the scorer refused to score (an API failure). Trials
#   that were scored are kept.
run_harbor() {
  local config="$1"
  shift
  ensure_image
  if [ "${1:-}" = "--resume" ]; then
    local job_dir="$2"
    shift 2
    exec uv run harbor job resume -p "$job_dir" -f RuntimeError -f RewardFileNotFoundError "$@"
  fi
  exec uv run harbor run -c "$config" --yes "$@"
}
