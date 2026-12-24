# Evidence

One folder per run, `runs/<batch>/<run id>/`:

| File | What it holds |
|---|---|
| `envelopes.jsonl` | every envelope the recorder received, decompressed, with the time it arrived |
| `ended.jsonl` | every span that ended inside the worker, written to disk by the worker itself |
| `truth.json` | exit codes, the worker's own event log, and the ledger, the receipts and the refunds noted on the order after each attempt |

| Batch | Runs | What it is |
|---|---|---|
| `clean` | 5 | nobody kills the worker, main model |
| `clean-held-out` | 3 | the same on the second model |
| `hand` | 7 | one SIGKILL at each of K1 to K5, one SIGTERM at K2, and one K4 run that never got to its kill point; a first look, not part of any published count |

`uv run python -m lastgasp.check spans` and `uv run python -m lastgasp.check kills` read these files again;
`uv run python -m lastgasp.compare <batch>` prints one row per run.

`hand-A-K4-SIGKILL-1` never reached its kill point: the model finished without sending a receipt. The harness of that
moment still delivered the ticket a second time, so its second attempt says nothing about restarts. The harness no
longer does that, and the run stays here because the missing receipt is real.
