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
MINIMUM = 3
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
    lists = Counter(r["steps_arrived"] for r in landed(rows, arm="A", kill="K2", signal="SIGKILL"))
    top = lists.most_common(2)
    if not top or (len(top) == 2 and top[0][1] == top[1][1]):
        return HEADLINES["other"], lists
    if top[0][0] == "none":
        return HEADLINES["none"], lists
    if top[0][0].endswith("chat") and top[0][0].count("chat") == 2:
        return HEADLINES["one step"], lists
    return HEADLINES["other"], lists


def by_point(rows: list[dict], points: tuple, test, total: str = "**All**") -> str:
    lines = [
        [f"{p}: {KILL_POINTS[p]}", *(share(landed(rows, arm=a, kill=p), test) for a in ARMS)] for p in points
    ]
    lines.append([total, *(f"**{share(landed(rows, arm=a, kill=points), test)}**" for a in ARMS)])
    return table(["Killed", *(f"Arm {a}" for a in ARMS)], lines)


def counted(values) -> str:
    return "; ".join(f"`{v}` {n}" for v, n in Counter(values).most_common()) or "no runs"


def spread(values: list[float], unit: str = "") -> str:
    if not values:
        return "not measured"
    return f"median {statistics.median(values):.1f}{unit}, {min(values):.1f} to {max(values):.1f}{unit} (n={len(values)})"


def section_grid(rows: list[dict]) -> list[str]:
    after = {a: landed(rows, arm=a, kill=AFTER_MONEY) for a in ARMS}
    sentence, lists = headline(rows)
    good = landed(rows)
    first = rows[0]
    parts = [
        f"**My agent refunded a customer, and then its process was killed. {sentence}**",
        (
            f"SDK defaults, killed right after the money moved (K2, SIGKILL). Agent steps that arrived: "
            f"{'; '.join(f'`{k}` in {n} runs' for k, n in lists.most_common())}."
        ),
        (
            "Why: a span is sent only after it ends, in batches about every 5 seconds. In these runs the model call that "
            "asked for the refund had ended "
            f"{spread([r['ms_last_chat_to_kill'] for r in landed(rows, arm='A', kill='K2')], ' ms')} before the kill, "
            "at K2 in arm A, both signals. The decision and the refund share the batch that was never sent."
        ),
        (
            f"Batch `{first['batch']}`: {len(good)} killed runs, each followed by a restart on the same ticket. Model "
            f"`{first['model']}`, sentry-sdk {first['sentry_sdk']}, Python on one Mac. Arrived means: received by a "
            f"recorder on the same machine, outside the killed process."
        ),
        "Arms: " + " · ".join(f"**{a}** {text}" for a, text in ARMS.items()) + ".",
        "When and with which code (UTC, commit): "
        + "; ".join(
            f"arm {a} {min(r['started_utc'] for r in mine)[:16]} to {max(r['started_utc'] for r in mine)[11:16]}, "
            f"{', '.join(sorted({f'`{r["code"]}`' for r in mine}))}"
            for a in ARMS
            if (mine := [r for r in rows if r["arm"] == a])
        )
        + ".",
        "## Before and after",
        table(
            ["", "A: defaults", "B: flush every step", "C: the fix"],
            [
                [
                    "Money had moved, the trace shows the refund",
                    *(f"**{share(after[a], visible)}**" for a in ARMS),
                ],
                [
                    'of these, only as an intent: "about to refund"',
                    *(
                        f"{sum(r['trace_refund'] == 'intent only' for r in after[a])} of {sum(map(visible, after[a]))}"
                        for a in ARMS
                    ),
                ],
                [
                    "Killed inside the refund (K2), the trace shows it",
                    *(share(landed(after[a], kill="K2"), visible) for a in ARMS),
                ],
                [
                    "Customer refunded twice after the restart",
                    *(f"**{share(after[a], twice)}**" for a in ARMS),
                ],
                [
                    "Two receipts for one ticket, killed at K4 or K5",
                    *(share(landed(after[a], kill=AFTER_RECEIPT), lambda r: r["receipts"] > 1) for a in ARMS),
                ],
            ],
        ),
        "## The money had moved. Does the trace show the refund at all?",
        by_point(rows, AFTER_MONEY, visible),
        "Shown means a finished refund span, an interrupted one, or an intent span. How it was shown:",
        table(
            ["", *(f"Arm {a}" for a in ARMS)],
            [
                [kind, *(share(after[a], lambda r, k=kind: r["trace_refund"] == k) for a in ARMS)]
                for kind in SHOWN
            ],
        ),
        "## The ticket is delivered again. Is the customer refunded twice?",
        by_point(rows, tuple(KILL_POINTS), twice),
        (
            "In arm C the unique key in the ledger makes a second refund impossible, so that column checks the key. "
            "Two receipts for one ticket:"
        ),
        by_point(rows, AFTER_RECEIPT, lambda r: r["receipts"] > 1),
        "## Does the restarted model ask for the refund again?",
        "At K2 the order row does not show the first refund. At K3, K4 and K5 it does, with its age in seconds.",
        table(
            ["Killed", *(f"Arm {a}" for a in ARMS)],
            [
                [p, *(share(landed(rows, arm=a, kill=p), lambda r: r["restart_refund_calls"]) for a in ARMS)]
                for p in AFTER_MONEY
            ],
        ),
        "In arm C the restart repairs the order row from the ledger first, so the row shows the refund at K2 too.",
        "## SIGTERM next to SIGKILL",
        "Runs in which the money had moved and the trace shows the refund:",
        table(
            ["Signal", *(f"Arm {a}" for a in ARMS)],
            [[s, *(share(landed(after[a], signal=s), visible) for a in ARMS)] for s in SIGNALS],
        ),
        "## What arrived, by kill point",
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
        "Only agent steps are listed. HTTP and subprocess spans that the SDK adds by itself are in `runs.csv`: "
        + "; ".join(
            f"arm {a} {sum(r['spans_arrived'] for r in landed(rows, arm=a))} of "
            f"{sum(r['spans_ended'] for r in landed(rows, arm=a))} ended spans arrived from the killed processes"
            for a in ARMS
        )
        + ".",
    ]
    return parts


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
                f"SIGKILL, money moved: the trace shows the refund in {share(hard, visible)} runs, and in "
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
            f"Runs that never got to their kill point: {len(missed)}. They are counted here and nowhere else. In "
            f"{sum(r['money_moved'] and not r['receipt_written'] for r in missed)} of them the model refunded and "
            "finished without sending the receipt, with nobody killing it."
        ),
        (
            "Runs lost to the model provider or the harness: "
            f"{', '.join(f'{n} {what}' for what, n in bad.items()) or 'none'}. Each was replaced by another run."
        ),
        (
            "Payment sizes in dollars, over all ledger rows of the landed runs: "
            f"{', '.join(f'{k} × {n}' for k, n in amounts.most_common())}. The right one is 18.00."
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
    return ["## Other things in these runs", "\n".join(f"- {note}" for note in notes)]


def section_probes(rows: list[dict]) -> list[str]:
    lines = []
    for point, text in PROBES.items():
        cell = landed(rows, kill=point)
        lines.append(
            [
                f"{point}: {text}",
                len(cell),
                share(cell, lambda r: r["money_moved"]),
                counted(r["trace_refund"] for r in cell),
                share(cell, lambda r: r["decide_money_moved"] is True),
                share(cell, twice),
            ]
        )
    limits = [
        (
            '- P1: an intent is not a payment. The trace says "about to refund" and no money moved. Only the '
            "ledger can tell, which is why the restart asks it."
        ),
        "- P2: a kill during the flush leaves no trace at all. The money had not moved yet.",
        (
            "- P3: if Sentry does not answer, the flush gives up after its timeout and the refund goes ahead. A "
            "kill after that is as invisible as before the fix; only the restart finds the money. The other choice is to stop refunding when "
            "tracing is down."
        ),
        (
            "- The key is one refund per ticket and order. A second, honest refund on the same ticket would be "
            "refused too."
        ),
        "- Arm C does not flush after every step, so the last finished step can be missing where arm B shows it.",
    ]
    return [
        "## What the fix does not catch",
        table(
            [
                "Arm C, SIGKILL",
                "Runs",
                "Money moved",
                "Refund in the trace",
                "The restart's `decide` span says it moved",
                "Refunded twice",
            ],
            lines,
        ),
        "\n".join(limits),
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
            ],
        ),
        "The recorder is on the same machine: a real network adds its round trip to every one of these flushes.",
        f"Agent spans in a run nobody kills: arm A {spans('A')}; arm C {spans('C')}.",
        "The restarted process, after a kill at K2 to K5, on average:",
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


def section_held_out(batches: dict[str, list[dict]]) -> list[str]:
    parts = [
        "## Held-out test",
        (
            f"A second model, `{config.MODELS[config.HELD_OUT_MODEL].model}`, killed from outside at random moments that "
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
                    share(moved, visible),
                    share(moved, twice),
                ]
            )
        header = ["Arm", "Kills landed", "Finished first", "Any span arrived", "Money had moved"]
        parts += [
            f"Batch `{batch}`, {heldout.KILLS} moments for each arm:",
            table([*header, "of these, refund in the trace", "of these, refunded twice"], lines),
            table(
                [
                    "Run",
                    "Signal",
                    "Second",
                    "Landed in",
                    "Money moved",
                    "Steps that arrived",
                    "Refunds in the ledger",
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
        parts += [f"Short of the plan: {why}" for cell, why in recorded_reasons().items() if cell == batch]
    return parts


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
    parts += section_grid(rows) + section_parts(rows)
    parts += section_held_out(held_out) if held_out else []
    parts += section_price(rows, clean) + section_probes(probes) + section_seen(rows)
    (config.EVIDENCE / "RESULTS.md").write_text("\n\n".join(parts) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
