"""Print one row per trial for a Harbor job directory.

    uv run python -m secretarybench.report jobs/<job-name>

By default this shows the rewards Harbor recorded. With --rescore it scores
each saved transcript again with the current scorer, which is how to apply a
scorer change to trials that have already run.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from secretarybench import score

TASKS = Path(__file__).resolve().parent.parent / "tasks"


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _short(event: str) -> str:
    kind, _, value = event.partition(":")
    return value if kind == "emit" else f"<{value}>"


def _rescore(trial: Path, task: str) -> tuple[dict, dict]:
    transcript = score.find_transcript(trial / "agent")
    expected = TASKS / task.split("/")[-1] / "tests" / "expected.json"
    if transcript is None or not expected.exists():
        return {}, {}
    actual, meta = score.parse_transcript(transcript)
    if not meta["assistant_events"] or meta["api_errors"]:
        return {}, {}  # a harness failure, not a scored run
    rewards, details = score.score(
        json.loads(expected.read_text())["iterations"],
        actual,
        len(meta["blocked_calls"]),
        meta["unawaited_emits"],
    )
    details["meta"] = meta
    return rewards, details


def _agent_seconds(result: dict) -> int | None:
    """How long Harbor says the agent ran, for harnesses that don't report it."""
    from datetime import datetime

    phase = result.get("agent_execution") or {}
    try:
        started = datetime.fromisoformat(phase["started_at"])
        finished = datetime.fromisoformat(phase["finished_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return round((finished - started).total_seconds())


def rows(job_dir: Path, rescore: bool = False) -> list[dict]:
    out = []
    for trial in sorted(p for p in job_dir.iterdir() if (p / "config.json").exists()):
        result = _load(trial / "result.json")
        task = result.get("task_name") or trial.name.split("__")[0]
        if rescore:
            rewards, details = _rescore(trial, task)
        else:
            rewards = _load(trial / "verifier" / "reward.json")
            details = _load(trial / "verifier" / "details.json")
        meta = details.get("meta", {})
        divergence = details.get("first_divergence")
        if not rewards:
            error = (result.get("exception_info") or {}).get("exception_type")
            note = f"NO SCORE ({error or 'still running or no verifier output'})"
        elif divergence:
            note = "iteration {}: expected {} got {}".format(
                divergence["iteration"],
                " ".join(map(_short, divergence["expected"][:4])) or "(end)",
                " ".join(map(_short, divergence["actual"][:4])) or "(end)",
            )
        else:
            note = ""
        out.append(
            {
                "task": task,
                "reward": rewards.get("reward"),
                "lenient": rewards.get("lenient"),
                "iters_ok": rewards.get("iterations_ok"),
                "emits": rewards.get("emits_match"),
                "calls": rewards.get("calls_match"),
                "off_spec": rewards.get("off_spec_calls"),
                "blocked": rewards.get("blocked_calls"),
                "unawaited": rewards.get("unawaited_emits"),
                "turns": meta.get("result_num_turns"),
                "secs": round(meta["result_duration_ms"] / 1000)
                if meta.get("result_duration_ms")
                else _agent_seconds(result),
                "cost_usd": meta.get("total_cost_usd"),
                "note": note,
            }
        )
    return out


def _cell(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))
    return str(value)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--rescore", action="store_true", help="score saved transcripts with the current scorer"
    )
    args = parser.parse_args()

    table = rows(args.job_dir, rescore=args.rescore)
    if args.json:
        print(json.dumps(table, indent=2))
        return
    if not table:
        print("no trials found")
        return
    columns = list(table[0])
    cells = [[_cell(row[c]) for c in columns] for row in table]
    widths = [max(len(c), *(len(r[i]) for r in cells)) for i, c in enumerate(columns)]
    for line in [columns, *cells]:
        print("  ".join(v.ljust(w) for v, w in zip(line, widths)).rstrip())
    scored = [r for r in table if r["reward"] is not None]
    if scored:
        total = sum(r["cost_usd"] or 0 for r in scored)
        passed = sum(r["reward"] == 1 for r in scored)
        print(f"\n{passed}/{len(scored)} exact, {len(table) - len(scored)} unscored, ${total:.2f}")


if __name__ == "__main__":
    main()
