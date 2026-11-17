#!/bin/bash
# Oracle: replays a perfect transcript, so `harbor run -a oracle` checks the
# environment and the scorer end to end without calling a model.
mkdir -p /logs/agent
cp /solution/transcript.jsonl /logs/agent/claude-code.txt
