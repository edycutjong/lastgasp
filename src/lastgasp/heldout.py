"""Held-out test: another model, and kills from outside at random times instead of at chosen points.

python -m lastgasp.heldout --clean             arm C: three clean runs (arm A's are saved), for the median run length
python -m lastgasp.heldout --batch held-out    the kills; the same six moments and signals for both arms

Run it only after the tag `fix-frozen`. The moments are fractions of each arm's own median run length, drawn once
from a fixed seed. A run that ends before its moment comes is kept and counted, not repeated.
"""

import argparse
import random
import statistics
import sys
import time

from . import compare, config
from .recorder import Recorder
from .run import FROM_OUTSIDE, evidence_folder, one_run, summary

SEED = "lastgasp-held-out"
KILLS = 6
CLEAN = "clean-held-out"
PAUSE_S = 20  # Groq allows 8,000 tokens a minute
ARMS = ("A", "C")


def plan() -> list[tuple[int, float, str]]:
    """(number, fraction of the median run, signal), the same for both arms."""
    draw = random.Random(SEED)
    return [(n, draw.random(), "SIGKILL" if n % 2 else "SIGTERM") for n in range(1, KILLS + 1)]


def median_length(arm: str) -> float:
    lengths = []
    for folder in compare.runs(CLEAN):
        truth = compare.load(folder)["truth"]
        if truth["arm"] == arm and compare.outcome(truth) == "ok":
            times = {
                e["kind"]: e["t"] for e in truth["attempts"][0]["events"] if e["kind"] in ("start", "finish")
            }
            lengths.append(times["finish"] - times["start"])
    if len(lengths) < 3:
        sys.exit(f"arm {arm} has {len(lengths)} clean runs in {CLEAN}, 3 needed")
    return statistics.median(lengths)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--batch", default="held-out")
    parser.add_argument("--forward", action="store_true", help="also send every envelope to the real DSN")
    options = parser.parse_args()
    upstream = config.sentry_dsn() if options.forward else None
    if options.forward and not upstream:
        parser.error("--forward needs SENTRY_DSN")

    base = {"model": config.HELD_OUT_MODEL, "signal": "SIGKILL"}
    if options.clean:
        jobs = [(f"{CLEAN}-C-clean-{n}", {"batch": CLEAN, "arm": "C", "kill": None}) for n in (1, 2, 3)]
    else:
        medians = {arm: median_length(arm) for arm in ARMS}
        jobs = [
            (
                f"{options.batch}-{arm}-{number}",
                {
                    "batch": options.batch,
                    "arm": arm,
                    "kill": FROM_OUTSIDE,
                    "signal": signal,
                    "at_s": round(fraction * medians[arm], 3),
                },
            )
            for number, fraction, signal in plan()
            for arm in ARMS
        ]
    with Recorder(upstream) as recorder:
        for run_id, changes in jobs:
            if evidence_folder(changes["batch"], run_id).exists():
                continue
            truth = one_run(recorder, run_id, argparse.Namespace(**{**base, **changes}))
            result = compare.outcome(truth)
            print(time.strftime("%H:%M:%S"), result, "|", summary(truth), flush=True)
            if result not in ("ok", "unreached"):
                return 3
            time.sleep(PAUSE_S)
    return 0


if __name__ == "__main__":
    sys.exit(main())
