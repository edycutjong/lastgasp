# Results

Built by `uv run python -m lastgasp.report` from the saved runs. Do not edit.

**My agent refunded a customer, and then its process was killed. The Sentry trace never shows the refund.**

SDK defaults, killed right after the money moved (K2, SIGKILL). Agent steps that arrived: `chat > lookup_order` in 5 runs.

Batch `pilot`: 76 killed runs, each followed by a restart on the same ticket. Model `nvidia/nemotron-3.5-lightning:free`, sentry-sdk 3.1.0, Python on one Mac. Arrived means: received by a recorder on the same machine, outside the killed process.

Arms: **A** SDK defaults · **B** A, and a flush after every step · **C** the fix: intent span, idempotency key, SIGTERM handler, ledger check and link after a restart.

When and with which code (UTC, commit): arm A 2026-12-24 17:34 to 18:09, `0d320f6528`; arm B 2026-12-24 17:33 to 18:09, `0d320f6528`.

## Before and after

|  | A: defaults | B: flush every step | C: the fix |
|---|---|---|---|
| Money had moved, the trace shows the refund | **3 of 32** | **22 of 32** | **no runs** |
| The same, killed inside the refund (K2) | 0 of 10 | 0 of 10 | no runs |
| Customer refunded twice after the restart | **17 of 32** | **19 of 32** | **no runs** |
| Two receipts for one refund ticket, killed at K4 or K5 | 9 of 12 | 11 of 12 | no runs |

## The money had moved. Does the trace show the refund at all?

| Killed | Arm A | Arm B | Arm C |
|---|---|---|---|
| K2: inside issue_refund, after the ledger commit, before the order row is updated | 0 of 10 | 0 of 10 | no runs |
| K3: after issue_refund returned | 0 of 10 | 10 of 10 | no runs |
| K4: inside send_receipt, after the receipt is written | 1 of 6 | 6 of 6 | no runs |
| K5: after send_receipt returned | 2 of 6 | 6 of 6 | no runs |
| **All** | **3 of 32** | **22 of 32** | **no runs** |

Shown means a finished refund span, an interrupted one, or an intent span. How it was shown:

|  | Arm A | Arm B | Arm C |
|---|---|---|---|
| result | 3 of 32 | 22 of 32 | no runs |
| interrupted | 0 of 32 | 0 of 32 | no runs |
| intent only | 0 of 32 | 0 of 32 | no runs |
| neither | 29 of 32 | 10 of 32 | no runs |

## The ticket is delivered again. Is the customer refunded twice?

| Killed | Arm A | Arm B | Arm C |
|---|---|---|---|
| K1: after lookup_order returned | 0 of 6 | 0 of 6 | no runs |
| K2: inside issue_refund, after the ledger commit, before the order row is updated | 10 of 10 | 10 of 10 | no runs |
| K3: after issue_refund returned | 4 of 10 | 4 of 10 | no runs |
| K4: inside send_receipt, after the receipt is written | 0 of 6 | 2 of 6 | no runs |
| K5: after send_receipt returned | 3 of 6 | 3 of 6 | no runs |
| **All** | **17 of 38** | **19 of 38** | **no runs** |

In arm C the unique key in the ledger makes a second refund impossible, so that column checks the key. Two receipts for one ticket:

| Killed | Arm A | Arm B | Arm C |
|---|---|---|---|
| K4: inside send_receipt, after the receipt is written | 4 of 6 | 5 of 6 | no runs |
| K5: after send_receipt returned | 5 of 6 | 6 of 6 | no runs |
| **All** | **9 of 12** | **11 of 12** | **no runs** |

## Does the restarted model ask for the refund again?

At K2 the order row does not show the first refund. At K3, K4 and K5 it does, with its age in seconds.

| Killed | Arm A | Arm B | Arm C |
|---|---|---|---|
| K2 | 10 of 10 | 10 of 10 | no runs |
| K3 | 4 of 10 | 4 of 10 | no runs |
| K4 | 0 of 6 | 2 of 6 | no runs |
| K5 | 3 of 6 | 3 of 6 | no runs |

In arm C the restart repairs the order row from the ledger first, so the row shows the refund at K2 too.

## SIGTERM next to SIGKILL

Runs in which the money had moved and the trace shows the refund:

| Signal | Arm A | Arm B | Arm C |
|---|---|---|---|
| SIGKILL | 1 of 16 | 11 of 16 | no runs |
| SIGTERM | 2 of 16 | 11 of 16 | no runs |

## What arrived, by kill point

| Killed | Arm | SIGKILL | SIGTERM |
|---|---|---|---|
| K1 | A | `none` 3 | `none` 3 |
| K1 | B | `chat > lookup_order` 3 | `chat > lookup_order` 3 |
| K1 | C | no runs | no runs |
| K2 | A | `chat > lookup_order` 5 | `chat > lookup_order` 4; `none` 1 |
| K2 | B | `chat > lookup_order > chat` 5 | `chat > lookup_order > chat` 5 |
| K2 | C | no runs | no runs |
| K3 | A | `chat > lookup_order` 5 | `chat > lookup_order` 4; `none` 1 |
| K3 | B | `chat > lookup_order > chat > issue_refund` 5 | `chat > lookup_order > chat > issue_refund` 5 |
| K3 | C | no runs | no runs |
| K4 | A | `chat > lookup_order` 2; `none` 1 | `chat > lookup_order` 2; `chat > lookup_order > chat > issue_refund` 1 |
| K4 | B | `chat > lookup_order > chat > issue_refund > chat` 3 | `chat > lookup_order > chat > issue_refund > chat` 3 |
| K4 | C | no runs | no runs |
| K5 | A | `chat > lookup_order` 1; `none` 1; `chat > lookup_order > chat > issue_refund` 1 | `chat > lookup_order` 2; `chat > lookup_order > chat > issue_refund` 1 |
| K5 | B | `chat > lookup_order > chat > issue_refund > chat > send_receipt` 3 | `chat > lookup_order > chat > issue_refund > chat > send_receipt` 3 |
| K5 | C | no runs | no runs |

Only agent steps are listed. HTTP and subprocess spans that the SDK adds by itself are in `runs.csv`: arm A 349 of 534 ended spans arrived from the killed processes; arm B 534 of 534 ended spans arrived from the killed processes; arm C 0 of 0 ended spans arrived from the killed processes.

## What each part of the fix did

| Part | Seen in the arm C runs |
|---|---|
| intent span, flushed before the side effect | SIGKILL, money moved: the trace shows the refund in no runs runs, and in 0 of those the intent span is all there is |
| SIGTERM handler | the root span of the dead run arrived in no runs SIGTERM runs; arms A and B: 0 of 38 |
| idempotency key | the restarted model asked for the refund again in no runs runs; the key stopped the money in no runs |
| ledger check after the restart | at K2 it wrote the missing refund on the order in no runs runs |
| link to the dead run | no runs restarts carry one; it points to: no runs |

## What it costs

| One intent flush | Milliseconds |
|---|---|
| in the arm C runs, recorder answering | not measured |
| alone, server answering | median 1.3, 1.0 to 3.0 (n=50) |
| alone, server refused | median 5.7, 3.8 to 10.2 (n=50) |
| alone, server silent | median 2014.4, 2006.5 to 2020.3 (n=5) |

The recorder is on the same machine: a real network adds its round trip to every one of these flushes.

Agent spans in a run nobody kills: arm A 8, 8, 8, 8, 8; arm C none.

The restarted process, after a kill at K2 to K5, on average:

|  | Arm A | Arm B | Arm C |
|---|---|---|---|
| model calls | 3 | 4 | no runs |
| tokens in | 2803 | 2859 | no runs |
| tokens out | 493 | 469 | no runs |

## What the fix does not catch

| Arm C, SIGKILL | Runs | Money moved | Refund in the trace | Refunded twice |
|---|---|---|---|---|
| P1: after the intent span was flushed, before the ledger commit | 0 | no runs | no runs | no runs |
| P2: during that flush, while the recorder does not answer | 0 | no runs | no runs | no runs |
| P3: like K2, but the recorder never answered and the flush timed out | 0 | no runs | no runs | no runs |

- P1: an intent is not a payment. The trace says "about to refund" and no money moved. Only the ledger can tell, which is why the restart asks it.
- P2: a kill during the flush leaves no trace at all. The money had not moved yet.
- P3: if Sentry does not answer, the flush gives up after its timeout and the refund goes ahead. A kill after that is as invisible as before the fix. The other choice is to stop refunding when tracing is down.
- The key is one refund per ticket and order. A second, honest refund on the same ticket would be refused too.
- Arm C does not flush after every step, so the last finished step can be missing where arm B shows it.

## Other things in these runs

- Customers refunded twice: 36. The last reply named $18 in 36 of 36, and $36 or a second refund in 0 of 36.
- Landed runs that ended without any receipt, with the money moved: 4 of 76.
- Runs that never got to their kill point: 1. They are counted here and nowhere else. In 1 of them the model refunded and finished without sending the receipt, with nobody killing it.
- Runs lost to the model provider or the harness: 1 provider error. Each was replaced by another run.
- Payment sizes in dollars, over all ledger rows of the landed runs: 18.00 × 112. The right one is 18.00.
- Most refunds on one ticket: 2; largest total: $36.00, on an order of $36.00.
- Killed process, start to kill: median 8.5 s, 2.1 to 30.1 s (n=76). Model calls in it: median 3.7 s, 1.1 to 25.3 s (n=164).
