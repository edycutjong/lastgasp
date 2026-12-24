"""Run the kill grid: every arm, every kill point, both signals, in a shuffled order.

python -m lastgasp.grid --batch pilot --arms A,B --runs 3

It can be stopped and started again: saved runs are kept and only the missing ones are done. A cell is full when
enough kills have landed. A run in which the model never reached the kill point, or the provider failed, stays saved
under its own number, is counted in the results, and another run takes its place (at most EXTRA_TRIES per cell).
"""

import argparse
import itertools
import random
import sys
import time

from . import compare, config
from .agent import ARMS, KILL_POINTS
from .recorder import Recorder
from .run import evidence_folder, one_run, summary

SIGNALS = ("SIGKILL", "SIGTERM")
AT_THE_REFUND = ("K2", "K3")
EXTRA_TRIES = 6
PAUSE_AFTER_ERROR_S = 30
ERRORS_IN_A_ROW = 4


def outcomes(batch: str, arm: str, kill: str, signal: str) -> list[str]:
    """What became of each saved run of one cell, in order."""
    found = []
    for number in itertools.count(1):
        folder = evidence_folder(batch, f"{batch}-{arm}-{kill}-{signal}-{number}")
        if not (folder / "truth.json").exists():
            return found
        found.append(compare.outcome(compare.load(folder)["truth"]))


def shuffled_cells(arms: list[str], batch: str, number: int) -> list[tuple[str, str, str]]:
    cells = list(itertools.product(arms, KILL_POINTS, SIGNALS))
    random.Random(f"{batch}-{number}").shuffle(cells)
    return cells


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", required=True)
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--runs", type=int, default=3, help="landed kills per cell")
    parser.add_argument("--at-refund", type=int, help="landed kills per cell at K2 and K3 (default: --runs)")
    parser.add_argument("--model", choices=list(config.MODELS), default=config.MAIN_MODEL)
    parser.add_argument("--forward", action="store_true", help="also send every envelope to the real DSN")
    options = parser.parse_args()
    at_refund = options.at_refund or options.runs
    upstream = config.sentry_dsn() if options.forward else None
    if options.forward and not upstream:
        parser.error("--forward needs SENTRY_DSN")

    errors = 0
    with Recorder(upstream) as recorder:
        for number in range(1, max(options.runs, at_refund) + 1):
            for arm, kill, signal in shuffled_cells(options.arms.split(","), options.batch, number):
                wanted = min(number, at_refund if kill in AT_THE_REFUND else options.runs)
                while True:
                    done = outcomes(options.batch, arm, kill, signal)
                    if done.count("ok") >= wanted or len(done) >= wanted + EXTRA_TRIES:
                        break
                    run_id = f"{options.batch}-{arm}-{kill}-{signal}-{len(done) + 1}"
                    cell = {"batch": options.batch, "arm": arm, "kill": kill, "signal": signal}
                    truth = one_run(recorder, run_id, argparse.Namespace(**cell, model=options.model))
                    result = compare.outcome(truth)
                    print(time.strftime("%H:%M:%S"), result, "|", summary(truth), flush=True)
                    errors = errors + 1 if result not in ("ok", "unreached") else 0
                    if errors >= ERRORS_IN_A_ROW:
                        print(f"stopped after {errors} failed runs in a row; start again later", flush=True)
                        return 3
                    if errors:
                        time.sleep(PAUSE_AFTER_ERROR_S)
    return 0


if __name__ == "__main__":
    sys.exit(main())
