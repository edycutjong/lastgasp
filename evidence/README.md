# Evidence

One folder per run, `runs/<batch>/<run id>/`:

| File | What it holds |
|---|---|
| `envelopes.jsonl` | every envelope the recorder received, decompressed, with the time it arrived |
| `ended.jsonl` | every span that ended inside the worker, written to disk by the worker itself |
| `truth.json` | exit codes, the worker's own event log, and the ledger, the receipts and the refunds noted on the order after each attempt |

| Batch | Runs | What it is |
|---|---|---|
| `clean` | 8 | nobody kills the worker, main model: 5 of arm A, 3 of arm C |
| `clean-held-out` | 6 | the same on the second model: 3 of each arm; their median lengths time the held-out kills |
| `pilot` | see `RESULTS.md` | the kill grid: every arm, kill point and signal; arms A and B first, arm C after the fix was frozen |
| `probes` | 12 | arm C where the fix does not help: P1, P2, P3, and K2 with nobody listening at the DSN; 3 runs each |
| `held-out` | 16 | second model, killed from outside, arms A and C: 6 pre-drawn moments each, plus 4 retries after provider errors |
| `hand` | 7 | one SIGKILL at each of K1 to K5, one SIGTERM at K2, and one K4 run that never got to its kill point; a first look, not part of any published count |

`uv run python -m lastgasp.report` rebuilds `RESULTS.md`, `runs.csv`, `probes.csv` and `heldout.csv` from these folders.
`price.csv` holds the timings of `python -m lastgasp.price`. `heldout-provider-errors.txt` holds the provider's messages for the held-out
runs it refused, copied from the workers' error output, account id removed. `OBSERVATIONS.md` is written by hand: what stood out when
reading the traces, with run ids.

`uv run python -m lastgasp.check` with `spans`, `kills`, `kills pilot`, `fix` or `frozen` reads these files again;
`uv run python -m lastgasp.compare <batch>` prints one row per run.

`hand-A-K4-SIGKILL-1` never reached its kill point: the model finished without sending a receipt. The harness of that
moment still delivered the ticket a second time, so its second attempt says nothing about restarts. The harness no
longer does that, and the run stays here because the missing receipt is real.
