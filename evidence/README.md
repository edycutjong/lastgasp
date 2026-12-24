# Evidence

One folder per run, `runs/<batch>/<run id>/`:

| File | What it holds |
|---|---|
| `envelopes.jsonl` | every envelope the recorder received, decompressed, with the time it arrived |
| `ended.jsonl` | every span that ended inside the worker, written to disk by the worker itself |
| `truth.json` | exit codes, the worker's own event log, and the ledger, receipts and order row after each attempt |

| Batch | Runs | What it is |
|---|---|---|
| `clean` | 5 | nobody kills the worker, main model |
| `clean-held-out` | 3 | the same on the second model |
| `hand` | 7 | one kill per point, compared by hand; not part of any published count |

`python -m lastgasp.check spans` and `python -m lastgasp.check kills` read these files again.

`hand-A-K4-SIGKILL-1` never reached its kill point: the model finished without sending a receipt. The harness of that
moment still delivered the ticket a second time, so its second attempt says nothing about restarts. The harness no
longer does that, and the run stays here because the missing receipt is real.
