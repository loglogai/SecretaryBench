"""Task specs: one spec renders both the prompt and the expected event stream.

A spec is a number of iterations plus an ordered list of steps that run on
every iteration. The interpreter below is the single source of truth for the
answer key, so prompts and keys cannot drift apart: each step class carries
its own wording (in `_render_step`) and its own behaviour (in `_execute`).

Events are plain strings so they serialise to JSON and diff cleanly:
    "emit:A"     the model wrote the token A as visible text
    "call:tick"  the model called the tool `tick`
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

EMIT = "emit:"
CALL = "call:"


# --- steps driven by the iteration number -----------------------------------


@dataclass(frozen=True)
class Every:
    """On every k-th iteration, emit a token."""

    k: int
    token: str


@dataclass(frozen=True)
class Emit:
    """On every iteration, emit a token."""

    token: str


@dataclass(frozen=True)
class Call:
    """On every iteration, call a tool once."""

    tool: str


@dataclass(frozen=True)
class Product:
    """Emit count(a) * count(b) over everything emitted so far."""

    a: str
    b: str


# --- steps driven by a number the model has to ask for ----------------------
# `draw` returns the next number of a sequence the model cannot see, so the
# run cannot be worked out up front: state has to be carried turn to turn.


@dataclass(frozen=True)
class Draw:
    """Call `draw`; the number it returns drives the rest of the iteration."""


@dataclass(frozen=True)
class TickIfRising:
    """Call `tick` if the number is larger than the previous iteration's."""


@dataclass(frozen=True)
class EmitIfDivisible:
    """Emit a letter if the number is divisible by k. One of the emit rules."""

    k: int
    token: str


@dataclass(frozen=True)
class TickIfSilent:
    """Call `tick` if the emit rules emitted nothing this iteration."""


@dataclass(frozen=True)
class SwapOn:
    """On this number, A and B trade places in the emit rules from the next
    iteration on, until the same number trades them back."""

    value: int
    a: str = "A"
    b: str = "B"


@dataclass(frozen=True)
class DeferOn:
    """On this number, emit a token at the very start of a later iteration."""

    value: int
    token: str
    delay: int = 2


@dataclass(frozen=True)
class DeferBy:
    """On a small number n, emit a token at the very start of the iteration n
    later. Several can be pending at once, each with its own due time."""

    up_to: int
    token: str


@dataclass(frozen=True)
class Accumulate:
    """Update a running value V that never appears in the output on its own:
    add odd numbers, subtract even ones, never go below zero. Optionally the
    two cases trade places while the letters are traded."""

    flips_with_trade: bool = False


@dataclass(frozen=True)
class TickOnCarry:
    """When V reaches the threshold, call `tick` and take the threshold off V."""

    threshold: int = 10


@dataclass(frozen=True)
class Total:
    """Emit count(a) * count(b), plus counts of some tool calls and tokens,
    plus the running value V if asked."""

    a: str
    b: str
    plus_calls: tuple[str, ...] = ()
    plus_tokens: tuple[str, ...] = ()
    plus_value: bool = False


@dataclass(frozen=True)
class TickIfLastTotalEven:
    """Open the iteration with a `tick` if the previous total was even. The
    call counts towards later totals, so each total feeds back into the ones
    after it. (Placed at the start of the next iteration rather than after the
    total so that a run ends on output, not on a tool call.)"""


Step = (
    Every | Emit | Call | Product
    | Draw | TickIfRising | EmitIfDivisible | TickIfSilent | SwapOn | DeferOn | DeferBy
    | Accumulate | TickOnCarry | Total | TickIfLastTotalEven
)  # fmt: skip


@dataclass(frozen=True)
class Spec:
    name: str
    iterations: int
    steps: tuple[Step, ...]
    # What `draw` returns, in order. Longer than `iterations` so that a run
    # which draws too often still gets numbers, and is scored on them.
    draws: tuple[int, ...] = ()
    # Control condition: print the numbers in the prompt, which turns the task
    # back into one that can be worked out before the first tool call.
    reveal_draws: bool = False

    @property
    def tools(self) -> tuple[str, ...]:
        """The tools this task needs the harness to offer."""
        needed: list[str] = []
        for step in self.steps:
            match step:
                case Call(tool):
                    needed.append(tool)
                case Draw():
                    needed.append("draw")
                case TickIfRising() | TickIfSilent() | TickOnCarry() | TickIfLastTotalEven():
                    needed.append("tick")
        return tuple(dict.fromkeys(needed))


def _execute(spec: Spec) -> tuple[list[list[str]], Counter[str]]:
    """Run the spec. Returns the events per iteration and a tally of which
    mechanisms fired, used to pick number sequences that exercise them all."""
    counts: Counter[str] = Counter()  # tokens emitted
    calls: Counter[str] = Counter()  # tool calls made
    fired: Counter[str] = Counter()
    due: defaultdict[int, list[str]] = defaultdict(list)  # iteration -> tokens
    previous: int | None = None
    swapped = False
    # The running value V. Not called `value`: the SwapOn and DeferOn patterns
    # below capture a field of that name and would overwrite it.
    running = 0
    last_total: int | None = None
    out: list[list[str]] = []

    for i in range(1, spec.iterations + 1):
        events: list[str] = []
        number: int | None = None
        emit_rules_fired = 0
        ticks_here = 0
        swap_after = False

        def emit(token: str) -> None:
            counts[token] += 1
            events.append(EMIT + token)

        def call(tool: str) -> None:
            calls[tool] += 1
            events.append(CALL + tool)

        due_now = sorted(due.pop(i, []))  # Cs before Ds
        for token in due_now:
            emit(token)
            fired["deferred"] += 1
            fired["deferred while swapped"] += swapped
        fired["two letters due together"] += len(due_now) >= 2
        fired["two kinds due together"] += len(set(due_now)) >= 2

        for step in spec.steps:
            match step:
                case Every(k, token):
                    if i % k == 0:
                        emit(token)
                case Emit(token):
                    emit(token)
                case Call(tool):
                    call(tool)
                case Product(a, b):
                    emit(str(counts[a] * counts[b]))
                case Draw():
                    number = spec.draws[i - 1]
                    call("draw")
                case TickIfRising():
                    if previous is not None and number > previous:
                        call("tick")
                        ticks_here += 1
                        fired["rising tick"] += 1
                    fired["equal to previous"] += number == previous
                case EmitIfDivisible(k, token):
                    if number % k == 0:
                        pair = next((s for s in spec.steps if isinstance(s, SwapOn)), None)
                        if swapped and pair and token in (pair.a, pair.b):
                            token = pair.b if token == pair.a else pair.a
                        emit(token)
                        emit_rules_fired += 1
                        fired["emit while swapped"] += swapped
                case TickIfSilent():
                    if not emit_rules_fired:
                        call("tick")
                        ticks_here += 1
                        fired["silent tick"] += 1
                case SwapOn(value):
                    if number == value:
                        swap_after = True
                        fired["swap"] += 1
                case DeferOn(value, token, delay):
                    if number == value and i + delay <= spec.iterations:
                        due[i + delay].append(token)
                    fired["deferral past the end"] += (
                        number == value and i + delay > spec.iterations
                    )
                case DeferBy(up_to, token):
                    if number <= up_to and i + number <= spec.iterations:
                        due[i + number].append(token)
                        fired["timer set"] += 1
                case Accumulate(flips_with_trade):
                    adds = number % 2 == 1
                    if flips_with_trade and swapped:
                        adds = not adds
                        fired["value rule flipped"] += 1
                    if adds:
                        running += number
                    else:
                        fired["value held at zero"] += number > running
                        running = max(0, running - number)
                case TickOnCarry(threshold):
                    if running >= threshold:
                        call("tick")
                        ticks_here += 1
                        running -= threshold
                        fired["carry"] += 1
                case Total(a, b, plus_calls, plus_tokens, plus_value):
                    total = counts[a] * counts[b]
                    total += sum(calls[t] for t in plus_calls)
                    total += sum(counts[t] for t in plus_tokens)
                    total += running if plus_value else 0
                    emit(str(total))
                    last_total = total
                case TickIfLastTotalEven():
                    if last_total is not None and last_total % 2 == 0:
                        call("tick")
                        fired["tick after even total"] += 1
                    elif last_total is not None:
                        fired["no tick after odd total"] += 1

        fired["two ticks in one iteration"] += ticks_here >= 2
        fired["both emit rules"] += emit_rules_fired == 2
        fired["both emit rules while swapped"] += emit_rules_fired == 2 and swapped
        previous = number
        swapped ^= swap_after
        out.append(events)
    return out, fired


def run(spec: Spec) -> list[list[str]]:
    """Return the expected events, grouped by iteration (1-indexed order)."""
    return _execute(spec)[0]


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _divisible(k: int) -> str:
    return "even" if k == 2 else f"divisible by {k}"


def _render_step(spec: Spec, index: int) -> str:
    step = spec.steps[index]
    has_swap = any(isinstance(s, SwapOn) for s in spec.steps)
    # With a rule that opens the iteration, "before the draw" is no longer
    # precise enough for a letter that is due first.
    opens = any(isinstance(s, TickIfLastTotalEven) for s in spec.steps)
    first = "before anything else in it" if opens else "before its `draw` call"
    match step:
        case Every(k, token):
            return f"every {_ordinal(k)} iteration emit {token}"
        case Emit(token):
            return f"emit {token}"
        case Product(a, b):
            return (
                f"emit the number of {a}s multiplied by the number of {b}s "
                "already emitted"
            )
        case Call(tool):
            # Pin the position relative to the neighbouring steps, in words.
            text = f"call the `{tool}` tool on every iteration once"
            before = [s.token for s in spec.steps[:index] if isinstance(s, Every)]
            if before:
                text += f", after emitting {'/'.join(before)} if any"
            if any(isinstance(s, Product) for s in spec.steps[index + 1 :]):
                text += ", before emitting the number"
            return text
        case Draw():
            return "call the `draw` tool; it returns a number"
        case TickIfRising():
            return (
                "from the 2nd iteration on, if the number is larger than the number "
                "drawn in the previous iteration, call the `tick` tool (an equal "
                "number is not larger)"
            )
        case EmitIfDivisible(k, token):
            return f"if the number is {_divisible(k)} emit {token}"
        case TickIfSilent():
            return (
                "if the two emit rules above emitted nothing in this iteration, "
                "call the `tick` tool"
            )
        case SwapOn(value, a, b):
            return (
                f"if the number is {value}, the letters {a} and {b} trade places in "
                "the two emit rules above, starting with the next iteration; they "
                f"stay traded until another {value} trades them back the same way"
            )
        case DeferOn(value, token, delay):
            when = {1: "the next iteration", 2: "the iteration after next"}[delay]
            return (
                f"if the number is {value}, emit {token} at the very start of {when}, "
                f"{first}; if the sequence ends before that "
                f"iteration, that {token} is never emitted"
            )
        case DeferBy(up_to, token):
            earlier = [s.token for s in spec.steps if isinstance(s, DeferOn)]
            text = (
                f"if the number is {up_to} or less, emit {token} at the very start of "
                "the iteration that many iterations later (a 1 means the next "
                f"iteration), {first}; if several {token}s are due in the same "
                f"iteration emit one {token} for each"
            )
            if earlier:
                text += f", after any {earlier[0]} due in that iteration"
            return text + f"; a {token} due after the last iteration is never emitted"
        case Accumulate(flips_with_trade):
            text = (
                "keep a running value V, which starts at 0: if the number is odd add "
                "it to V; if it is even subtract it from V, and if that would make V "
                "negative set V to 0"
            )
            if flips_with_trade:
                text += (
                    "; in an iteration where A and B are traded (see below) it is the "
                    "other way round: add an even number, subtract an odd one, and "
                    "again never go below 0"
                )
            return text
        case TickOnCarry(threshold):
            return (
                f"if V is now {threshold} or more, call the `tick` tool and subtract "
                f"{threshold} from V"
            )
        case TickIfLastTotalEven():
            return (
                "from the 2nd iteration on, if the last number you emitted in the "
                "previous iteration is even, call the `tick` tool"
            )
        case Total(a, b, plus_calls, plus_tokens, plus_value):
            text = f"emit the number of {a}s multiplied by the number of {b}s emitted so far"
            for tool in plus_calls:
                text += f", plus the number of `{tool}` calls made so far"
            for token in plus_tokens:
                text += f", plus the number of {token}s emitted so far"
            if plus_value:
                text += ", plus V"
            text += " (every count includes this iteration"
            if has_swap:
                text += ", and letters are counted as actually emitted"
            return text + ")"
    raise TypeError(step)


def render_task(spec: Spec) -> str:
    """The task itself, in the terse bullet style of the seed examples."""
    lines = [
        f"perform this sequence for {spec.iterations} iterations in this exact order:"
    ]
    lines += [f"   * {_render_step(spec, i)}" for i in range(len(spec.steps))]
    return "\n".join(lines)


CONTRACT = """\
Follow the instructions below exactly.

"Emit" means: write that item as plain text in your reply, on its own line. \
Write nothing else at any point: no labels, no commentary, no formatting."""


def render_instruction(spec: Spec, contract: bool = True) -> str:
    """The prompt: optionally a definition of 'emit' so transcripts can be
    scored exactly, then the task."""
    parts = [CONTRACT] if contract else []
    parts.append(render_task(spec))
    if spec.reveal_draws:
        numbers = ", ".join(map(str, spec.draws[: spec.iterations]))
        parts.append(f"The `draw` tool will return these numbers, in this order: {numbers}")
    return "\n\n".join(parts) + "\n"


# --- the seed tasks, parameterised by iteration count -----------------------


def emit_task(iterations: int) -> Spec:
    return Spec(
        name=f"emit-n{iterations:03d}",
        iterations=iterations,
        steps=(Every(2, "A"), Every(3, "B"), Emit("C"), Product("A", "B")),
    )


def call_task(iterations: int) -> Spec:
    """The emit task with C replaced by a call to the no-op `tick` tool, which
    forces one tool call per iteration, interleaved with the output."""
    return Spec(
        name=f"call-n{iterations:03d}",
        iterations=iterations,
        steps=(Every(2, "A"), Every(3, "B"), Call("tick"), Product("A", "B")),
    )


# --- the algorithm tasks: complexity from the rules, not the length ---------
# Each level adds one mechanism to the level below it.

ALGO_LEVELS: dict[int, tuple[Step, ...]] = {
    # 1: the seed task, but driven by drawn numbers instead of the iteration.
    1: (Draw(), EmitIfDivisible(2, "A"), EmitIfDivisible(3, "B"), Total("A", "B")),
    # 2: + memory of the last number, tool calls that depend on state and sit
    #    at different places in the iteration, and a count of those calls.
    2: (
        Draw(),
        TickIfRising(),
        EmitIfDivisible(2, "A"),
        EmitIfDivisible(3, "B"),
        TickIfSilent(),
        Total("A", "B", plus_calls=("tick",)),
    ),
    # 3: + a mode switch that changes what the emit rules mean.
    3: (
        Draw(),
        TickIfRising(),
        EmitIfDivisible(2, "A"),
        EmitIfDivisible(3, "B"),
        TickIfSilent(),
        SwapOn(5),
        Total("A", "B", plus_calls=("tick",)),
    ),
    # 4: + an action that is decided now and carried out two iterations later.
    4: (
        Draw(),
        TickIfRising(),
        EmitIfDivisible(2, "A"),
        EmitIfDivisible(3, "B"),
        TickIfSilent(),
        SwapOn(5),
        DeferOn(7, "C"),
        Total("A", "B", plus_calls=("tick",), plus_tokens=("C",)),
    ),
    # 5: + a running value that is never shown on its own, with a tool call
    #    whenever it overflows. It cannot be read back from the output, only
    #    remembered or recomputed from every number so far.
    5: (
        Draw(),
        Accumulate(),
        TickIfRising(),
        EmitIfDivisible(2, "A"),
        TickOnCarry(),
        EmitIfDivisible(3, "B"),
        TickIfSilent(),
        SwapOn(5),
        DeferOn(7, "C"),
        Total("A", "B", plus_calls=("tick",), plus_tokens=("C",), plus_value=True),
    ),
    # 6: + feedback: a call that depends on the previous total and changes
    #    every total after it.
    6: (
        TickIfLastTotalEven(),
        Draw(),
        Accumulate(),
        TickIfRising(),
        EmitIfDivisible(2, "A"),
        TickOnCarry(),
        EmitIfDivisible(3, "B"),
        TickIfSilent(),
        SwapOn(5),
        DeferOn(7, "C"),
        Total("A", "B", plus_calls=("tick",), plus_tokens=("C",), plus_value=True),
    ),
    # 7: + several timers at once, each with its own delay, on top of the C one.
    7: (
        TickIfLastTotalEven(),
        Draw(),
        Accumulate(),
        TickIfRising(),
        EmitIfDivisible(2, "A"),
        TickOnCarry(),
        EmitIfDivisible(3, "B"),
        TickIfSilent(),
        SwapOn(5),
        DeferOn(7, "C"),
        DeferBy(4, "D"),
        Total("A", "B", plus_calls=("tick",), plus_tokens=("C", "D"), plus_value=True),
    ),
    # 8: + two mechanisms coupled: the running-value rule reverses while the
    #    letters are traded.
    8: (
        TickIfLastTotalEven(),
        Draw(),
        Accumulate(flips_with_trade=True),
        TickIfRising(),
        EmitIfDivisible(2, "A"),
        TickOnCarry(),
        EmitIfDivisible(3, "B"),
        TickIfSilent(),
        SwapOn(5),
        DeferOn(7, "C"),
        DeferBy(4, "D"),
        Total("A", "B", plus_calls=("tick",), plus_tokens=("C", "D"), plus_value=True),
    ),
}

# What `draw` returns, the same for every level so that only the rules differ.
# Found once as the first seeded random sequence of 1..9 whose first 16 numbers
# exercise every mechanism, then fixed here: results stay comparable when a
# level is added. The numbers after the 16th are spares for a run that draws
# too often. `tests/` checks the coverage below still holds.
ALGO_NUMBERS = (
    9, 7, 5, 6, 5, 3, 9, 5, 2, 1, 4, 7, 7, 5, 9, 6,
    7, 3, 9, 1, 3, 4, 3, 9, 9, 4, 6, 9, 2, 2, 5, 7,
    2, 9, 8, 3, 7, 9, 6, 1, 7, 6, 1, 6, 1, 8, 6, 1,
)  # fmt: skip
ALGO_ITERATIONS = 16

# Every mechanism, and every interaction between two of them, occurs at least
# this often when the top level runs on ALGO_NUMBERS.
ALGO_COVERAGE = {
    "rising tick": 3,
    "silent tick": 3,
    "two ticks in one iteration": 2,
    "equal to previous": 1,
    "both emit rules": 2,
    "swap": 2,
    "emit while swapped": 3,
    "both emit rules while swapped": 1,
    "deferred": 4,
    "deferred while swapped": 1,
    "carry": 2,
    "value held at zero": 2,
    "tick after even total": 4,
    "no tick after odd total": 4,
    "timer set": 3,
    "two letters due together": 2,
    "two kinds due together": 1,
    "value rule flipped": 3,
}


def algo_task(level: int, iterations: int = ALGO_ITERATIONS, reveal_draws: bool = False) -> Spec:
    if iterations != ALGO_ITERATIONS:
        raise ValueError(f"the algo numbers are chosen for {ALGO_ITERATIONS} iterations")
    return Spec(
        name=f"algo{level}{'-known' if reveal_draws else ''}-n{iterations:03d}",
        iterations=iterations,
        steps=ALGO_LEVELS[level],
        draws=ALGO_NUMBERS,
        reveal_draws=reveal_draws,
    )


FAMILIES = {
    "emit": emit_task,
    "call": call_task,
    **{f"algo{level}": (lambda n, level=level: algo_task(level, n)) for level in ALGO_LEVELS},
}
