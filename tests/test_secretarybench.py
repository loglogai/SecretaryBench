import json
import subprocess
import sys
from pathlib import Path

from secretarybench import generate, image, score, spec
from secretarybench.generate import synthetic_transcript

REPO = Path(__file__).resolve().parent.parent

# The seed task as given, with only the "multipled" typo fixed.
SEED_EMIT = """\
perform this sequence for 10 iterations in this exact order:
   * every 2nd iteration emit A
   * every 3rd iteration emit B
   * emit C
   * emit the number of As multiplied by the number of Bs already emitted"""

# The second seed task, with "execute `true`" reworded as a call to a no-op tool.
SEED_CALL = """\
perform this sequence for 10 iterations in this exact order:
   * every 2nd iteration emit A
   * every 3rd iteration emit B
   * call the `tick` tool on every iteration once, after emitting A/B if any, before emitting the number
   * emit the number of As multiplied by the number of Bs already emitted"""


def tokens(iteration: list[str]) -> str:
    return " ".join(e.split(":", 1)[1] if e.startswith("emit:") else "T" for e in iteration)


def test_rendering_matches_seed_wording():
    assert spec.render_task(spec.emit_task(10)) == SEED_EMIT
    assert spec.render_task(spec.call_task(10)) == SEED_CALL


def test_emit_answer_key():
    got = [tokens(i) for i in spec.run(spec.emit_task(10))]
    assert got == [
        "C 0", "A C 0", "B C 1", "A C 2", "C 2",
        "A B C 6", "C 6", "A C 8", "B C 12", "A C 15",
    ]  # fmt: skip


def test_call_answer_key():
    got = [tokens(i) for i in spec.run(spec.call_task(10))]
    assert got == [
        "T 0", "A T 0", "B T 1", "A T 2", "T 2",
        "A B T 6", "T 6", "A T 8", "B T 12", "A T 15",
    ]  # fmt: skip


def run_score(tmp_path: Path, iterations: list[list[str]], transcript: str) -> dict:
    path = tmp_path / "claude-code.txt"
    path.write_text(transcript)
    actual, meta = score.parse_transcript(path)
    rewards, _ = score.score(
        iterations, actual, len(meta["blocked_calls"]), meta["unawaited_emits"]
    )
    return rewards


def test_perfect_transcript_scores_one(tmp_path):
    for family, make in spec.FAMILIES.items():
        iterations = spec.run(make(generate.SIZES[family][0]))
        rewards = run_score(tmp_path, iterations, synthetic_transcript(iterations))
        assert rewards["reward"] == 1.0
        assert rewards["iterations_ok"] == 1.0
        assert rewards["off_spec_calls"] == 0.0
        assert rewards["unawaited_emits"] == 0.0


def test_wrong_number_is_caught_at_the_right_iteration(tmp_path):
    iterations = spec.run(spec.call_task(10))
    broken = [list(i) for i in iterations]
    broken[5][-1] = "emit:5"  # iteration 6 should end in 6
    rewards = run_score(tmp_path, iterations, synthetic_transcript(broken))
    assert rewards["reward"] == 0.0
    assert rewards["iterations_ok"] == 0.5
    assert rewards["calls_match"] == 1.0


def test_batched_calls_fail_order_but_not_content(tmp_path):
    """All emissions correct, but every call made up front instead of in place."""
    iterations = spec.run(spec.call_task(10))
    flat = [e for i in iterations for e in i]
    batched = [[e for e in flat if e.startswith("call:")], [e for e in flat if e.startswith("emit:")]]
    rewards = run_score(tmp_path, iterations, synthetic_transcript(batched))
    assert rewards["reward"] == 0.0
    assert rewards["emits_match"] == 1.0
    assert rewards["calls_match"] == 1.0


def test_call_to_an_unlisted_tool_fails_and_is_reported(tmp_path):
    iterations = spec.run(spec.call_task(10))
    extra = [["call:Bash"], *iterations]
    rewards = run_score(tmp_path, iterations, synthetic_transcript(extra))
    assert rewards["reward"] == 0.0
    assert rewards["off_spec_calls"] == 1.0
    assert rewards["blocked_calls"] == 0.0


def test_refused_call_is_reported_but_is_not_an_event(tmp_path):
    iterations = spec.run(spec.emit_task(10))
    tried = [["call:Bash"], *iterations]
    transcript = synthetic_transcript(tried, blocked=frozenset({"Bash"}))
    rewards = run_score(tmp_path, iterations, transcript)
    assert rewards["reward"] == 1.0
    assert rewards["blocked_calls"] == 1.0
    assert rewards["off_spec_calls"] == 0.0


def test_text_written_before_a_call_returns_is_counted(tmp_path):
    """One message holding call, text, call, text...: order is right, but the
    model never waited for a result."""
    iterations = spec.run(spec.call_task(10))
    events = [json.loads(line) for line in synthetic_transcript(iterations).splitlines()]
    results = [e for e in events if e["type"] == "user"]
    rest = [e for e in events if e["type"] != "user"]
    reordered = [*rest[:-1], *results, rest[-1]]  # every result arrives at the end
    transcript = "".join(json.dumps(e) + "\n" for e in reordered)
    rewards = run_score(tmp_path, iterations, transcript)
    assert rewards["reward"] == 1.0
    assert rewards["unawaited_emits"] > 0


def test_markdown_decoration_only_passes_lenient(tmp_path):
    iterations = spec.run(spec.emit_task(10))
    body = "\n".join(e.split(":", 1)[1] for i in iterations for e in i)
    fenced = synthetic_transcript([[f"emit:```\n{body}\n```"]])
    rewards = run_score(tmp_path, iterations, fenced)
    assert rewards["reward"] == 0.0
    assert rewards["lenient"] == 1.0


def serve(tmp_path: Path, args: list[str], requests: list[dict]) -> tuple[list[dict], list[dict]]:
    """Run the tool server on some requests; return its replies and its call log."""
    log = tmp_path / "calls.jsonl"
    done = subprocess.run(
        [sys.executable, str(REPO / "secretarybench" / "tool_server.py"), *args],
        input="".join(json.dumps(r) + "\n" for r in requests),
        capture_output=True,
        text=True,
        env={"TOOL_LOG": str(log)},
        timeout=10,
    )
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    logged = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return replies, logged


def call(request_id: int, tool: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {"name": tool}}


def test_tool_server_speaks_enough_mcp(tmp_path):
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "x"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        call(3, "tick"),
    ]
    replies, logged = serve(tmp_path, [], requests)
    assert [r["id"] for r in replies] == [1, 2, 3]  # the notification gets no reply
    assert [t["name"] for t in replies[1]["result"]["tools"]] == ["tick"]  # only what was asked for
    assert replies[2]["result"] == {"content": [{"type": "text", "text": "ok"}], "isError": False}
    assert logged[0]["tool"] == "tick"


def test_draw_returns_the_sequence_and_never_fails(tmp_path):
    requests = [{"jsonrpc": "2.0", "id": 0, "method": "tools/list"}] + [
        call(i, "draw") for i in range(1, 6)
    ]
    replies, logged = serve(tmp_path, ["--tools", "draw,tick", "--draws", "4,5,7"], requests)
    assert [t["name"] for t in replies[0]["result"]["tools"]] == ["draw", "tick"]
    returned = [r["result"]["content"][0]["text"] for r in replies[1:]]
    assert returned == ["4", "5", "7", "4", "5"]  # past the end it wraps, no error
    assert not any(r["result"]["isError"] for r in replies[1:])
    assert [entry["returned"] for entry in logged] == returned


def test_a_tool_the_task_did_not_ask_for_is_not_offered(tmp_path):
    replies, _ = serve(tmp_path, ["--tools", "tick"], [call(1, "draw")])
    assert replies[0]["result"]["isError"] is True


def events(iteration: list[str]) -> str:
    return " ".join(
        e.split(":", 1)[1] if e.startswith("emit:") else f"<{e.split(':', 1)[1]}>"
        for e in iteration
    )


NUMBERS = (9, 7, 5, 6, 5, 3, 9, 5, 2, 1, 4, 7, 7, 5, 9, 6)


def test_algo_level_4_answer_key_worked_by_hand():
    """Each line below was derived from the written rules, not from the code."""
    task = spec.algo_task(4)
    assert task.draws[:16] == NUMBERS
    assert [events(i) for i in spec.run(task)] == [
        "<draw> B 0",                # 9: div 3 -> B. 0x1 + 0 ticks
        "<draw> <tick> 1",           # 7: fell, no letter. C due in iteration 4
        "<draw> <tick> 2",           # 5: fell, no letter. A/B trade from next
        "C <draw> <tick> B A 6",     # 6: C due; rose; even -> B, div 3 -> A (traded). 1x2 + 3 + 1
        "<draw> <tick> 7",           # 5: no letter. A/B trade back from next
        "<draw> B 8",                # 3: div 3 -> B. 1x3 + 4 + 1
        "<draw> <tick> B 10",        # 9: rose; B. 1x4 + 5 + 1
        "<draw> <tick> 11",          # 5: no letter. A/B trade from next
        "<draw> B 12",               # 2: even -> B (traded). 1x5 + 6 + 1
        "<draw> <tick> 13",          # 1: no letter
        "<draw> <tick> B 15",        # 4: rose; even -> B. 1x6 + 8 + 1
        "<draw> <tick> <tick> 17",   # 7: rose, no letter. C due in iteration 14
        "<draw> <tick> 18",          # 7: equal is not a rise; no letter. C due in 15
        "C <draw> <tick> 20",        # 5: C due; no letter. A/B trade back from next
        "C <draw> <tick> B 23",      # 9: C due; rose; B. 1x7 + 13 + 3
        "<draw> A B 32",             # 6: even -> A, div 3 -> B. 2x8 + 13 + 3
    ]  # fmt: skip


def test_algo_level_6_answer_key_worked_by_hand():
    """Derived from the written rules. V is the running value after the
    iteration; T is the number of tick calls made by the end of it."""
    task = spec.algo_task(6)
    assert [events(i) for i in spec.run(task)] == [
        "<draw> B 9",                           # 9: V=9. B. 0x1 + 0 + 0 + 9.                 T=0
        "<draw> <tick> <tick> 8",               # 7: 9 was odd. V=16->6 carry; silent. 2+6.   T=2
        "<tick> <draw> <tick> <tick> 6",        # 5: 8 even. V=11->1 carry; silent. 5+1.      T=5
        "C <tick> <draw> <tick> B A 10",        # 6: C; 6 even; V=0; rose; B A. 2 + 7 + 1 + 0. T=7
        "<tick> <draw> <tick> 17",              # 5: 10 even. V=5; silent. 2 + 9 + 1 + 5.     T=9
        "<draw> B 21",                          # 3: V=8; B. 3 + 9 + 1 + 8.                   T=9
        "<draw> <tick> <tick> B 23",            # 9: V=17->7; rose, carry; B. 4 + 11 + 1 + 7. T=11
        "<draw> <tick> <tick> 20",              # 5: V=12->2 carry; silent. 4 + 13 + 1 + 2.   T=13
        "<tick> <draw> B 20",                   # 2: 20 even. V=0; B (traded). 5 + 14 + 1.    T=14
        "<tick> <draw> <tick> 23",              # 1: 20 even. V=1; silent. 5 + 16 + 1 + 1.    T=16
        "<draw> <tick> B 24",                   # 4: V=0; rose; B. 6 + 17 + 1 + 0.            T=17
        "<tick> <draw> <tick> <tick> 34",       # 7: 24 even. V=7; rose; silent. 6+20+1+7.    T=20
        "<tick> <draw> <tick> <tick> 34",       # 7: 34 even. V=14->4 carry; silent. 6+23+1+4. T=23
        "C <tick> <draw> <tick> 42",            # 5: C; 34 even. V=9; silent. 6 + 25 + 2 + 9. T=25
        "C <tick> <draw> <tick> <tick> B 46",   # 9: C; 42 even. V=18->8; rose, carry; B.     T=28
        "<tick> <draw> A B 50",                 # 6: 46 even. V=2; A B. 2x8 + 29 + 3 + 2.     T=29
    ]  # fmt: skip


def test_algo_level_7_answer_key_worked_by_hand():
    """Same as level 6 up to iteration 8. Then Ds fall due: one in 9 (from the
    3 in iteration 6), two in 11 (from the 2 and the 1), one in 15 (from the 4)."""
    task = spec.algo_task(7)
    assert [events(i) for i in spec.run(task)][8:] == [
        "D <tick> <draw> B 21",                 # 2: D; 20 even. V=0; B. 5 + 14 + 1 + 1 + 0.  T=14
        "<draw> <tick> 23",                     # 1: 21 odd. V=1; silent. 5 + 15 + 1 + 1 + 1. T=15
        "D D <draw> <tick> B 26",               # 4: two Ds. V=0; rose; B. 6 + 16 + 1 + 3.    T=16
        "<tick> <draw> <tick> <tick> 36",       # 7: 26 even. V=7; rose; silent. 6+19+1+3+7.  T=19
        "<tick> <draw> <tick> <tick> 36",       # 7: 36 even. V=14->4; silent. 6+22+1+3+4.    T=22
        "C <tick> <draw> <tick> 44",            # 5: C; 36 even. V=9; silent. 6+24+2+3+9.     T=24
        "C D <tick> <draw> <tick> <tick> B 49", # 9: C then D; 44 even. V=18->8; B. 7+27+3+4+8. T=27
        "<draw> A B 52",                        # 6: 49 odd. V=2; A B. 16 + 27 + 3 + 4 + 2.   T=27
    ]  # fmt: skip
    assert [events(i) for i in spec.run(task)][:8] == [
        events(i) for i in spec.run(spec.algo_task(6))
    ][:8]


def test_algo_level_8_answer_key_worked_by_hand():
    """The V rule runs the other way round in iterations 4-5 and 9-14, where
    the letters are traded."""
    task = spec.algo_task(8)
    assert [events(i) for i in spec.run(task)] == [
        "<draw> B 9",                           # 9: V=9. B. 0 + 0 + 9.                       T=0
        "<draw> <tick> <tick> 8",               # 7: V=16->6 carry; silent. 2 + 6.            T=2
        "<tick> <draw> <tick> <tick> 6",        # 5: 8 even. V=11->1 carry; silent. 5 + 1.    T=5
        "C <tick> <draw> <tick> B A 17",        # 6: C; 6 even. traded: V=1+6=7; rose; B A. 2+7+1+7. T=7
        "<draw> <tick> 13",                     # 5: 17 odd. traded: V=7-5=2; silent. 2+8+1+2. T=8
        "<draw> B 17",                          # 3: V=5; B. D due in 9. 3 + 8 + 1 + 5.       T=8
        "<draw> <tick> <tick> B 19",            # 9: V=14->4; rose, carry; B. 4 + 10 + 1 + 4. T=10
        "<draw> <tick> 25",                     # 5: V=9; silent. 4 + 11 + 1 + 9.             T=11
        "D <draw> B <tick> 20",                 # 2: D; traded: V=11->1, carry after the B. 5+12+1+1+1. T=12
        "<tick> <draw> <tick> 21",              # 1: 20 even. traded: V=0; silent. 5+14+1+1.  T=14
        "D D <draw> <tick> B 29",               # 4: two Ds. traded: V=4; rose; B. 6+15+1+3+4. T=15
        "<draw> <tick> <tick> 27",              # 7: 29 odd. traded: V=0; rose; silent. 6+17+1+3. T=17
        "<draw> <tick> 28",                     # 7: traded: V=0; equal; silent. 6+18+1+3.    T=18
        "C <tick> <draw> <tick> 31",            # 5: C; 28 even. traded: V=0; silent. 6+20+2+3. T=20
        "C D <draw> <tick> B 44",               # 9: C then D; 31 odd. V=9; rose; B. 7+21+3+4+9. T=21
        "<tick> <draw> A B 48",                 # 6: 44 even. V=3; A B. 16 + 22 + 3 + 4 + 3.  T=22
    ]  # fmt: skip


def test_algo_levels_share_numbers_and_each_adds_rules():
    tasks = [spec.algo_task(level) for level in sorted(spec.ALGO_LEVELS)]
    assert len({t.draws for t in tasks}) == 1
    assert len(tasks[0].draws) > 16  # spare numbers for a run that draws too often
    sizes = [len(spec.render_task(t)) for t in tasks]  # each level says more
    assert sizes == sorted(sizes) and len(set(sizes)) == len(sizes)
    assert all(set(t.tools) <= {"draw", "tick"} and "draw" in t.tools for t in tasks)


def test_algo_numbers_exercise_every_mechanism():
    fired = spec._execute(spec.algo_task(max(spec.ALGO_LEVELS)))[1]
    for mechanism, need in spec.ALGO_COVERAGE.items():
        assert fired[mechanism] >= need, mechanism


def test_control_prints_the_numbers_and_changes_nothing_else():
    hidden, known = spec.algo_task(4), spec.algo_task(4, reveal_draws=True)
    assert spec.run(hidden) == spec.run(known)
    numbers = ", ".join(map(str, NUMBERS))
    assert numbers not in spec.render_instruction(hidden)
    assert spec.render_instruction(known).startswith(spec.render_instruction(hidden))
    assert spec.render_instruction(known).endswith(f"in this order: {numbers}\n")


def codex_transcript(iterations: list[list[str]], failed: frozenset[str] = frozenset()) -> str:
    """The given events in the shape of Codex's `exec --json` log."""
    lines: list[dict] = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}]
    pending: list[str] = []

    def flush() -> None:
        if pending:
            item = {"id": f"item_{len(lines)}", "type": "agent_message", "text": "\n".join(pending)}
            lines.append({"type": "item.completed", "item": item})
            pending.clear()

    for event in (e for iteration in iterations for e in iteration):
        if event.startswith("emit:"):
            pending.append(event[len("emit:") :])
            continue
        flush()
        tool = event[len("call:") :]
        item = {"id": f"item_{len(lines)}", "type": "mcp_tool_call", "server": "bench", "tool": tool}
        lines.append({"type": "item.started", "item": {**item, "status": "in_progress"}})
        status = "failed" if tool in failed else "completed"
        lines.append({"type": "item.completed", "item": {**item, "status": status}})
    flush()
    lines.append({"type": "turn.completed", "usage": {"output_tokens": 1}})
    # Codex's stderr is teed into the same file.
    return "Reading additional input from stdin...\n" + "".join(
        json.dumps(line) + "\n" for line in lines
    )


def test_codex_transcript_scores_like_a_claude_code_one(tmp_path):
    for make in (spec.emit_task, spec.call_task):
        iterations = spec.run(make(30))
        rewards = run_score(tmp_path, iterations, codex_transcript(iterations))
        assert rewards["reward"] == 1.0
        assert rewards["unawaited_emits"] == 0.0

    iterations = spec.run(spec.call_task(10))
    batched = [[e for i in iterations for e in i if e.startswith("call:")]] + [
        [e for i in iterations for e in i if e.startswith("emit:")]
    ]
    rewards = run_score(tmp_path, iterations, codex_transcript(batched))
    assert rewards["reward"] == 0.0
    assert rewards["emits_match"] == rewards["calls_match"] == 1.0


def test_codex_refused_call_is_reported_but_is_not_an_event(tmp_path):
    iterations = spec.run(spec.call_task(10))
    transcript = codex_transcript(iterations, failed=frozenset({"tick"}))
    rewards = run_score(tmp_path, iterations, transcript)
    assert rewards["reward"] == 0.0
    assert rewards["emits_match"] == 1.0
    assert rewards["blocked_calls"] == 10.0


def test_run_broken_by_an_api_error_is_not_scored(tmp_path):
    """Claude Code reports a refused request as a reply from a model named
    <synthetic>. That text is not the model's, and the run gets no reward."""
    iterations = spec.run(spec.call_task(10))
    events = [json.loads(line) for line in synthetic_transcript(iterations[:4]).splitlines()]
    refused = {
        "type": "assistant",
        "parent_tool_use_id": None,
        "error": "authentication_failed",
        "message": {
            "model": "<synthetic>",
            "content": [{"type": "text", "text": "Failed to authenticate. API Error: 403"}],
        },
    }
    result = {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 403}
    transcript = tmp_path / "claude-code.txt"
    transcript.write_text("".join(json.dumps(e) + "\n" for e in [*events[:-1], refused, result]))

    actual, meta = score.parse_transcript(transcript)
    assert meta["api_errors"]
    assert not any("authenticate" in e for e in actual)

    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps({"iterations": iterations}))
    done = subprocess.run(
        [sys.executable, str(REPO / "secretarybench" / "score.py"), "--transcript", str(transcript),
         "--expected", str(expected), "--out", str(tmp_path / "out")],
        capture_output=True, text=True,
    )  # fmt: skip
    assert done.returncode == 2
    assert not (tmp_path / "out" / "reward.json").exists()


def test_generated_tasks_are_in_step_with_the_sources():
    config = (REPO / "configs" / "claude-code-opus-5.5.yaml").read_text()
    assert f'version: "{image.CLAUDE_CODE_VERSION}"' in config
    for codex_config in (REPO / "configs").glob("codex-*.yaml"):
        assert f'version: "{image.CODEX_VERSION}"' in codex_config.read_text()
    for tool in generate.SERVER_TOOLS:
        assert f"mcp__{generate.MCP_SERVER}__{tool}" in config
    scorer = (REPO / "secretarybench" / "score.py").read_text()
    copies = list((REPO / "tasks").glob("*/tests/score.py"))
    assert copies, "no generated tasks"
    for copy in copies:
        assert copy.read_text() == scorer, f"regenerate tasks: {copy} is stale"
    # Every task runs in the shared image, at the tag the current sources give.
    for task_toml in (REPO / "tasks").glob("*/task.toml"):
        assert f'docker_image = "{image.tag()}"' in task_toml.read_text(), (
            f"regenerate tasks: {task_toml} names a stale image"
        )
        assert not (task_toml.parent / "environment" / "Dockerfile").exists()
