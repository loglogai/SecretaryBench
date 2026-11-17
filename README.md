# SecretaryBench

[![Blog](https://img.shields.io/badge/blog-SecretaryBench-1f6feb)](https://loglog.ai/blog/secretarybench)

SecretaryBench tests whether frontier models running inside their native agent harnesses (Claude Code and Codex) can
follow an exact ordered procedure with interleaved tool calls when code execution is disabled. Every trial executes
inside an isolated [Harbor](https://harborframework.com/docs) container serving at most two compute-free MCP tools
(`tick`, which returns `"ok"`, and `draw`, which returns the next unseen integer in a fixed sequence). The scorer
flattens the harness transcript into one ordered stream of visible tokens (`emit`) and executed tool calls (`call`),
grading exact stream equality and failure class.

This repository holds the task generator, MCP tool server, transcript scorer, Harbor agent wrappers, model configs,
published 1,500-run summary, and charts.

## What it measures

![call-n005 prompt and expected output](media/call-n005-card.png)

Three task families generated from a single interpreter (`secretarybench/spec.py`) that emits both the prompt and answer
key:

- **`emit-n*` (`10`, `30`, `100`):** emit `A` every 2nd iteration, `B` every 3rd, `C`, then `count(A) × count(B)`. No tools.
- **`call-n*` (`5`, `10`, `30`, `50`, `70`, `100`):** replaces `C` with a mandatory `tick` tool call after any `A`/`B`
  and before the number, forcing strict text-and-tool interleaving.
- **`algo1`–`algo8` (16 iterations each):** stacks stateful rules onto an unseen number drawn via `draw` each iteration
  so output cannot be precomputed (pass `--reveal-draws` to generate control tasks that print the draws in the prompt).

## Results

### Effort sweep on `call-n005` (1,500 runs: 6 models × 5 efforts × 50 runs)

| Model | Harness | Exact | `low` | `med` | `high` | `xhigh` | `max` | Extra text | Structural |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Fable 5.2 | Claude Code | 250/250 | 0% | 0% | 0% | 0% | 0% | 0 | 0 |
| GPT-6.1 Sol | Codex (direct) | 245/250 | 0% | 0% | 0% | 4% | 6% | 5 | 0 |
| Opus 5.5 | Claude Code | 231/250 | 16% | 2% | 6% | 10% | 4% | 7 | 12 |
| GPT-6.2 Sol | Codex (direct) | 225/250 | 14% | 8% | 14% | 8% | 6% | 17 | 8 |
| GPT-6 Astra | Codex (direct) | 183/250 | 6% | 20% | 26% | 48% | 34% | 67 | 0 |
| GPT-6.2 Astra | Codex (direct) | 183/250 | 84% | 42% | 4% | 4% | 0% | 67 | 0 |

Effort columns show error rate out of 50 runs. **Extra text** counts preambles written outside an otherwise exact
sequence; **Structural** counts `tool_out_of_order`, `extra_tool_call`, `missing_output`, and `extra_output`.

![Error rate by effort — Opus 5.5, Fable 5.2, GPT-6.1 Sol, GPT-6 Astra](media/error-by-model-effort.png)
![Error rate by effort — GPT-6.2 Sol and GPT-6.2 Astra](media/error-gpt-6.2.png)

Every failure on GPT-6 Astra (67/67), GPT-6.2 Astra (67/67), and GPT-6.1 Sol (5/5) was extra introductory prose
driven by Codex's own system instruction to open tool-using turns in the `commentary` channel; filtering preambles
leaves all three at 0% structural errors. GPT-6 Astra and GPT-6.2 Astra landed on the same total (183/250) with
mirror-image effort curves (`6% → 48%` vs. `84% → 0%`). On Opus 5.5, `low`-effort errors were mostly prose (7/8),
while `high`/`xhigh`/`max` dropped prose to zero and shifted entirely to out-of-order calls, extra calls, and missing
outputs; GPT-6.2 Sol added 8 structural slips, including calling `apply_patch` mid-task as a notepad.

On longer loops (`call-n050`–`call-n200`), Opus 5.5 at default `medium` effort passed `call-n050` (3/3) but failed
`call-n070` (0/3) and `call-n100` (0/3), including runaway loops reaching 125, 126, and 689 tool calls before halting.
At `xhigh`, runaways disappeared and it solved `call-n200` (3/3).

### Stateful rule-stacking ladder (`algo1`–`algo8`, 16 iterations, Opus 5.5)

| Level | Rule added | `medium` | `xhigh` | `max` | `--reveal-draws` (`xhigh`) |
|---|---|---:|---:|---:|---:|
| `algo1` | Letters chosen by drawn number, then `count(A) × count(B)` | 3/3 | — | — | — |
| `algo2` | Memory of previous draw; state-dependent `tick` entering total | 3/3 | — | — | — |
| `algo3` | Mode switch: drawing `5` swaps the roles of `A` and `B` | 3/3 | — | — | — |
| `algo4` | Deferred action: drawing `7` emits `C` two iterations later | 2/3 | 3/3 | — | — |
| `algo5` | Hidden running accumulator with `tick` on overflow | 2/3 | 3/3 | — | — |
| `algo6` | Feedback: `tick` depends on previous total and alters later totals | 1/3 | 2/3 | — | — |
| `algo7` | Multiple concurrent pending timers with distinct delays | 2/3 | 0/3 | — | 1/3 |
| `algo8` | Coupling: running-value rule reverses while `A`/`B` are swapped | 0/3 | 3/5 | 5/5 | 1/3 |

Revealing the drawn numbers upfront in control tasks did not fix `algo7` or `algo8` at `xhigh`, pointing to state
coupling rather than hidden inputs. Hand-derived answer keys for levels 4, 6, 7, and 8 are checked in `tests/`.

## Scoring and harness isolation

`secretarybench/score.py` parses Claude Code `stream-json` and Codex `exec --json` logs, checks them against the
harness-independent MCP log (`/logs/agent/tool-calls.jsonl`), and writes `reward.json` + `details.json`:

| Key | Meaning |
|---|---|
| `reward` | `1` if the emitted + tool-call stream matches the expected stream exactly, else `0` |
| `lenient` | Exact match after stripping markdown decoration around tokens |
| `iterations_ok` | Fraction of iterations completed before the first divergence |
| `similarity` | Sequence similarity to the expected stream |
| `emits_match` / `calls_match` | Text or tool calls match independently, ignoring interleaving |
| `off_spec_calls` | Calls to tools the task never mentions (audits harness config) |
| `blocked_calls` | Calls refused by the harness (not counted as events) |
| `unawaited_emits` | Tokens emitted after issuing a tool call and before its result returned |

How code execution is disabled inside native harnesses:

- **Claude Code (`configs/claude-code-*.yaml`):** all built-in tools (including Bash) are removed completely; blocking
  Bash via a hook still led models to attempt writing Python scripts on 100-iteration tasks. No `max_budget_usd` cap is
  set because Claude Code injects a per-turn budget reminder into context; runaways stop at the task agent timeout
  (`max(300 s, 5 s × iterations)`).
- **Codex (`secretarybench/harbor_agents.py`):** stock Codex runs current models in JavaScript code mode. The wrapper
  supplies a patched model catalog switching Codex to direct tool calls and disabling shell execution (so Codex scores
  measure Codex with direct tool calls, not stock code mode). Five non-executing built-in tools remain visible
  (including `apply_patch`, kept for comparability with collected runs); inspect with
  `scripts/check-codex-tools.sh <model>`.
- **Shared Harbor image (`secretarybench/image.py`):** all tasks share one prebuilt image tagged by a hash of the
  Dockerfile and `tool_server.py`, with pinned Claude Code and Codex versions baked in.

## Running

Requires [uv](https://docs.astral.sh/uv/) and a Harbor-supported container runtime (configs target Apple `container`).
Export `ANTHROPIC_API_KEY` for Claude Code runs and `OPENAI_API_KEY` for Codex runs.

```bash
uv sync
uv run pytest

# Build shared task image and validate scorer with oracle baseline
uv run python -m secretarybench.image
uv run harbor run -p tasks -a oracle -e apple-container --yes

# Run native harnesses (MODEL selects configs/{claude-code,codex}-$MODEL.yaml)
MODEL=opus-5.5 scripts/run-claude-code.sh -p tasks -i 'call-n010' -k 3 --ak reasoning_effort=xhigh
MODEL=gpt-6.2-sol scripts/run-codex.sh -p tasks -i 'call-*' -k 3

# Resume interrupted jobs or aggregate / rescore results
MODEL=opus-5.5 scripts/run-claude-code.sh --resume jobs/<job-name>
uv run python -m secretarybench.report jobs/<job-name> --rescore

# Regenerate tasks, custom lengths, or revealed-draw controls
uv run python -m secretarybench.generate
uv run python -m secretarybench.generate --out tasks-xl --sizes 200
uv run python -m secretarybench.generate --reveal-draws --out tasks-control
```

The local Codex CLI should match the version pinned in the container image because `run-codex.sh` exports its model
catalog.

## Layout

```
secretarybench/
    spec.py                         Task definitions and reference interpreter (emit, call, algo1–algo8)
    generate.py                     Harbor task and control-suite generator
    tool_server.py                  Compute-free MCP server (tick, draw) + independent call logger
    score.py                        Transcript flattener, exact/lenient grader, failure classifier
    harbor_agents.py, image.py      Harbor agent wrappers (Codex direct-tool patch) and shared image builder
    report.py                       Job table aggregator and --rescore utility
configs/                            Per-model Harbor configs (Claude Code and Codex)
scripts/                            run-claude-code.sh, run-codex.sh, check-codex-tools.sh, harbor-common.sh
tasks/                              Generated Harbor tasks (emit-n*, call-n*, algo1–algo8)
artifacts/call-n005-summary.json    1,500-run call-n005 summary across 6 models × 5 efforts
media/                              Charts and task card (PNG + HTML sources)
tests/                              Spec, scorer, and hand-derived algo4/6/7/8 unit tests
```
