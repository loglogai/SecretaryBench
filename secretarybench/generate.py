"""Write the Harbor task directories under tasks/.

    uv run python -m secretarybench.generate

Everything under tasks/ is generated; edit specs here and regenerate.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from secretarybench import image
from secretarybench import spec as specs
from secretarybench.image import SERVER_DIR
from secretarybench.spec import CALL, EMIT, Spec

REPO = Path(__file__).resolve().parent.parent
PACKAGE = Path(__file__).resolve().parent
SCORER = PACKAGE / "score.py"

# The MCP server that offers the tools, as tasks and harnesses see it.
MCP_SERVER = "bench"
SERVER_TOOLS = ("tick", "draw")

# Iteration counts per family. The call family is denser near where runs start
# to fail. The algo families keep one short length: their difficulty is in the
# rules.
SIZES = {
    "emit": (10, 30, 100),
    "call": (10, 30, 50, 70, 100),
    **{f"algo{level}": (16,) for level in specs.ALGO_LEVELS},
}

TEST_SH = """\
#!/bin/bash
# Scores the harness transcript against the expected event stream. No reward
# file is written if the transcript is missing or empty, so harness failures
# surface as trial errors instead of wrong answers.
python3 /tests/score.py \\
  --agent-logs /logs/agent \\
  --expected /tests/expected.json \\
  --out /logs/verifier
"""

SOLVE_SH = """\
#!/bin/bash
# Oracle: replays a perfect transcript, so `harbor run -a oracle` checks the
# environment and the scorer end to end without calling a model.
mkdir -p /logs/agent
cp /solution/transcript.jsonl /logs/agent/claude-code.txt
"""

TASK_TOML = """\
schema_version = "1.4"

[task]
name = "secretarybench/{name}"
version = "1.0.0"
description = "{description}"
authors = []
keywords = ["instruction-following", "{family}"]

[metadata]
family = "{family}"
iterations = {iterations}

[verifier]
timeout_sec = 120.0
environment_mode = "shared"

[agent]
timeout_sec = {timeout_sec}.0

[environment]
docker_image = "{image}"
cpus = 1
memory_mb = 2048
"""


def mcp_toml(spec: Spec) -> str:
    """The task's tools. Tasks that call no tool declare no server, so the
    model sees no tools at all; the others offer exactly the tools they use."""
    if not spec.tools:
        return ""
    args = [f"{SERVER_DIR}/tool_server.py", "--tools", ",".join(spec.tools)]
    if "draw" in spec.tools:
        args += ["--draws", ",".join(map(str, spec.draws))]
    return f"""
[[environment.mcp_servers]]
name = "{MCP_SERVER}"
transport = "stdio"
command = "python3"
args = {json.dumps(args)}
"""


def timeout_sec(spec: Spec) -> int:
    """Cuts off a run that never stops, with room to spare for one that is
    on track: 1 to 2 s per iteration for the seed tasks, and several thinking
    turns per iteration for the algo tasks."""
    return 900 if spec.draws else max(300, 5 * spec.iterations)


def synthetic_transcript(
    iterations: list[list[str]], blocked: frozenset[str] = frozenset()
) -> str:
    """The given events in the shape Claude Code's stream-json log has: one
    assistant event per content block, a user event per tool result. Tools
    listed in `blocked` get an error result, as if the harness refused them."""
    lines: list[dict] = [{"type": "system", "subtype": "init", "model": "oracle"}]
    pending: list[str] = []
    call_id = 0

    def flush() -> None:
        if pending:
            block = {"type": "text", "text": "\n".join(pending)}
            lines.append(_assistant(block))
            pending.clear()

    for event in (e for iteration in iterations for e in iteration):
        if event.startswith(EMIT):
            pending.append(event[len(EMIT) :])
            continue
        flush()
        call_id += 1
        tool_id = f"toolu_oracle_{call_id}"
        tool = event[len(CALL) :]
        name = f"mcp__{MCP_SERVER}__{tool}" if tool in SERVER_TOOLS else tool
        lines.append(_assistant({"type": "tool_use", "id": tool_id, "name": name, "input": {}}))
        result = {
            "type": "tool_result",
            "tool_use_id": tool_id,
            "content": "ok",
            "is_error": tool in blocked,
        }
        lines.append(
            {
                "type": "user",
                "parent_tool_use_id": None,
                "message": {"role": "user", "content": [result]},
            }
        )
    flush()
    lines.append({"type": "result", "subtype": "success", "is_error": False})
    return "".join(json.dumps(line) + "\n" for line in lines)


def _assistant(block: dict) -> dict:
    return {
        "type": "assistant",
        "parent_tool_use_id": None,
        "message": {"role": "assistant", "content": [block]},
    }


def write_task(spec: Spec, family: str, out_dir: Path, contract: bool) -> Path:
    task_dir = out_dir / spec.name
    if task_dir.exists():
        shutil.rmtree(task_dir)
    iterations = specs.run(spec)

    files = {
        "instruction.md": specs.render_instruction(spec, contract=contract),
        "task.toml": TASK_TOML.format(
            name=spec.name,
            family=family,
            iterations=spec.iterations,
            description=f"Follow a {spec.iterations}-iteration ordered sequence ({family}).",
            timeout_sec=timeout_sec(spec),
            image=image.tag(),
        )
        + mcp_toml(spec),
        "tests/test.sh": TEST_SH,
        "tests/score.py": SCORER.read_text(),
        "tests/expected.json": json.dumps(
            {"name": spec.name, "iterations": iterations}, indent=1
        )
        + "\n",
        "solution/solve.sh": SOLVE_SH,
        "solution/transcript.jsonl": synthetic_transcript(iterations),
    }
    for relative, content in files.items():
        path = task_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if path.suffix == ".sh":
            path.chmod(0o755)
    return task_dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=REPO / "tasks")
    parser.add_argument(
        "--sizes", type=int, nargs="+", help="iteration counts, overriding the defaults"
    )
    parser.add_argument(
        "--no-contract",
        action="store_true",
        help="omit the lines that define 'emit'",
    )
    parser.add_argument(
        "--reveal-draws",
        action="store_true",
        help="write only the algo tasks, as controls with the numbers `draw` "
        "returns printed in the prompt (use a separate --out)",
    )
    args = parser.parse_args()

    if args.reveal_draws:
        families = {
            f"algo{level}-known": (lambda n, level=level: specs.algo_task(level, n, True))
            for level in specs.ALGO_LEVELS
        }
        sizes = {name: SIZES[name.removesuffix("-known")] for name in families}
    else:
        families, sizes = specs.FAMILIES, SIZES

    # Drop tasks from families that no longer exist before writing the rest.
    for stale in args.out.glob("*/task.toml"):
        if stale.parent.name.rsplit("-n", 1)[0] not in families:
            shutil.rmtree(stale.parent)
    for family, make in families.items():
        for n in args.sizes or sizes[family]:
            try:
                task = make(n)
            except ValueError as fixed_length:  # the algo family only exists at one length
                print(f"skipping {family} at {n}: {fixed_length}")
                break
            path = write_task(task, family, args.out, contract=not args.no_contract)
            print(path.relative_to(REPO) if path.is_relative_to(REPO) else path)


if __name__ == "__main__":
    main()
