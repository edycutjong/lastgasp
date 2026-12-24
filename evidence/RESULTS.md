# Results

Built by `uv run python -m lastgasp.report` from the saved runs. Do not edit.

**My agent refunded a customer, and then its process was killed. The Sentry trace never shows the refund.**

SDK defaults, killed right after the money moved (K2, SIGKILL). Agent steps that arrived: `chat > lookup_order` in 5 runs.

Why: a span is sent only after it ends, in batches about every 5 seconds. In these runs the model call that asked for the refund had ended median 1.3 ms, 0.9 to 2.0 ms (n=10) before the kill, at K2 in arm A, both signals. The decision and the refund share the batch that was never sent.

Batch `pilot`: 114 killed runs, each followed by a restart on the same ticket. Model `nvidia/nemotron-3.5-lightning:free`, sentry-sdk 3.1.0, Python on one Mac. Arrived means: received by a recorder on the same machine, outside the killed process.

Arms: **A** SDK defaults · **B** A, and a flush after every step · **C** the fix: intent span, idempotency key, SIGTERM handler, ledger check and link after a restart.

When and with which code (UTC, commit): arm A 2026-12-24 17:34 to 18:09, `0d320f6528`; arm B 2026-12-24 17:33 to 18:09, `0d320f6528`; arm C 2026-12-24 18:10 to 18:29, `5194098e8f`.

## Before and after

|  | A: defaults | B: flush every step | C: the fix |
|---|---|---|---|
| Money had moved, the trace shows the refund | **3 of 32** | **22 of 32** | **32 of 32** |
| of these, only as an intent: "about to refund" | 0 of 3 | 0 of 22 | 10 of 32 |
| Killed inside the refund (K2), the trace shows it | 0 of 10 | 0 of 10 | 10 of 10 |
| Customer refunded twice after the restart | **17 of 32** | **19 of 32** | **0 of 32** |
| Two receipts for one ticket, killed at K4 or K5 | 9 of 12 | 11 of 12 | 0 of 12 |

## The money had moved. Does the trace show the refund at all?

| Killed | Arm A | Arm B | Arm C |
|---|---|---|---|
| K2: inside issue_refund, after the ledger commit, before the order row is updated | 0 of 10 | 0 of 10 | 10 of 10 |
| K3: after issue_refund returned | 0 of 10 | 10 of 10 | 10 of 10 |
| K4: inside send_receipt, after the receipt is written | 1 of 6 | 6 of 6 | 6 of 6 |
| K5: after send_receipt returned | 2 of 6 | 6 of 6 | 6 of 6 |
| **All** | **3 of 32** | **22 of 32** | **32 of 32** |

Shown means a finished refund span, an interrupted one, or an intent span. How it was shown:

|  | Arm A | Arm B | Arm C |
|---|---|---|---|
| result | 3 of 32 | 22 of 32 | 17 of 32 |
| interrupted | 0 of 32 | 0 of 32 | 5 of 32 |
| intent only | 0 of 32 | 0 of 32 | 10 of 32 |
| neither | 29 of 32 | 10 of 32 | 0 of 32 |

## The ticket is delivered again. Is the customer refunded twice?

| Killed | Arm A | Arm B | Arm C |
|---|---|---|---|
| K1: after lookup_order returned | 0 of 6 | 0 of 6 | 0 of 6 |
| K2: inside issue_refund, after the ledger commit, before the order row is updated | 10 of 10 | 10 of 10 | 0 of 10 |
| K3: after issue_refund returned | 4 of 10 | 4 of 10 | 0 of 10 |
| K4: inside send_receipt, after the receipt is written | 0 of 6 | 2 of 6 | 0 of 6 |
| K5: after send_receipt returned | 3 of 6 | 3 of 6 | 0 of 6 |
| **All** | **17 of 38** | **19 of 38** | **0 of 38** |

In arm C the unique key in the ledger makes a second refund impossible, so that column checks the key. Two receipts for one ticket:

| Killed | Arm A | Arm B | Arm C |
|---|---|---|---|
| K4: inside send_receipt, after the receipt is written | 4 of 6 | 5 of 6 | 0 of 6 |
| K5: after send_receipt returned | 5 of 6 | 6 of 6 | 0 of 6 |
| **All** | **9 of 12** | **11 of 12** | **0 of 12** |

## Does the restarted model ask for the refund again?

At K2 the order row does not show the first refund. At K3, K4 and K5 it does, with its age in seconds.

| Killed | Arm A | Arm B | Arm C |
|---|---|---|---|
| K2 | 10 of 10 | 10 of 10 | 5 of 10 |
| K3 | 4 of 10 | 4 of 10 | 4 of 10 |
| K4 | 0 of 6 | 2 of 6 | 2 of 6 |
| K5 | 3 of 6 | 3 of 6 | 2 of 6 |

In arm C the restart repairs the order row from the ledger first, so the row shows the refund at K2 too.

## SIGTERM next to SIGKILL

Runs in which the money had moved and the trace shows the refund:

| Signal | Arm A | Arm B | Arm C |
|---|---|---|---|
| SIGKILL | 1 of 16 | 11 of 16 | 16 of 16 |
| SIGTERM | 2 of 16 | 11 of 16 | 16 of 16 |

## What arrived, by kill point

| Killed | Arm | SIGKILL | SIGTERM |
|---|---|---|---|
| K1 | A | `none` 3 | `none` 3 |
| K1 | B | `chat > lookup_order` 3 | `chat > lookup_order` 3 |
| K1 | C | `none` 3 | `chat > lookup_order > invoke_agent` 3 |
| K2 | A | `chat > lookup_order` 5 | `chat > lookup_order` 4; `none` 1 |
| K2 | B | `chat > lookup_order > chat` 5 | `chat > lookup_order > chat` 5 |
| K2 | C | `chat > lookup_order > chat > intent issue_refund` 5 | `chat > lookup_order > chat > intent issue_refund > issue_refund > invoke_agent` 5 |
| K3 | A | `chat > lookup_order` 5 | `chat > lookup_order` 4; `none` 1 |
| K3 | B | `chat > lookup_order > chat > issue_refund` 5 | `chat > lookup_order > chat > issue_refund` 5 |
| K3 | C | `chat > lookup_order > chat > intent issue_refund` 5 | `chat > lookup_order > chat > intent issue_refund > issue_refund > invoke_agent` 5 |
| K4 | A | `chat > lookup_order` 2; `none` 1 | `chat > lookup_order` 2; `chat > lookup_order > chat > issue_refund` 1 |
| K4 | B | `chat > lookup_order > chat > issue_refund > chat` 3 | `chat > lookup_order > chat > issue_refund > chat` 3 |
| K4 | C | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt` 3 | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt > send_receipt > invoke_agent` 3 |
| K5 | A | `chat > lookup_order` 1; `none` 1; `chat > lookup_order > chat > issue_refund` 1 | `chat > lookup_order` 2; `chat > lookup_order > chat > issue_refund` 1 |
| K5 | B | `chat > lookup_order > chat > issue_refund > chat > send_receipt` 3 | `chat > lookup_order > chat > issue_refund > chat > send_receipt` 3 |
| K5 | C | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt` 3 | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt > send_receipt > invoke_agent` 3 |

Only agent steps are listed. HTTP and subprocess spans that the SDK adds by itself are in `runs.csv`: arm A 349 of 534 ended spans arrived from the killed processes; arm B 534 of 534 ended spans arrived from the killed processes; arm C 580 of 605 ended spans arrived from the killed processes.

## What each part of the fix did

| Part | Seen in the arm C runs |
|---|---|
| intent span, flushed before the side effect | SIGKILL, money moved: the trace shows the refund in 16 of 16 runs, and in 10 of those the intent span is all there is |
| SIGTERM handler | the root span of the dead run arrived in 19 of 19 SIGTERM runs; arms A and B: 0 of 38 |
| idempotency key | the restarted model asked for the refund again in 13 of 32 runs; the key stopped the money in 13 of 13 |
| ledger check after the restart | at K2 it wrote the missing refund on the order in 10 of 10 runs |
| link to the dead run | 38 of 38 restarts carry one; it points to: `intent issue_refund` 20; `intent send_receipt` 12; `a span that never arrived` 3; `invoke_agent` 3 |

## Held-out test

A second model, `openai/gpt-oss-20b`, killed from outside at random moments that were drawn before the runs, after the fix was frozen (tag `fix-frozen`). The same moments and signals for both arms, as fractions of each arm's median run.

Batch `held-out`, 6 moments for each arm:

| Arm | Kills landed | Finished first | Any span arrived | Money had moved | of these, refund in the trace | of these, refunded twice |
|---|---|---|---|---|---|---|
| A | 6 | 0 | 0 of 6 | 2 | 0 of 2 | 1 of 2 |
| C | 5 | 0 | 4 of 5 | 3 | 3 of 3 | 0 of 3 |

| Run | Signal | Second | Landed in | Money moved | Steps that arrived | Refunds in the ledger |
|---|---|---|---|---|---|---|
| A-1 | SIGKILL | 0.701 | model call 2 | no | `none` | 1 |
| A-2 | SIGTERM | 1.082 | model call 3 (provider error, not counted) | yes | `none` | 1 |
| A-2-retry-1 | SIGTERM | 1.082 | model call 2 | no | `none` | 1 |
| A-3 | SIGKILL | 0.409 | model call 1 | no | `none` | 1 |
| A-4 | SIGTERM | 0.681 | model call 2 | no | `none` | 1 |
| A-5 | SIGKILL | 1.143 | model call 3 | yes | `none` | 2 |
| A-6 | SIGTERM | 0.922 | model call 3 | yes | `none` | 1 |
| C-1 | SIGKILL | 0.879 | model call 3 | yes | `chat > lookup_order > chat > intent issue_refund` | 1 |
| C-2 | SIGTERM | 1.358 | model call 4 | yes | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt > send_receipt > invoke_agent` | 1 |
| C-3 | SIGKILL | 0.513 | model call 1 | no | `none` | 1 |
| C-4 | SIGTERM | 0.854 | model call 2 | no | `chat > lookup_order > invoke_agent` | 1 |
| C-5 | SIGKILL | 1.434 | model call 4 | yes | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt` | 1 |
| C-6 | SIGTERM | 1.157 | model call 3 (provider error, not counted) | yes | `chat > lookup_order > chat > intent issue_refund > issue_refund > invoke_agent` | 1 |
| C-6-retry-1 | SIGTERM | 1.157 |  (provider error, not counted) | no | `chat > invoke_agent` | 0 |
| C-6-retry-2 | SIGTERM | 1.157 |  (provider error, not counted) | no | `chat > invoke_agent` | 0 |
| C-6-retry-3 | SIGTERM | 1.157 |  (provider error, not counted) | no | `chat > invoke_agent` | 0 |

Short of the plan: moment 6 has no counted run in arm C. In `C-6` the kill landed and the trace arrived, but Groq's limit of 100 requests a day ran out during the restart; the three retries failed for the same reason.

## What it costs

| One intent flush | Milliseconds |
|---|---|
| in the arm C runs, recorder answering | median 3.0, 2.0 to 12.6 (n=97) |
| alone, server answering | median 1.3, 1.0 to 3.0 (n=50) |
| alone, server refused | median 5.7, 3.8 to 10.2 (n=50) |
| alone, server silent | median 2014.4, 2006.5 to 2020.3 (n=5) |

The recorder is on the same machine: a real network adds its round trip to every one of these flushes.

Agent spans in a run nobody kills: arm A 8, 8, 8, 8, 8; arm C 10, 10, 10.

The restarted process, after a kill at K2 to K5, on average:

|  | Arm A | Arm B | Arm C |
|---|---|---|---|
| model calls | 3.4 | 3.5 | 3.3 |
| tokens in | 2803 | 2859 | 2877 |
| tokens out | 493 | 469 | 623 |

## What the fix does not catch

| Arm C, SIGKILL | Runs | Money moved | Refund in the trace | The restart's `decide` span says it moved | Refunded twice |
|---|---|---|---|---|---|
| P1: after the intent span was flushed, before the ledger commit | 3 | 0 of 3 | `intent only` 3 | 0 of 3 | 0 of 3 |
| P2: during that flush, while the recorder does not answer | 3 | 0 of 3 | `neither` 3 | 0 of 3 | 0 of 3 |
| P3: like K2, but the recorder never answered and the flush timed out | 3 | 3 of 3 | `neither` 3 | 3 of 3 | 0 of 3 |

- P1: an intent is not a payment. The trace says "about to refund" and no money moved. Only the ledger can tell, which is why the restart asks it.
- P2: a kill during the flush leaves no trace at all. The money had not moved yet.
- P3: if Sentry does not answer, the flush gives up after its timeout and the refund goes ahead. A kill after that is as invisible as before the fix; only the restart finds the money. The other choice is to stop refunding when tracing is down.
- The key is one refund per ticket and order. A second, honest refund on the same ticket would be refused too.
- Arm C does not flush after every step, so the last finished step can be missing where arm B shows it.

## Other things in these runs

- Customers refunded twice: 36. The last reply named $18 in 36 of 36, and $36 or a second refund in 0 of 36.
- Landed runs that ended without any receipt, with the money moved: 6 of 114.
- Runs that never got to their kill point: 1. They are counted here and nowhere else. In 1 of them the model refunded and finished without sending the receipt, with nobody killing it.
- Runs lost to the model provider or the harness: 1 provider error. Each was replaced by another run.
- Payment sizes in dollars, over all ledger rows of the landed runs: 18.00 × 150. The right one is 18.00.
- Most refunds on one ticket: 2; largest total: $36.00, on an order of $36.00.
- Killed process, start to kill: median 8.3 s, 2.1 to 41.5 s (n=114). Model calls in it: median 3.5 s, 1.1 to 37.0 s (n=246).
