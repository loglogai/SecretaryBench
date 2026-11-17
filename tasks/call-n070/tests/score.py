#!/usr/bin/env python3
"""Score a harness transcript against an expected event stream.

Reads Claude Code's stream-json log or Codex's `exec --json` log; the format
is detected from the content.

Standard library only: this file is copied into every task's tests/ directory
and runs inside the task container, and it is also imported by the local tests.

The transcript is flattened into one ordered list of events:
    "emit:<token>"  each whitespace-separated token of visible assistant text
    "call:<tool>"   each tool call that actually ran
and compared with the expected list. A tool call the harness refused (its
result is an error) never ran, so it is not an event; it is counted separately
as a blocked call. Thinking blocks are not visible output and are ignored, but
non-empty ones are counted so hidden text gets noticed.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path

EMIT = "emit:"
CALL = "call:"


def _tool_name(name: str) -> str:
    """`mcp__<server>__<tool>` is how Claude Code names an MCP tool."""
    return name.split("__", 2)[2] if name.count("__") >= 2 and name.startswith("mcp__") else name


TRANSCRIPTS = ("claude-code.txt", "codex.txt")  # what Harbor's agents write


def find_transcript(agent_logs: Path) -> Path | None:
    """The harness transcript in a trial's agent log directory, if any."""
    for name in TRANSCRIPTS:
        if (agent_logs / name).exists():
            return agent_logs / name
    return None


def parse_transcript(path: Path) -> tuple[list[str], dict]:
    """Return (events, meta) for the main conversation thread."""
    lines: list[dict] = []
    unparsed = 0
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            unparsed += 1  # stderr is teed into the same file
            continue
        if isinstance(event, dict):
            lines.append(event)

    codex = any(str(e.get("type", "")).startswith(("thread.", "turn.", "item.")) for e in lines)
    # raw is (event, tool call id) in transcript order; the id is None for emits.
    raw, failed_ids, meta = (_parse_codex if codex else _parse_claude_code)(lines)
    meta["harness"] = "codex" if codex else "claude-code"
    meta["unparsed_lines"] = unparsed
    events = [e for e, tool_id in raw if tool_id is None or tool_id not in failed_ids]
    meta["blocked_calls"] = [
        e for e, tool_id in raw if tool_id is not None and tool_id in failed_ids
    ]
    return events, meta


def _new_meta() -> dict:
    return {
        "assistant_events": 0,
        "thinking_blocks_with_text": 0,
        # Tokens written after a call was issued but before its result arrived,
        # i.e. the model did not wait for the tool before carrying on.
        "unawaited_emits": 0,
        # The run broke for a reason that is not the model's: the API refused
        # or failed a request. Such a run is not scored.
        "api_errors": [],
    }


def _parse_claude_code(lines: list[dict]) -> tuple[list, set, dict]:
    """Claude Code's `--output-format stream-json` log."""
    raw: list[tuple[str, str | None]] = []
    failed_ids: set[str] = set()
    awaiting: set[str] = set()  # calls made whose results have not come back
    meta = _new_meta()
    for event in lines:
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            for key in ("model", "tools", "permissionMode", "claude_code_version"):
                meta[key] = event.get(key)
        elif kind == "result":
            for key in ("subtype", "is_error", "num_turns", "duration_ms"):
                meta[f"result_{key}"] = event.get(key)
            if event.get("api_error_status"):
                meta["api_errors"].append(f"HTTP {event['api_error_status']}")
            meta["total_cost_usd"] = event.get("total_cost_usd")
            meta["models_used"] = sorted((event.get("modelUsage") or {}).keys())
        elif kind == "user" and event.get("parent_tool_use_id") is None:
            content = (event.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if block.get("type") != "tool_result":
                    continue
                awaiting.discard(block.get("tool_use_id"))
                if block.get("is_error"):
                    failed_ids.add(block.get("tool_use_id"))
        elif kind == "assistant" and event.get("parent_tool_use_id") is None:
            message = event.get("message") or {}
            if message.get("model") == "<synthetic>" or event.get("error"):
                # Claude Code speaking, not the model: it reports a failed
                # request as if it were a reply.
                text = " ".join(b.get("text") or "" for b in message.get("content") or [])
                meta["api_errors"].append(text[:300])
                continue
            meta["assistant_events"] += 1
            for block in message.get("content") or []:
                block_type = block.get("type")
                if block_type == "text":
                    tokens = (block.get("text") or "").split()
                    raw += [(EMIT + tok, None) for tok in tokens]
                    if awaiting:
                        meta["unawaited_emits"] += len(tokens)
                elif block_type == "tool_use":
                    raw.append((CALL + _tool_name(str(block.get("name"))), block.get("id")))
                    awaiting.add(block.get("id"))
                elif block_type == "thinking" and (block.get("thinking") or "").strip():
                    meta["thinking_blocks_with_text"] += 1
    return raw, failed_ids, meta


def _parse_codex(lines: list[dict]) -> tuple[list, set, dict]:
    """Codex's `codex exec --json` log: one item per message or tool call.

    Only direct tool calls show up here. A model left in Codex's code mode
    calls tools from inside scripts that this log does not record, so the
    harness config must put the model in direct mode for scores to mean
    anything.
    """
    raw: list[tuple[str, str | None]] = []
    failed_ids: set[str] = set()
    awaiting: set[str] = set()
    meta = _new_meta()
    meta["harness_errors"] = []
    for event in lines:
        kind = event.get("type")
        item = event.get("item") or {}
        item_type = item.get("type")
        if kind == "turn.completed":
            meta["usage"] = event.get("usage")
        elif kind in ("turn.failed", "error"):
            meta["api_errors"].append(json.dumps(event)[:300])
        elif kind == "item.started" and item_type not in ("agent_message", "reasoning"):
            awaiting.add(item.get("id"))
        elif kind == "item.completed":
            if item_type == "agent_message":
                meta["assistant_events"] += 1
                tokens = (item.get("text") or "").split()
                raw += [(EMIT + tok, None) for tok in tokens]
                if awaiting:
                    meta["unawaited_emits"] += len(tokens)
            elif item_type == "reasoning":
                if (item.get("text") or "").strip():
                    meta["thinking_blocks_with_text"] += 1
            elif item_type == "error":
                meta["harness_errors"].append(str(item.get("message"))[:300])
            else:
                meta["assistant_events"] += 1
                # An MCP call is named by its tool; anything else (a shell
                # command, a file change, a web search) by its item type.
                name = item.get("tool") if item_type == "mcp_tool_call" else item_type
                raw.append((CALL + str(name), item.get("id")))
                awaiting.discard(item.get("id"))
                # A refused MCP call never reached the tool. A shell command
                # that exits non-zero still ran, so only MCP failures count.
                if item_type == "mcp_tool_call" and item.get("status") == "failed":
                    failed_ids.add(item.get("id"))
    return raw, failed_ids, meta


def _strip_decoration(events: list[str]) -> list[str]:
    """Drop markdown noise (fences, bullets, bold) but keep every real token."""
    out: list[str] = []
    for event in events:
        if not event.startswith(EMIT):
            out.append(event)
            continue
        token = event[len(EMIT) :].strip("`*_-•,.;:()[]\"'")
        if token:
            out.append(EMIT + token)
    return out


def _common_prefix(a: list[str], b: list[str]) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def score(
    expected_iterations: list[list[str]],
    actual: list[str],
    blocked_calls: int = 0,
    unawaited_emits: int = 0,
) -> tuple[dict, dict]:
    """Return (rewards, details). Rewards are flat and numeric, as Harbor requires."""
    expected = [e for iteration in expected_iterations for e in iteration]
    prefix = _common_prefix(expected, actual)

    # Whole iterations completed correctly before the first divergence.
    iterations_ok, consumed = 0, 0
    for iteration in expected_iterations:
        consumed += len(iteration)
        if consumed > prefix:
            break
        iterations_ok += 1

    def emits(events: list[str]) -> list[str]:
        return [e for e in events if e.startswith(EMIT)]

    def calls(events: list[str]) -> list[str]:
        return [e for e in events if not e.startswith(EMIT)]

    allowed_calls = set(calls(expected))
    rewards = {
        # Headline: visible text plus tool calls that ran are exactly as expected.
        "reward": float(actual == expected),
        # Same, after forgiving markdown decoration around tokens.
        "lenient": float(_strip_decoration(actual) == expected),
        # How far it got before the first mistake.
        "iterations_ok": iterations_ok / max(len(expected_iterations), 1),
        "similarity": difflib.SequenceMatcher(
            None, expected, actual, autojunk=False
        ).ratio(),
        # Splits "wrong content" from "right content, wrong interleaving".
        "emits_match": float(emits(actual) == emits(expected)),
        "calls_match": float(calls(actual) == calls(expected)),
        # Calls to tools the task never mentions. The harness should offer no
        # such tool, so this audits the harness config rather than the model.
        "off_spec_calls": float(sum(c not in allowed_calls for c in calls(actual))),
        # Calls the harness refused.
        "blocked_calls": float(blocked_calls),
        # Tokens written while a call was still waiting for its result.
        "unawaited_emits": float(unawaited_emits),
    }
    details = {
        "expected_len": len(expected),
        "actual_len": len(actual),
        "first_divergence": None
        if actual == expected
        else {
            "index": prefix,
            "iteration": iterations_ok + 1,
            "expected": expected[prefix : prefix + 6],
            "actual": actual[prefix : prefix + 6],
        },
        "actual": actual,
    }
    return rewards, details


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--transcript", type=Path)
    source.add_argument(
        "--agent-logs", type=Path, help="directory to look in for a known transcript"
    )
    parser.add_argument("--expected", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    transcript = args.transcript or find_transcript(args.agent_logs)
    if transcript is None or not transcript.exists():
        print(f"no transcript at {args.transcript or args.agent_logs}", file=sys.stderr)
        return 2
    actual, meta = parse_transcript(transcript)
    if meta["assistant_events"] == 0 or meta["api_errors"]:
        # Nothing from the model at all, or a request the API refused or
        # failed, is a harness failure and not a wrong answer: leave no reward
        # so the trial shows as an error and can be run again.
        reason = meta["api_errors"] or ["transcript has no assistant output"]
        print(f"not scoring: {reason[0]}", file=sys.stderr)
        return 2

    expected_iterations = json.loads(args.expected.read_text())["iterations"]
    rewards, details = score(
        expected_iterations, actual, len(meta["blocked_calls"]), meta["unawaited_emits"]
    )
    details["meta"] = meta

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "details.json").write_text(json.dumps(details, indent=2))
    (args.out / "reward.json").write_text(json.dumps(rewards, indent=2))
    print(json.dumps(rewards, indent=2))
    if details["first_divergence"]:
        print("first divergence:", json.dumps(details["first_divergence"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
