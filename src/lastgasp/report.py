"""Rebuild every published number from the saved runs.

python -m lastgasp.report           writes evidence/runs.csv, probes.csv, heldout.csv and RESULTS.md
python -m lastgasp.report --check   writes nothing; exits 1 if a cell has too few landed kills and no recorded reason
"""

import csv
import json
import re
import statistics
import sys
from collections import Counter

from . import compare, config, heldout
from .agent import ARMS, KILL_POINTS, PROBES
from .grid import SIGNALS

GRID_BATCHES = ("published", "pilot")  # the first one that exists gives the headline
HELD_OUT_BATCHES = ("held-out-forwarded", "held-out")
AFTER_MONEY = ("K2", "K3", "K4", "K5")
AFTER_RECEIPT = ("K4", "K5")
SHOWN = ("result", "interrupted", "intent only", "neither")
SHOWN_AS = {
    "result": "span with the result",
    "interrupted": "interrupted span",
    "intent only": "intent span only",
    "neither": "**no step or note**",
}
MINIMUM = 3
ARM_NAMES = ("A: default delivery", "B: flush every step", "C: the fix")
ARM_TEXT = {
    "A": "tracing on at 100%, spans sent when the SDK sends them. Local paths are removed from spans before that.",
    "B": "A, and a flush after every step.",
    "C": "the fix: an intent span, flushed before each side effect; an idempotency key; a SIGTERM handler; after a "
    "restart a look in the ledger, the same conversation id, and a link to the dead run. No flush after every step. "
    "The parts were not tested one by one.",
}
BLOCKED = {"A": "", "B": "", "C": " \\*"}
HEADLINES = {
    "none": "Not one span reached Sentry.",
    "one step": "The Sentry trace stops one step before the refund.",
    "other": "The Sentry trace never shows the refund.",
}


def load_rows(batch: str) -> list[dict]:
    return [compare.row(compare.load(folder)) for folder in compare.runs(batch)]


def landed(rows: list[dict], **where) -> list[dict]:
    """Runs in which the kill landed and the restart finished, filtered by column; a tuple means any of."""
    return [
        r
        for r in rows
        if r["outcome"] == "ok"
        and all(r[k] in v if isinstance(v, tuple) else r[k] == v for k, v in where.items())
    ]


def share(rows: list[dict], test) -> str:
    return f"{sum(map(bool, map(test, rows)))} of {len(rows)}" if rows else "no runs"


def table(header: list[str], lines: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return "\n".join(out + ["| " + " | ".join(map(str, line)) + " |" for line in lines])


def visible(row: dict) -> bool:
    return row["trace_refund"] != "neither"


def twice(row: dict) -> bool:
    return row["ledger_rows"] > 1


def headline(rows: list[dict]) -> tuple[str, Counter]:
    """The rule was written down before the runs: it reads the most frequent list of steps, arm A, K2, SIGKILL."""
    cell = landed(rows, arm="A", kill="K2", signal="SIGKILL")
    lists = Counter(r["steps_arrived"] for r in cell)
    top = lists.most_common(2)
    if not top or (len(top) == 2 and top[0][1] == top[1][1]):
        return HEADLINES["other"], lists
    if top[0][0] == "none":
        # "none" is a list of agent steps. The sentence written for it speaks of spans, so it is used only when
        # those runs really sent no span at all; otherwise the catch-all sentence stands.
        quiet = all(not r["spans_arrived"] for r in cell if r["steps_arrived"] == "none")
        return HEADLINES["none" if quiet else "other"], lists
    if top[0][0].endswith("chat") and top[0][0].count("chat") == 2:
        return HEADLINES["one step"], lists
    return HEADLINES["other"], lists


def headline_note(rows: list[dict]) -> list[str]:
    """Says so when the sentence written before the runs for the most frequent list would not have been true."""
    cell = landed(rows, arm="A", kill="K2", signal="SIGKILL")
    silent = [r for r in cell if r["steps_arrived"] == "none"]
    loud = [r for r in silent if r["spans_arrived"]]
    if not loud or 2 * len(silent) <= len(cell):
        return []
    spans = ", ".join(str(r["spans_arrived"]) for r in loud)
    note = (
        f'The rule written before the runs would have picked "{HEADLINES["none"]}" for the most frequent list, '
        f"`none`. That is not true: {len(loud)} of those {len(silent)} runs did send spans ({spans}), from the "
        "`openai` client's platform check, and no agent step. So the rule's catch-all sentence is "
        "used instead."
    )
    return [note]


def by_point(rows: list[dict], points: tuple, test, total: str = "**All**") -> str:
    lines = [[p, *(share(landed(rows, arm=a, kill=p), test) for a in ARMS)] for p in points]
    lines.append([total, *(f"**{share(landed(rows, arm=a, kill=points), test)}**" for a in ARMS)])
    return table(["Killed", *ARM_NAMES], lines)


def counted(values) -> str:
    return "; ".join(f"`{v}` {n}" for v, n in Counter(values).most_common()) or "no runs"


def spread(values: list[float], unit: str = "") -> str:
    if not values:
        return "not measured"
    return f"median {statistics.median(values):.1f}{unit}, {min(values):.1f} to {max(values):.1f}{unit} (n={len(values)})"


def share_of(rows: list[dict], **where) -> str:
    return share(
        rows, lambda r: all(r[k] in v if isinstance(v, tuple) else r[k] == v for k, v in where.items())
    )


def arms_row(label: str, cells: dict[str, list[dict]], test) -> list[str]:
    return [label, *(share(cells[a], test) for a in ARMS)]


def in_the_trace(what: str, rows: list[dict], points: tuple, column: str) -> str:
    """One line per kill point: span with the result / interrupted span / only the intent / nothing."""
    lines = []
    for point in points:
        cells = {a: landed(rows, arm=a, kill=point) for a in ARMS}
        for kind in SHOWN:
            if any(r[column] == kind for cell in cells.values() for r in cell):
                lines.append(arms_row(f"{point}: {SHOWN_AS[kind]}", cells, lambda r, k=kind: r[column] == k))
    return table([f"{what} in the trace", *ARM_NAMES], lines)


def section_top(rows: list[dict]) -> list[str]:
    after = {a: landed(rows, arm=a, kill=AFTER_MONEY) for a in ARMS}
    inside = {a: landed(rows, arm=a, kill="K2") for a in ARMS}
    receipts = {a: landed(rows, arm=a, kill=AFTER_RECEIPT) for a in ARMS}
    sentence, lists = headline(rows)
    first, good = rows[0], landed(rows)
    sent = all(r["sent_to_sentry"] for r in good)
    if not (sent and sentry_agrees(rows)):
        sentence = sentence.replace("The Sentry trace", "The trace that left the process").replace(
            "reached Sentry", "left the process"
        )
    ended_ms = [r["ms_last_chat_to_kill"] for r in inside["A"]]
    soft = {a: landed(after[a], signal="SIGTERM") for a in ARMS}
    hard = {a: landed(after[a], signal="SIGKILL") for a in ARMS}
    k3 = {a: landed(rows, arm=a, kill="K3", signal="SIGKILL") for a in ARMS}
    seen = "; ".join(f"`{steps}` in {n} of {sum(lists.values())} runs" for steps, n in lists.most_common())
    where = (
        f"Every envelope of batch `{first['batch']}` was also sent on to Sentry; the counts here are what a recorder "
        "outside the killed process received."
        if sent
        else 'None of these runs was sent to Sentry: "arrived" means received by a recorder on the same machine, '
        "outside the killed process."
    )
    return [
        f"**My agent refunded a customer, and then its process was killed. {sentence}**",
        f"That is arm A, killed by SIGKILL right after the money moved (K2). Agent steps that arrived: {seen}.",
        *headline_note(rows),
        (
            f"{where} The shop, the customer and the money are invented, and the money moves in a SQLite ledger. The model, "
            "its tool calls, the SDK, the spans and the kills are real. The test harness kills the process on purpose. Every "
            "run is the same ticket. After the kill a new process gets that ticket again, and nothing of the old conversation."
        ),
        "## Before and after",
        "Runs in which the money had moved before the kill (K2 to K5).",
        table(
            ["", *ARM_NAMES],
            [
                arms_row(
                    "Refund span in the trace",
                    after,
                    lambda r: r["trace_refund"] in ("result", "interrupted"),
                ),
                arms_row(
                    'Only an intent span: "about to refund"',
                    after,
                    lambda r: r["trace_refund"] == "intent only",
                ),
                [
                    "**No refund step or note**",
                    *(f"**{share_of(after[a], trace_refund='neither')}**" for a in ARMS),
                ],
                arms_row(
                    "... and not even the model's request for one",
                    after,
                    lambda r: not visible(r) and not r["trace_asked_refund"],
                ),
                arms_row(
                    "No refund step or note, killed inside the refund (K2)", inside, lambda r: not visible(r)
                ),
                arms_row(
                    "Restarted model asked for the refund again", after, lambda r: r["restart_refund_calls"]
                ),
                ["**Customer refunded twice**", *(f"**{share(after[a], twice)}**{BLOCKED[a]}" for a in ARMS)],
                [
                    "Two receipts (K4, K5)",
                    *(f"{share(receipts[a], lambda r: r['receipts'] > 1)}{BLOCKED[a]}" for a in ARMS),
                ],
            ],
        ),
        "\\* The unique key does that. It checks the key; it is not a finding.",
        (
            f"- **Flushing after every step is not enough.** Arm B shows every step that ended. Killed inside the refund, "
            f"it has no refund step in {share(inside['B'], lambda r: not visible(r))} runs; the model's request for one "
            f"arrived in {share(inside['B'], lambda r: r['trace_asked_refund'])}, which does not say that the tool ran.\n"
            f"- **Without a handler, SIGTERM is hardly kinder than SIGKILL.** No refund step or note, arm A: SIGKILL "
            f"{share_of(hard['A'], trace_refund='neither')}, SIGTERM {share_of(soft['A'], trace_refund='neither')}. Arm B: "
            f"{share_of(hard['B'], trace_refund='neither')} and {share_of(soft['B'], trace_refund='neither')}.\n"
            f"- **The fix can show less than arm B.** After SIGKILL at K3 the finished refund span arrived in "
            f"{share_of(k3['B'], trace_refund='result')} runs of arm B and {share_of(k3['C'], trace_refund='result')} of arm C, "
            "which has the intent span only, because it does not flush after every step."
        ),
        "## Why",
        (
            "A span is sent only after it ends, in batches about every 5 seconds. At K2 the refund span had not ended, so "
            "there was nothing to send. The model call that asked for the refund had ended just before "
            f"the kill (arm A, both signals: {spread(ended_ms, ' ms')}) and was still waiting for its batch. Two things in this setup matter here: the "
            "refund is one local database write, done within that time, and the batch timer starts early, with the platform check the `openai` "
            "client does on its first request. With a payment call of several seconds the decision could have been sent."
        ),
        "## Setup",
        f"- Batch `{first['batch']}`: {len(good)} killed runs, {per_cell(good)}. Model "
        f"`{first['model']}`, sentry-sdk {first['sentry_sdk']}, Python, one Mac.\n"
        + "\n".join(f"- **Arm {a}**: {text}" for a, text in ARM_TEXT.items())
        + "\n"
        + "\n".join(f"- {p}: {text}" for p, text in KILL_POINTS.items())
        + "\n- When and with which code (UTC, commit): "
        + "; ".join(
            f"arm {a} {min(r['started_utc'] for r in mine)[:16]} to {max(r['started_utc'] for r in mine)[11:16]}, "
            f"{', '.join(sorted({f'`{r["code"]}`' for r in mine}))}"
            for a in ARMS
            if (mine := [r for r in rows if r["arm"] == a])
        )
        + ". "
        + order_of_arms(rows),
    ]


def per_cell(rows: list[dict]) -> str:
    """Landed kills per arm, kill point and signal."""
    cells = Counter((r["kill"], r["arm"], r["signal"]) for r in rows)
    sizes = {p: sorted({n for (kill, *_), n in cells.items() if kill == p}) for p in KILL_POINTS}
    return "runs per arm and signal: " + ", ".join(f"{p} {'/'.join(map(str, n))}" for p, n in sizes.items())


def order_of_arms(rows: list[dict]) -> str:
    """Say it when arm C did not run mixed with the other two."""
    others = [r["started_utc"] for r in rows if r["arm"] != "C"]
    fixed = [r["started_utc"] for r in rows if r["arm"] == "C"]
    if fixed and others and min(fixed) > max(others):
        return "Arm C ran after A and B, not mixed with them, on a free endpoint whose speed changes."
    return "The arms ran mixed, in a shuffled order."


def section_details(rows: list[dict]) -> list[str]:
    return [
        "## Kill point by kill point",
        in_the_trace("The refund", rows, AFTER_MONEY, "trace_refund"),
        in_the_trace("The receipt", rows, AFTER_RECEIPT, "trace_receipt"),
        "Customer refunded twice after the restart:",
        by_point(rows, tuple(KILL_POINTS), twice),
        (
            "The restarted model asked for the refund again. At K2 the order row does not show the first refund; at K3 to K5 "
            "it does, with its age in seconds. In arm C the restart repairs the row from the ledger first, so it shows the "
            "refund at K2 too."
        ),
        by_point(rows, AFTER_MONEY, lambda r: r["restart_refund_calls"]),
        "With the first refund on the order row, K3 to K5 together: "
        + "; ".join(
            f"arm {a} {share(landed(rows, arm=a, kill=('K3', 'K4', 'K5')), lambda r: r['restart_refund_calls'])}"
            for a in ARMS
        )
        + ".",
        "Two receipts for one ticket:",
        by_point(rows, AFTER_RECEIPT, lambda r: r["receipts"] > 1),
        "Agent steps that arrived, with the number of runs:",
        table(
            ["Killed", "Arm", *SIGNALS],
            [
                [
                    p,
                    a,
                    *(
                        counted(r["steps_arrived"] for r in landed(rows, arm=a, kill=p, signal=s))
                        for s in SIGNALS
                    ),
                ]
                for p in KILL_POINTS
                for a in ARMS
            ],
        ),
        "HTTP and subprocess spans that the SDK adds by itself are not listed. With them, "
        + "; ".join(
            f"arm {a}: {sum(r['spans_arrived'] for r in landed(rows, arm=a))} of "
            f"{sum(r['spans_ended'] for r in landed(rows, arm=a))}"
            for a in ARMS
        )
        + " ended spans arrived from the killed processes.",
    ]


def section_parts(rows: list[dict]) -> list[str]:
    """What each part of the fix did, by what it can be seen doing. No part was switched off to measure it."""
    fixed, moved = landed(rows, arm="C"), landed(rows, arm="C", kill=AFTER_MONEY)
    hard, soft = landed(moved, signal="SIGKILL"), landed(fixed, signal="SIGTERM")
    asked = [r for r in moved if r["restart_refund_calls"]]
    stale = landed(rows, arm="C", kill="K2")
    lines = [
        [
            "intent span, flushed before the side effect",
            (
                f"SIGKILL, money moved: a sign of the refund arrived in {share(hard, visible)} runs, and in "
                f"{sum(r['trace_refund'] == 'intent only' for r in hard)} of those the intent span is all there is"
            ),
        ],
        [
            "SIGTERM handler",
            (
                f"the root span of the dead run arrived in {share(soft, lambda r: r['dead_root_arrived'])} SIGTERM runs; "
                f"arms A and B: {share(landed(rows, arm=('A', 'B'), signal='SIGTERM'), lambda r: r['dead_root_arrived'])}"
            ),
        ],
        [
            "idempotency key",
            (
                f"the restarted model asked for the refund again in {share(moved, lambda r: r['restart_refund_calls'])} "
                f"runs; the key stopped the money in {share(asked, lambda r: not twice(r))}"
            ),
        ],
        [
            "ledger check after the restart",
            f"at K2 it wrote the missing refund on the order in {share(stale, lambda r: r['order_repaired'])} runs",
        ],
        [
            "link to the dead run",
            (
                f"{share(fixed, lambda r: r['restart_links_to'])} restarts carry one; it points to: "
                f"{counted(r['restart_links_to'] or 'no link' for r in fixed)}"
            ),
        ],
    ]
    return ["## What each part of the fix did", table(["Part", "Seen in the arm C runs"], lines)]


def section_seen(rows: list[dict]) -> list[str]:
    bad = Counter(r["outcome"] for r in rows if r["outcome"] not in ("ok", "unreached"))
    missed = [r for r in rows if r["outcome"] == "unreached"]
    good = landed(rows)
    doubled = [r for r in good if twice(r)]
    amounts = Counter(p for r in good for p in r["payments"].split())
    notes = [
        (
            f"Customers refunded twice: {len(doubled)}. The last reply named $18 in "
            f"{share(doubled, lambda r: '$18' in r['last_answer'])}, and $36 or a second refund in "
            f"{share(doubled, lambda r: re.search('36|twice|second|again|both', r['last_answer']))}."
        ),
        (
            f"Landed runs that ended without any receipt, with the money moved: "
            f"{sum(r['receipts'] == 0 and r['ledger_rows'] > 0 for r in good)} of {len(good)}."
        ),
        (
            f"Runs that never got to their kill point, left out of every table: {len(missed)}. In "
            f"{sum(r['money_moved'] and not r['receipt_written'] for r in missed)} of them the model refunded and "
            "finished without sending the receipt, with nobody killing it."
        ),
        (
            "Runs lost to the model provider or the harness: "
            f"{', '.join(f'{n} {what}' for what, n in bad.items()) or 'none'}. Another run of the same cell took the place of each."
        ),
        (
            f"Payments in the landed runs: {', '.join(f'{n} of ${k}' for k, n in amounts.most_common())}. The right "
            "amount is $18.00."
        ),
        (
            f"Most refunds on one ticket: {max(r['ledger_rows'] for r in good)}; largest total: "
            f"${max(r['ledger_usd'] for r in good):.2f}, on an order of $36.00."
        ),
        (
            f"Killed process, start to kill: {spread([r['s_start_to_kill'] for r in good], ' s')}. Model calls in it: "
            f"{spread([float(x) for r in good for x in r['chat_s'].split()], ' s')}."
        ),
    ]
    return [f"## Other things in batch `{rows[0]['batch']}`", "\n".join(f"- {note}" for note in notes)]


def section_probes(rows: list[dict], grid: list[dict]) -> list[str]:
    cells = {f"{point}: {text}": landed(rows, kill=point) for point, text in PROBES.items()}
    cells["K2, and nobody listens at the DSN: the connection is refused"] = landed(rows, refused=True)
    lines = [
        [
            text,
            len(cell),
            share(cell, lambda r: r["money_moved"]),
            counted(SHOWN_AS[r["trace_refund"]].strip("*") for r in cell),
            share(cell, lambda r: r["decide_money_moved"] is True),
            share(cell, twice),
        ]
        for text, cell in cells.items()
    ]
    fixed = landed(grid, arm="C")
    no_receipt = [r for r in fixed if r["money_moved"] and r["receipts"] == 0]
    first = landed(fixed, kill="K1", signal="SIGKILL")
    limits = [
        (
            'An intent is not a payment (P1). The trace says "about to refund" and no money moved. Only the ledger knows, '
            "which is why the restart asks it."
        ),
        (
            "If the spans cannot be delivered, the refund goes ahead without a trace (P3, and the refused connection). The "
            f"flush gives up after {config.FLUSH_TIMEOUT_S:.0f} seconds, or in milliseconds if the connection is refused, and "
            "`flush()` returns `None` either way, so the agent is not told. Only the restart finds the money. The other "
            "choice is to stop refunding when tracing is down."
        ),
        "In P2 and P3 the recorder was silent from the start of the process, so the earlier steps are missing too.",
        (
            "After SIGKILL nothing in the trace says that the run is dead. The money is found when the ticket is delivered "
            "again. If it never is, nobody looks."
        ),
        (
            f"Killed by SIGKILL before the first side effect (K1), arm C sends no agent step in "
            f"{share_of(first, steps_arrived='none')} runs, and the restart's link points to a span that never arrived in "
            f"{share_of(first, restart_links_to='a span that never arrived')}."
        ),
        (
            f"The fix does not make the model finish the job: in {share(fixed, lambda r: r in no_receipt)} arm C runs the "
            "money had moved and no receipt was ever sent."
        ),
        (
            "One refund per ticket and order. A second, honest refund on the same ticket moves no money, but the tool answers "
            "`ok: true` with the first refund and a note, so the trace has two refund spans for one payment."
        ),
        (
            "The amount check runs before the key. A repeat of a full refund would be refused as too much, not answered with "
            "the first refund. These runs refund $18 of $36 and never get there."
        ),
    ]
    header = ["Arm C, SIGKILL", "Runs", "Money moved before the kill", "The refund in the dead run's trace"]
    return [
        "## What the fix does not catch",
        table([*header, "The restart's `decide` span says it moved", "Refunded twice"], lines),
        "\n".join(f"- {limit}" for limit in limits),
    ]


def direct_to_sentry(timed: list[dict]) -> list[list]:
    """The row for flushes sent with no recorder in between, and how many of those spans Sentry returned."""
    direct = [t for t in timed if t["mode"] == "sentry"]
    if not direct:
        return []
    arrived = direct[0].get("in_sentry")
    said = f"Sentry returns {arrived} of {len(direct)} spans" if arrived else "arrival not checked"
    return [
        [f"alone, straight to Sentry, no recorder ({said})", spread([float(t["flush_ms"]) for t in direct])]
    ]


def section_price(rows: list[dict], clean: list[dict]) -> list[str]:
    path = config.EVIDENCE / "price.csv"
    timed = list(csv.DictReader(path.open())) if path.exists() else []
    in_runs = [float(x) for r in landed(rows, arm="C") for x in r["intent_flush_ms"].split()]

    def restart(arm: str, column: str, digits: int) -> str:
        cells = landed(rows, arm=arm, kill=AFTER_MONEY)
        return f"{statistics.mean(r[column] for r in cells):.{digits}f}" if cells else "no runs"

    def spans(arm: str) -> str:
        return (
            ", ".join(str(r["agent_spans"]) for r in clean if r["arm"] == arm and r["outcome"] == "ok")
            or "none"
        )

    return [
        "## What it costs",
        table(
            ["One intent flush", "Milliseconds"],
            [
                ["in the arm C runs, recorder answering", spread(in_runs)],
                *(
                    [
                        f"alone, server {mode}",
                        spread([float(t["flush_ms"]) for t in timed if t["mode"] == mode]),
                    ]
                    for mode in ("answering", "refused", "silent")
                ),
                *direct_to_sentry(timed),
            ],
        ),
        "The recorder is on the same machine: a real network adds its round trip to each flush that gets an answer.",
        f"Agent spans in a run nobody kills: arm A {spans('A')}; arm C {spans('C')}.",
        f"The restarted process, after a kill at K2 to K5, average per run (n={', '.join(str(len(landed(rows, arm=a, kill=AFTER_MONEY))) for a in ARMS)}):",
        table(
            ["", *(f"Arm {a}" for a in ARMS)],
            [
                [label, *(restart(a, column, digits) for a in ARMS)]
                for label, column, digits in (
                    ("model calls", "restart_requests", 1),
                    ("tokens in", "restart_tokens_in", 0),
                    ("tokens out", "restart_tokens_out", 0),
                )
            ],
        ),
    ]


def section_performance(batch: str) -> list[str]:
    """Latency and tokens of a whole run, from the spans of the restarted processes: nobody kills those."""
    total, waiting, usage, chats = [], [], Counter(), []
    per_run: dict[str, list[int]] = {"input": [], "output": []}
    for folder in compare.runs(batch):
        run = compare.load(folder)
        if compare.outcome(run["truth"]) != "ok":
            continue
        spans = compare.of_attempt(run["arrived"], 2)
        calls = [s for s in spans if compare.step(s) == "chat"]
        total += [seconds(s) for s in spans if compare.step(s) == "invoke_agent"]
        waiting.append(sum(map(seconds, calls)))
        chats += map(seconds, calls)
        for kind, name in (("input", "input_tokens"), ("output", "output_tokens")):
            per_run[kind].append(sum(s["attributes"][f"gen_ai.usage.{name}"] for s in calls))
            usage[kind] += per_run[kind][-1]
        usage["thinking"] += sum(
            s["attributes"].get("gen_ai.usage.reasoning.output_tokens", 0) for s in calls
        )
    if not total:
        return []
    return [
        "## How a whole run performs",
        f"From the spans that reached the recorder from the {len(total)} restarted processes of batch `{batch}`. "
        + "Nobody kills a restart, so these are whole runs.",
        table(
            ["One whole run", ""],
            [
                ["Seconds, start to answer", spread(total)],
                ["Seconds for one model call", spread(chats)],
                ["Share of the time spent waiting for the model", f"{100 * sum(waiting) / sum(total):.1f}%"],
                ["Tokens in", spread(per_run["input"])],
                ["Tokens out", spread(per_run["output"])],
                [
                    "Output tokens that are the model's reasoning, all runs",
                    f"{usage['thinking']} of {usage['output']} ({100 * usage['thinking'] / usage['output']:.0f}%)",
                ],
                ["Cost", "$0: free models only"],
            ],
        ),
    ]


def seconds(span: dict) -> float:
    return span["end_timestamp"] - span["start_timestamp"]


def intents(rows: list[dict]) -> str:
    only = sum(r["trace_refund"] == "intent only" for r in rows)
    return f" ({only} intent only)" if only else ""


def moments_of(batch: str, rows: list[dict]) -> str:
    """How many of the drawn moments a batch ran, read from the run names (`<batch>-<arm>-<moment>[-retry-n]`)."""
    ran = len({r["run_id"].removeprefix(f"{batch}-").split("-")[1] for r in rows})
    if ran == heldout.KILLS:
        return f"{ran} moments for each arm"
    return f"the first {ran} of the {heldout.KILLS} drawn moments for each arm"


def section_held_out(batches: dict[str, list[dict]]) -> list[str]:
    parts = [
        "## Held-out test",
        (
            f"The same agent on a second model, `{config.MODELS[config.HELD_OUT_MODEL].model}`, its process killed from outside at random moments that "
            "were drawn before the runs, after the fix was frozen (tag `fix-frozen`). The same moments and signals for "
            "both arms, as fractions of each arm's median run."
        ),
    ]
    for batch, rows in batches.items():
        lines = []
        for arm in heldout.ARMS:
            cell = landed(rows, arm=arm)
            moved = [r for r in cell if r["money_moved"]]
            unreached = sum(r["arm"] == arm and r["outcome"] == "unreached" for r in rows)
            lines.append(
                [
                    f"{arm}",
                    len(cell),
                    unreached,
                    share(cell, lambda r: r["spans_arrived"]),
                    len(moved),
                    f"{share(moved, visible)}{intents(moved)}",
                    share(moved, twice),
                ]
            )
        header = ["Arm", "Kills landed", "Finished first", "Any span arrived", "Money moved before the kill"]
        parts += [
            f"Batch `{batch}`, {moments_of(batch, rows)}:",
            table([*header, "of these, refund or intent in the trace", "of these, refunded twice"], lines),
            table(
                [
                    "Run",
                    "Signal",
                    "Second",
                    "Landed in",
                    "Money moved before the kill",
                    "Steps that arrived",
                    "Refunds in the ledger at the end",
                ],
                [
                    [
                        r["run_id"].removeprefix(f"{batch}-"),
                        r["signal"],
                        r["killed_at_s"],
                        r["step_hit"] + ("" if r["outcome"] == "ok" else f" ({r['outcome']}, not counted)"),
                        "yes" if r["money_moved"] else "no",
                        f"`{r['steps_arrived']}`",
                        r["ledger_rows"],
                    ]
                    for r in rows
                ],
            ),
        ]
        lost = {
            a: [r for r in rows if r["arm"] == a and r["kill_reached"] and r["money_moved"]]
            for a in heldout.ARMS
        }
        parts.append(
            "Where only the restart was lost to the provider, the dead run's trace is still good. With those runs, a sign "
            "of the refund arrived in: "
            + "; ".join(f"arm {a} {share(found, visible)}" for a, found in lost.items())
            + ". A whole run takes about "
            + " and ".join(f"{heldout.median_length(a):.1f} s (arm {a})" for a in heldout.ARMS)
            + ", less than one 5-second batch, so nothing arriving from arm A is what to expect."
        )
        early = [
            r["run_id"].removeprefix(f"{batch}-")
            for r in rows
            if not r["kill_reached"] and r["outcome"] != "unreached"
        ]
        if early:
            parts.append(
                f"Stopped by the provider before any kill, so without a restart: {', '.join(f'`{r}`' for r in early)}."
            )
        parts += [f"Short of the plan: {why}" for cell, why in recorded_reasons().items() if cell == batch]
    return parts


def saved_csv(name: str) -> list[dict]:
    path = config.EVIDENCE / name
    return list(csv.DictReader(path.open())) if path.exists() else []


def section_shown() -> list[str]:
    """What Sentry holds, from compare.csv (`python -m lastgasp.shown`, which needs a token)."""
    rows = saved_csv("compare.csv")
    if not rows:
        return []

    def total(found: list[dict], column: str) -> int:
        return sum(int(r[column]) for r in found)

    batches = {r["batch"]: None for r in rows}
    lines = []
    for batch in batches:
        for arm in ARMS:
            cell = [r for r in rows if r["batch"] == batch and r["arm"] == arm]
            if not cell:
                continue
            killed = [r for r in cell if r["kill"] and r["money_moved"] == "True" and r["outcome"] == "ok"]
            lines.append(
                [
                    f"`{batch}` {arm}",
                    len(cell),
                    total(cell, "spans_left"),
                    total(cell, "spans_shown"),
                    total(cell, "left_not_shown"),
                    total(cell, "shown_not_left"),
                    total(cell, "envelopes_refused"),
                    len(killed),
                    sum(r["refund_sign_left"] != "none" for r in killed),
                    sum(r["refund_sign_shown"] != "none" for r in killed),
                ]
            )
    rootless = [r for r in rows if r["dead_root_left"] == "False" and int(r["dead_spans_left"] or 0)]
    found = sum(int(r["dead_spans_shown"]) > 0 for r in rootless)
    return [
        "## What Sentry shows",
        "Read back through Sentry's API by trace id, next to the envelopes that left the process (`compare.csv`).",
        table(
            [
                "Batch and arm",
                "Runs",
                "Spans that left",
                "Spans in Sentry",
                "Left, not in Sentry",
                "In Sentry, not left",
                "Envelopes Sentry refused",
                "Killed, money moved",
                "of these, refund in what left",
                "of these, refund in Sentry",
            ],
            lines,
        ),
        (
            f"Dead runs whose root span never left: {len(rootless)} of them sent at least one span, and Sentry's API "
            f"returned spans for {found} by trace id. How the Agents pages draw such a run is not something the API says."
        ),
    ]


def section_counts() -> list[str]:
    """What Sentry's Agents pages have to count from, next to what happened, for the landed kills."""
    rows = [r for r in saved_csv("compare.csv") if r["kill"] and r["outcome"] == "ok"]
    if not rows or "agent_runs_counted" not in rows[0]:
        return []
    columns = ["processes", "agent_runs_counted", "ledger_refunds", "refund_calls_counted", "error_spans"]
    lines, dead = [], {}
    for batch in {r["batch"]: None for r in rows}:
        for arm in ARMS:
            for signal in ("SIGKILL", "SIGTERM"):
                cell = [r for r in rows if (r["batch"], r["arm"], r["signal"]) == (batch, arm, signal)]
                if not cell:
                    continue
                totals = [sum(int(r[c]) for r in cell) for c in columns]
                counted = sum(r["dead_root_shown"] == "True" for r in cell)
                lines.append([f"`{batch}` {arm} {signal}", len(cell), counted, *totals])
                if batch == rows[0]["batch"]:  # the sentence below is about one grid, not two added up
                    dead[arm, signal] = (counted, len(cell))
    by_signal = "; ".join(f"{arm} {signal} {n} of {of}" for (arm, signal), (n, of) in dead.items())
    return [
        "## What Sentry's Agents pages can count",
        (
            "Sentry's prebuilt Agents dashboard counts Agent Runs as spans with `gen_ai.operation.type:agent` and "
            "Tool Calls as spans with `gen_ai.operation.type:tool` (read in the dashboard's source, "
            "getsentry/sentry at de17df9; not read off a screen). Below, those spans among the ones Sentry's API "
            "returned for the runs in which a kill landed, next to the processes that ran and the refunds in the "
            "ledger afterwards. In arm C the refund call that is counted can be the restart's replay of a "
            "refund already made."
        ),
        (
            "A killed run is an Agent Run for Sentry only if its `invoke_agent` span got out, and that span ends "
            f"last. Killed runs of batch `{rows[0]['batch']}` for which it did: {by_signal}. Only a process that can "
            "still run code when the signal arrives gets it out, which here means arm C's SIGTERM handler."
        ),
        table(
            [
                "Batch and arm",
                "Landed kills",
                "Killed runs whose `invoke_agent` span is in Sentry",
                "Processes run",
                "Agent runs it can count",
                "Refunds in the ledger",
                "`issue_refund` calls it can count",
                "Spans marked as errors",
            ],
            lines,
        ),
    ]


def section_conversations() -> list[str]:
    """How Sentry's Conversations list shows the killed runs, from conversations.csv (`python -m lastgasp.views`)."""
    rows = saved_csv("conversations.csv")
    if not rows:
        return []
    lines = []
    for batch in {r["batch"]: None for r in rows}:
        for arm in ARMS:
            cell = [r for r in rows if (r["batch"], r["arm"]) == (batch, arm)]
            if not cell:
                continue
            found = [r for r in cell if r["listed"] == "True"]
            lines.append(
                [
                    f"`{batch}` {arm}",
                    len(cell),
                    sum(r["dead_run_sent_ai_span"] == "True" for r in cell),
                    len(found),
                    sum(r["shares_restarts_conversation"] == "False" for r in found),
                    sum(int(r["errors"]) > 0 for r in found),
                    sum(r["agent_named"] == "False" for r in found),
                    sum(int(r["intents_sent"]) > 0 for r in cell),
                    sum(int(r["intents_on_page"] or 0) > 0 for r in cell),
                ]
            )
    return [
        "## What the Conversations page lists",
        (
            "Read from the endpoint behind Explore > Agents > Conversations (not part of Sentry's documented API), "
            "one row of `conversations.csv` for each landed kill. A and B start a new conversation id in each "
            "process; C keeps it, so there the dead run and its restart are one conversation and the errors and "
            "agent name are those of the two together."
        ),
        table(
            [
                "Batch and arm",
                "Landed kills",
                "Dead run sent an AI span",
                "Listed",
                "of these, dead run on its own",
                "of these, with any error",
                "of these, with no agent name",
                "Dead run sent an intent span",
                "Intent span in that page's data",
            ],
            lines,
        ),
    ]


def section_pilot(grids: dict[str, list[dict]]) -> list[str]:
    """The first grid, run before there was a Sentry project, next to the published one."""
    if len(grids) < 2:
        return []
    lines = []
    for batch, rows in grids.items():
        after = {a: landed(rows, arm=a, kill=AFTER_MONEY) for a in ARMS}
        lines.append(
            [f"`{batch}`: no refund step or note", *arms_row("", after, lambda r: not visible(r))[1:]]
        )
        lines.append([f"`{batch}`: refunded twice", *arms_row("", after, twice)[1:]])
    return [
        "## The pilot, and the published runs",
        (
            "The pilot was the same grid, run before there was a Sentry project: nothing in it was forwarded. "
            "Runs in which the money had moved (K2 to K5)."
        ),
        table(["", *ARM_NAMES], lines),
    ]


def section_cron() -> list[str]:
    """The dead-run alert, from cron.csv (`python -m lastgasp.cron`)."""
    rows = saved_csv("cron.csv")
    if not rows:
        return []
    return [
        "## The dead-run alert",
        (
            "A Sentry Cron check-in around the run: `in_progress` before the first model call, `ok` after the last "
            "step, `max_runtime` 1 minute. A probe of its own, arm A, one run for each row. Sentry counts that "
            "minute from the start of the clock minute (read in its source, not measured here), so each run started "
            "at second 2 of one; a run started late in a minute has only the seconds that are left."
        ),
        table(
            [
                "Run",
                "What happened",
                "Check-ins that left",
                "Each attempt's check-in in Sentry",
                "Monitor issue events, before and after",
                f"Seconds from kill until a poll saw a new event (every {cron_poll_s()} s)",
            ],
            [
                [
                    f"`{r['run_id']}`",
                    what_happened(r),
                    r["check_ins_left"],
                    r["check_ins_in_sentry"] or "not read",
                    f"{r['issue_events_before'] or '?'} → {r['issue_events_after'] or '?'}",
                    new_event(r),
                ]
                for r in rows
            ],
        ),
        *silent_restarts(rows),
    ]


def what_happened(row: dict) -> str:
    cases = {
        "restart": "killed inside the refund, delivered again at once",
        "dead": "killed inside the refund, never restarted",
        "ok": "not killed",
    }
    said = cases[row["case"]] if row["killed_utc"] or row["case"] == "ok" else "meant to be killed, was not"
    return said + ("" if row["outcome"] == "ok" else f" ({row['outcome']})")


def silent_restarts(rows: list[dict]) -> list[str]:
    """Says when a restarted probe's dead attempt timed out and yet raised nothing, with what the ledger holds."""
    silent = [
        r
        for r in rows
        if r["case"] == "restart"
        and r["check_ins_in_sentry"].split()[:1] == ["timeout"]
        and new_event(r) == "no new event"
    ]
    if not silent:
        return []
    folders = {f.name: f for f in compare.runs("cron")}
    paid = [
        len(compare.load(folders[r["run_id"]])["truth"]["attempts"][-1]["after"]["ledger"]) for r in silent
    ]
    restarted = sum(r["case"] == "restart" for r in rows)
    said = (
        f"In {len(silent)} of {restarted} restarted runs Sentry marked the dead attempt's check-in `timeout` and added "
        f"no issue event: the restart's `ok` came first. Refunds in the ledger of those runs, for one ticket each: "
        f"{', '.join(map(str, paid))}."
    )
    return [said]


def new_event(row: dict) -> str:
    before, after = row["issue_events_before"], row["issue_events_after"]
    if before == "" or after == "":
        return "not read"
    if int(after) <= int(before):
        return "no new event"
    return row["s_kill_to_seen"] or "new event"


def cron_poll_s() -> int:
    from .cron import POLL_S  # imported here: cron.py imports this module

    return POLL_S


def sentry_agrees(rows: list[dict]) -> bool:
    """Every run the headline is read from is in compare.csv, with no span that left and is not in Sentry."""
    checked = {r["run_id"]: r for r in saved_csv("compare.csv")}
    read_from = landed(rows, arm="A", kill="K2", signal="SIGKILL")
    return bool(read_from) and all(
        r["run_id"] in checked and int(checked[r["run_id"]]["left_not_shown"]) == 0 for r in read_from
    )


def recorded_reasons() -> dict[str, str]:
    path = config.EVIDENCE / "shortfalls.json"
    return json.loads(path.read_text()) if path.exists() else {}


def shortfalls(rows: list[dict]) -> list[str]:
    """Cells with fewer landed kills than MINIMUM and no recorded reason."""
    reasons = recorded_reasons()
    found = []
    for arm in ARMS:
        for kill in KILL_POINTS:
            for signal in SIGNALS:
                n, cell = len(landed(rows, arm=arm, kill=kill, signal=signal)), f"{arm}-{kill}-{signal}"
                if n < MINIMUM and cell not in reasons:
                    found.append(f"{cell}: {n} landed kills, no reason recorded")
    return found


def write_csv(name: str, rows: list[dict]) -> None:
    if rows:
        with (config.EVIDENCE / name).open("w", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


def main() -> int:
    grids = {b: rows for b in GRID_BATCHES if (rows := load_rows(b))}
    if not grids:
        sys.exit("no grid runs saved yet")
    rows = next(iter(grids.values()))
    if "--check" in sys.argv:
        problems = shortfalls(rows)
        print("\n".join(problems) or f"every cell of {rows[0]['batch']} has at least {MINIMUM} landed kills")
        return int(bool(problems))
    probes = load_rows("probes")
    held_out = {b: found for b in HELD_OUT_BATCHES if (found := load_rows(b))}
    clean = load_rows("clean")
    write_csv("runs.csv", [r for grid in grids.values() for r in grid] + clean)
    write_csv("probes.csv", probes)
    write_csv("heldout.csv", [r for found in held_out.values() for r in found] + load_rows(heldout.CLEAN))
    parts = ["# Results", "Built by `uv run python -m lastgasp.report` from the saved runs. Do not edit."]
    parts += (
        section_top(rows)
        + section_shown()
        + section_counts()
        + section_conversations()
        + section_pilot(grids)
    )
    parts += section_held_out(held_out) if held_out else []
    parts += section_probes(probes, rows) + section_cron() + section_parts(rows) + section_price(rows, clean)
    parts += section_performance(rows[0]["batch"]) + section_seen(rows) + section_details(rows)
    (config.EVIDENCE / "RESULTS.md").write_text("\n\n".join(parts) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
