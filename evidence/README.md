# Evidence

One folder per run, `runs/<batch>/<run id>/`:

| File | What it holds |
|---|---|
| `envelopes.jsonl` | every envelope the recorder received, decompressed, with the time it arrived |
| `ended.jsonl` | every span that ended inside the worker, written to disk by the worker itself |
| `truth.json` | exit codes, the worker's own event log, and the ledger, the receipts and the refunds noted on the order after each attempt |

| Batch | Runs | What it is |
|---|---|---|
| `published` | 116 | **the published grid**: the same kill grid with every envelope also forwarded to a real Sentry project, all arms mixed. 114 landed kills, 1 run that never reached its kill point, 1 provider error |
| `cron` | 6 | the dead-run alert probe (arm A in a Sentry Cron check-in): restarted, never restarted, not killed; 2 runs each |
| `clean` | 8 | nobody kills the worker, main model: 5 of arm A, 3 of arm C |
| `clean-held-out` | 6 | the same on the second model: 3 of each arm; their median lengths time the held-out kills |
| `pilot` | see `RESULTS.md` | the kill grid run before there was a Sentry project, not forwarded; arms A and B first, arm C after the fix was frozen |
| `probes` | 12 | arm C where the fix does not help: P1, P2, P3, and K2 with nobody listening at the DSN; 3 runs each |
| `held-out` | 16 | second model, killed from outside, arms A and C: 6 pre-drawn moments each, plus 4 retries after provider errors |
| `held-out-forwarded` | 8 | the same held-out kills again, forwarded to Sentry: the first 3 of the 6 moments for each arm, plus 2 runs stopped by the provider's daily limit |
| `demo` | 9 | every run recorded for the demo video, shown or not: 6 of setup A, 3 of setup C, all killed at K2 with SIGKILL. Not part of any published count; see below |
| `hand` | 7 | one SIGKILL at each of K1 to K5, one SIGTERM at K2, and one K4 run that never got to its kill point; a first look, not part of any published count |

`uv run python -m lastgasp.report` rebuilds `RESULTS.md`, `runs.csv`, `probes.csv` and `heldout.csv` from these folders.
Four more files are read back from Sentry, so they need the project's DSN and a read token: `compare.csv`
(`python -m lastgasp.shown`: spans that left next to spans Sentry returns, run by run), `conversations.csv`
(`python -m lastgasp.views`: how the Conversations list shows each killed run), `cron.csv` (`python -m lastgasp.cron`),
and `issues.csv` (`python -m lastgasp.issues`: the project's issues and their event counts). `report` turns the first
three into their sections of `RESULTS.md` without any key. No organisation name is in any of them; the short ids in
`issues.csv` begin with the project's name.

`price.csv` holds the timings of `python -m lastgasp.price`. `heldout-provider-errors.txt` holds the provider's messages for the held-out
runs it refused, copied from the workers' error output, account id removed. `OBSERVATIONS.md` is written by hand: what stood out when
reading the traces, with run ids.

`uv run python -m lastgasp.check` with `spans`, `kills`, `kills pilot`, `fix` or `frozen` reads these files again;
`uv run python -m lastgasp.compare <batch>` prints one row per run.

`hand-A-K4-SIGKILL-1` never reached its kill point: the model finished without sending a receipt. The harness of that
moment still delivered the ticket a second time, so its second attempt says nothing about restarts. The harness no
longer does that, and the run stays here because the missing receipt is real.

## The demo video

The video shows two of the nine runs in `runs/demo/`: `A-5` and `C-2`. Each folder also holds what its two terminals
showed, as asciinema recordings (`left.cast`: `lastgasp.live`, `right.cast`: `lastgasp.live ledger`; `asciinema play
left.cast` plays one), and `sync.json`, the clock time at which each recording starts. The video draws these recordings
character by character (without the `^C` that ends `right.cast`), and speeds up or pauses them where its label says so.
It starts each one partway through the typed command, and it leaves `C-2` before that run's last model call returns, so
the reply to that customer is in `C-2/left.cast` and not in the video.
The colours, fonts, text sizes, headings, marks and bars are the video's own, and so is the struck-out $18.00; the words
under it are the tool's answer in `C-2/ended.jsonl`. The two Sentry pages show runs of batch `published`.

All 6 runs of setup A refunded twice, and in none of them did the killed process's trace show its refund (the second
refund does show, in the trace of the new process). In 3 of the 6 (`A-3`, `A-4`, `A-6`) no model call and no tool call
had been sent before the kill (`A-6` had sent 8 small subprocess spans). `A-5` was picked because one batch did get out,
as in the trace pictures of the post, and because its last answer says "One refund". All 3 runs of setup C refunded once
and left the note. `C-2` was picked because its second process asks for the refund again, so that the payment key can be
seen at work; in `C-1` it did not ask. `sentry.csv` compares the nine runs with what Sentry returned: 268 spans left,
268 came back. It was made once with the functions of `lastgasp.shown`; no command rewrites it (do not run
`lastgasp.shown demo`: it would replace `compare.csv`). The `+changes` in the `code` field of each `truth.json` is the
live view itself, not committed yet at that moment; the agent's code had no changes.
