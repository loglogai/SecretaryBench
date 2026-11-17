#!/bin/bash
# Scores the harness transcript against the expected event stream. No reward
# file is written if the transcript is missing or empty, so harness failures
# surface as trial errors instead of wrong answers.
python3 /tests/score.py \
  --agent-logs /logs/agent \
  --expected /tests/expected.json \
  --out /logs/verifier
