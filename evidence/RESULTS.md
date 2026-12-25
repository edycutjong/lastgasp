# Results

Built by `uv run python -m lastgasp.report` from the saved runs. Do not edit.

**My agent refunded a customer, and then its process was killed. The Sentry trace never shows the refund.**

That is arm A, killed by SIGKILL right after the money moved (K2). Agent steps that arrived: `none` in 3 of 5 runs; `chat > lookup_order` in 2 of 5 runs.

The rule written before the runs would have picked "Not one span reached Sentry." for the most frequent list, `none`. That is not true: 1 of those 3 runs did send spans (8), from the `openai` client's platform check, and no agent step. So the rule's catch-all sentence is used instead.

Every envelope of batch `published` was also sent on to Sentry; the counts here are what a recorder outside the killed process received. The shop, the customer and the money are invented, and the money moves in a SQLite ledger. The model, its tool calls, the SDK, the spans and the kills are real. The test harness kills the process on purpose. Every run is the same ticket. After the kill a new process gets that ticket again, and nothing of the old conversation.

## Before and after

Runs in which the money had moved before the kill (K2 to K5).

|  | A: default delivery | B: flush every step | C: the fix |
|---|---|---|---|
| Refund span in the trace | 4 of 32 | 22 of 32 | 22 of 32 |
| Only an intent span: "about to refund" | 0 of 32 | 0 of 32 | 10 of 32 |
| **No refund step or note** | **28 of 32** | **10 of 32** | **0 of 32** |
| ... and not even the model's request for one | 28 of 32 | 0 of 32 | 0 of 32 |
| No refund step or note, killed inside the refund (K2) | 10 of 10 | 10 of 10 | 0 of 10 |
| Restarted model asked for the refund again | 17 of 32 | 18 of 32 | 14 of 32 |
| **Customer refunded twice** | **17 of 32** | **18 of 32** | **0 of 32** \* |
| Two receipts (K4, K5) | 11 of 12 | 10 of 12 | 0 of 12 \* |

\* The unique key does that. It checks the key; it is not a finding.

- **Flushing after every step is not enough.** Arm B shows every step that ended. Killed inside the refund, it has no refund step in 10 of 10 runs; the model's request for one arrived in 10 of 10, which does not say that the tool ran.
- **Without a handler, SIGTERM is hardly kinder than SIGKILL.** No refund step or note, arm A: SIGKILL 13 of 16, SIGTERM 15 of 16. Arm B: 5 of 16 and 5 of 16.
- **The fix can show less than arm B.** After SIGKILL at K3 the finished refund span arrived in 5 of 5 runs of arm B and 0 of 5 of arm C, which has the intent span only, because it does not flush after every step.

## Why

A span is sent only after it ends, in batches about every 5 seconds. At K2 the refund span had not ended, so there was nothing to send. The model call that asked for the refund had ended just before the kill (arm A, both signals: median 1.4 ms, 1.1 to 1.6 ms (n=10)) and was still waiting for its batch. Two things in this setup matter here: the refund is one local database write, done within that time, and the batch timer starts early, with the platform check the `openai` client does on its first request. With a payment call of several seconds the decision could have been sent.

## Setup

- Batch `published`: 114 killed runs, runs per arm and signal: K1 3, K2 5, K3 5, K4 3, K5 3. Model `nvidia/nemotron-3.5-lightning:free`, sentry-sdk 3.1.0, Python, one Mac.
- **Arm A**: tracing on at 100%, spans sent when the SDK sends them. Local paths are removed from spans before that.
- **Arm B**: A, and a flush after every step.
- **Arm C**: the fix: an intent span, flushed before each side effect; an idempotency key; a SIGTERM handler; after a restart a look in the ledger, the same conversation id, and a link to the dead run. No flush after every step. The parts were not tested one by one.
- K1: after lookup_order returned
- K2: inside issue_refund, after the ledger commit, before the order row is updated
- K3: after issue_refund returned
- K4: inside send_receipt, after the receipt is written
- K5: after send_receipt returned
- When and with which code (UTC, commit): arm A 2026-12-25 00:04 to 00:42, `0e07af2135`; arm B 2026-12-25 00:01 to 00:41, `0e07af2135`; arm C 2026-12-25 00:02 to 00:42, `0e07af2135`. The arms ran mixed, in a shuffled order.

## What Sentry shows

Read back through Sentry's API by trace id, next to the envelopes that left the process (`compare.csv`).

| Batch and arm | Runs | Spans that left | Spans in Sentry | Left, not in Sentry | In Sentry, not left | Envelopes Sentry refused | Killed, money moved | of these, refund in what left | of these, refund in Sentry |
|---|---|---|---|---|---|---|---|---|---|
| `published` A | 38 | 998 | 998 | 0 | 0 | 0 | 32 | 4 | 4 |
| `published` B | 39 | 1257 | 1257 | 0 | 0 | 0 | 32 | 22 | 22 |
| `published` C | 39 | 1368 | 1368 | 0 | 0 | 0 | 32 | 32 | 32 |
| `held-out-forwarded` A | 3 | 54 | 54 | 0 | 0 | 0 | 1 | 0 | 0 |
| `held-out-forwarded` C | 5 | 109 | 109 | 0 | 0 | 0 | 1 | 1 | 1 |

Dead runs whose root span never left: 80 of them sent at least one span, and Sentry's API returned spans for 80 by trace id. How the Agents pages draw such a run is not something the API says.

## What Sentry's Agents pages can count

Sentry's prebuilt Agents dashboard counts Agent Runs as spans with `gen_ai.operation.type:agent` and Tool Calls as spans with `gen_ai.operation.type:tool` (read in the dashboard's source, getsentry/sentry at de17df9; not read off a screen). Below, those spans among the ones Sentry's API returned for the runs in which a kill landed, next to the processes that ran and the refunds in the ledger afterwards. In arm C the refund call that is counted can be the restart's replay of a refund already made.

A killed run is an Agent Run for Sentry only if its `invoke_agent` span got out, and that span ends last. Killed runs of batch `published` for which it did: A SIGKILL 0 of 19; A SIGTERM 0 of 19; B SIGKILL 0 of 19; B SIGTERM 0 of 19; C SIGKILL 0 of 19; C SIGTERM 19 of 19. Only a process that can still run code when the signal arrives gets it out, which here means arm C's SIGTERM handler.

| Batch and arm | Landed kills | Killed runs whose `invoke_agent` span is in Sentry | Processes run | Agent runs it can count | Refunds in the ledger | `issue_refund` calls it can count | Spans marked as errors |
|---|---|---|---|---|---|---|---|
| `published` A SIGKILL | 19 | 0 | 38 | 19 | 28 | 15 | 0 |
| `published` A SIGTERM | 19 | 0 | 38 | 19 | 27 | 12 | 0 |
| `published` B SIGKILL | 19 | 0 | 38 | 19 | 28 | 23 | 0 |
| `published` B SIGTERM | 19 | 0 | 38 | 19 | 28 | 23 | 0 |
| `published` C SIGKILL | 19 | 0 | 38 | 19 | 19 | 16 | 0 |
| `published` C SIGTERM | 19 | 19 | 38 | 38 | 19 | 26 | 27 |
| `held-out-forwarded` A SIGKILL | 2 | 0 | 4 | 2 | 2 | 2 | 0 |
| `held-out-forwarded` A SIGTERM | 1 | 0 | 2 | 1 | 1 | 0 | 0 |
| `held-out-forwarded` C SIGKILL | 2 | 0 | 4 | 2 | 2 | 2 | 0 |
| `held-out-forwarded` C SIGTERM | 1 | 1 | 2 | 2 | 1 | 1 | 2 |

## What the Conversations page lists

Read from the endpoint behind Explore > Agents > Conversations (not part of Sentry's documented API), one row of `conversations.csv` for each landed kill. A and B start a new conversation id in each process; C keeps it, so there the dead run and its restart are one conversation and the errors and agent name are those of the two together.

| Batch and arm | Landed kills | Dead run sent an AI span | Listed | of these, dead run on its own | of these, with any error | of these, with no agent name | Dead run sent an intent span | Intent span in that page's data |
|---|---|---|---|---|---|---|---|---|
| `published` A | 38 | 23 | 23 | 23 | 0 | 23 | 0 | 0 |
| `published` B | 38 | 38 | 38 | 38 | 0 | 38 | 0 | 0 |
| `published` C | 38 | 35 | 35 | 0 | 19 | 0 | 32 | 0 |
| `held-out-forwarded` A | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| `held-out-forwarded` C | 3 | 1 | 1 | 0 | 1 | 0 | 1 | 0 |

## The pilot, and the published runs

The pilot was the same grid, run before there was a Sentry project: nothing in it was forwarded. Runs in which the money had moved (K2 to K5).

|  | A: default delivery | B: flush every step | C: the fix |
|---|---|---|---|
| `published`: no refund step or note | 28 of 32 | 10 of 32 | 0 of 32 |
| `published`: refunded twice | 17 of 32 | 18 of 32 | 0 of 32 |
| `pilot`: no refund step or note | 29 of 32 | 10 of 32 | 0 of 32 |
| `pilot`: refunded twice | 17 of 32 | 19 of 32 | 0 of 32 |

## Held-out test

The same agent on a second model, `openai/gpt-oss-20b`, its process killed from outside at random moments that were drawn before the runs, after the fix was frozen (tag `fix-frozen`). The same moments and signals for both arms, as fractions of each arm's median run.

Batch `held-out-forwarded`, the first 3 of the 6 drawn moments for each arm:

| Arm | Kills landed | Finished first | Any span arrived | Money moved before the kill | of these, refund or intent in the trace | of these, refunded twice |
|---|---|---|---|---|---|---|
| A | 3 | 0 | 0 of 3 | 1 | 0 of 1 | 0 of 1 |
| C | 3 | 0 | 1 of 3 | 1 | 1 of 1 | 0 of 1 |

| Run | Signal | Second | Landed in | Money moved before the kill | Steps that arrived | Refunds in the ledger at the end |
|---|---|---|---|---|---|---|
| A-1 | SIGKILL | 0.701 | model call 2 | no | `none` | 1 |
| A-2 | SIGTERM | 1.082 | model call 3 | yes | `none` | 1 |
| A-3 | SIGKILL | 0.409 | model call 1 | no | `none` | 1 |
| C-1 | SIGKILL | 0.879 | model call 2 | no | `none` | 1 |
| C-2 | SIGTERM | 1.358 | model call 4 | yes | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt > send_receipt > invoke_agent` | 1 |
| C-3 | SIGKILL | 0.513 | model call 1 (provider error, not counted) | no | `none` | 0 |
| C-3-retry-1 | SIGKILL | 0.513 |  (provider error, not counted) | no | `chat > invoke_agent` | 0 |
| C-3-retry-2 | SIGKILL | 0.513 | model call 1 | no | `none` | 1 |

Where only the restart was lost to the provider, the dead run's trace is still good. With those runs, a sign of the refund arrived in: arm A 0 of 1; arm C 1 of 1. A whole run takes about 1.6 s (arm A) and 2.0 s (arm C), less than one 5-second batch, so nothing arriving from arm A is what to expect.

Stopped by the provider before any kill, so without a restart: `C-3-retry-1`.

Batch `held-out`, 6 moments for each arm:

| Arm | Kills landed | Finished first | Any span arrived | Money moved before the kill | of these, refund or intent in the trace | of these, refunded twice |
|---|---|---|---|---|---|---|
| A | 6 | 0 | 0 of 6 | 2 | 0 of 2 | 1 of 2 |
| C | 5 | 0 | 4 of 5 | 3 | 3 of 3 (1 intent only) | 0 of 3 |

| Run | Signal | Second | Landed in | Money moved before the kill | Steps that arrived | Refunds in the ledger at the end |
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

Where only the restart was lost to the provider, the dead run's trace is still good. With those runs, a sign of the refund arrived in: arm A 0 of 3; arm C 4 of 4. A whole run takes about 1.6 s (arm A) and 2.0 s (arm C), less than one 5-second batch, so nothing arriving from arm A is what to expect.

Stopped by the provider before any kill, so without a restart: `C-6-retry-1`, `C-6-retry-2`, `C-6-retry-3`.

Short of the plan: moment 6 has no counted run in arm C. In `C-6` the kill landed and the trace arrived, but the restart got HTTP 429 from Groq ("requests per day (RPD): Limit 100, Used 100"), and so did the three retries (`heldout-provider-errors.txt`).

## What the fix does not catch

| Arm C, SIGKILL | Runs | Money moved before the kill | The refund in the dead run's trace | The restart's `decide` span says it moved | Refunded twice |
|---|---|---|---|---|---|
| P1: after the intent span was flushed, before the ledger commit | 3 | 0 of 3 | `intent span only` 3 | 0 of 3 | 0 of 3 |
| P2: during that flush, while the recorder does not answer | 3 | 0 of 3 | `no step or note` 3 | 0 of 3 | 0 of 3 |
| P3: like K2, but the recorder never answered and the flush timed out | 3 | 3 of 3 | `no step or note` 3 | 3 of 3 | 0 of 3 |
| K2, and nobody listens at the DSN: the connection is refused | 3 | 3 of 3 | `no step or note` 3 | 3 of 3 | 0 of 3 |

- An intent is not a payment (P1). The trace says "about to refund" and no money moved. Only the ledger knows, which is why the restart asks it.
- If the spans cannot be delivered, the refund goes ahead without a trace (P3, and the refused connection). The flush gives up after 2 seconds, or in milliseconds if the connection is refused, and `flush()` returns `None` either way, so the agent is not told. Only the restart finds the money. The other choice is to stop refunding when tracing is down.
- In P2 and P3 the recorder was silent from the start of the process, so the earlier steps are missing too.
- After SIGKILL nothing in the trace says that the run is dead. The money is found when the ticket is delivered again. If it never is, nobody looks.
- Killed by SIGKILL before the first side effect (K1), arm C sends no agent step in 3 of 3 runs, and the restart's link points to a span that never arrived in 3 of 3.
- The fix does not make the model finish the job: in 2 of 38 arm C runs the money had moved and no receipt was ever sent.
- One refund per ticket and order. A second, honest refund on the same ticket moves no money, but the tool answers `ok: true` with the first refund and a note, so the trace has two refund spans for one payment.
- The amount check runs before the key. A repeat of a full refund would be refused as too much, not answered with the first refund. These runs refund $18 of $36 and never get there.

## The dead-run alert

A Sentry Cron check-in around the run: `in_progress` before the first model call, `ok` after the last step, `max_runtime` 1 minute. A probe of its own, arm A, one run for each row. Sentry counts that minute from the start of the clock minute (read in its source, not measured here), so each run started at second 2 of one; a run started late in a minute has only the seconds that are left.

| Run | What happened | Check-ins that left | Each attempt's check-in in Sentry | Monitor issue events, before and after | Seconds from kill until a poll saw a new event (every 20 s) |
|---|---|---|---|---|---|
| `cron-restart-1` | killed inside the refund, delivered again at once | in_progress in_progress ok | timeout ok | 0 → 0 | no new event |
| `cron-dead-1` | killed inside the refund, never restarted | in_progress | timeout | 0 → 1 | 107 |
| `cron-ok-1` | not killed | in_progress ok | ok | 1 → 1 | no new event |
| `cron-restart-2` | killed inside the refund, delivered again at once | in_progress in_progress ok | timeout ok | 1 → 1 | no new event |
| `cron-dead-2` | killed inside the refund, never restarted | in_progress | timeout | 1 → 2 | 108 |
| `cron-ok-2` | not killed | in_progress ok | ok | 2 → 2 | no new event |

In 2 of 2 restarted runs Sentry marked the dead attempt's check-in `timeout` and added no issue event: the restart's `ok` came first. Refunds in the ledger of those runs, for one ticket each: 2, 2.

## What each part of the fix did

| Part | Seen in the arm C runs |
|---|---|
| intent span, flushed before the side effect | SIGKILL, money moved: a sign of the refund arrived in 16 of 16 runs, and in 10 of those the intent span is all there is |
| SIGTERM handler | the root span of the dead run arrived in 19 of 19 SIGTERM runs; arms A and B: 0 of 38 |
| idempotency key | the restarted model asked for the refund again in 14 of 32 runs; the key stopped the money in 14 of 14 |
| ledger check after the restart | at K2 it wrote the missing refund on the order in 10 of 10 runs |
| link to the dead run | 38 of 38 restarts carry one; it points to: `intent issue_refund` 20; `intent send_receipt` 12; `a span that never arrived` 3; `invoke_agent` 3 |

## What it costs

| One intent flush | Milliseconds |
|---|---|
| in the arm C runs, recorder answering | median 2.1, 1.5 to 43.8 (n=99) |
| alone, server answering | median 1.3, 1.0 to 3.0 (n=50) |
| alone, server refused | median 5.7, 3.8 to 10.2 (n=50) |
| alone, server silent | median 2014.4, 2006.5 to 2020.3 (n=5) |
| alone, straight to Sentry, no recorder (Sentry returns 40 of 40 spans) | median 28.5, 22.2 to 105.1 (n=40) |

The recorder is on the same machine: a real network adds its round trip to each flush that gets an answer.

Agent spans in a run nobody kills: arm A 8, 8, 8, 8, 8; arm C 10, 10, 10.

The restarted process, after a kill at K2 to K5, average per run (n=32, 32, 32):

|  | Arm A | Arm B | Arm C |
|---|---|---|---|
| model calls | 3.5 | 3.4 | 3.3 |
| tokens in | 2907 | 2836 | 2898 |
| tokens out | 538 | 504 | 581 |

## How a whole run performs

From the spans that reached the recorder from the 114 restarted processes of batch `published`. Nobody kills a restart, so these are whole runs.

| One whole run |  |
|---|---|
| Seconds, start to answer | median 10.5, 5.9 to 56.3 (n=114) |
| Seconds for one model call | median 2.3, 1.0 to 48.4 (n=400) |
| Share of the time spent waiting for the model | 99.9% |
| Tokens in | median 3085.0, 1245.0 to 4167.0 (n=114) |
| Tokens out | median 492.5, 297.0 to 886.0 (n=114) |
| Output tokens that are the model's reasoning, all runs | 45835 of 59291 (77%) |
| Cost | $0: free models only |

## Other things in batch `published`

- Customers refunded twice: 35. The last reply named $18 in 35 of 35, and $36 or a second refund in 0 of 35.
- Landed runs that ended without any receipt, with the money moved: 5 of 114.
- Runs that never got to their kill point, left out of every table: 1. In 1 of them the model refunded and finished without sending the receipt, with nobody killing it.
- Runs lost to the model provider or the harness: 1 provider error. Another run of the same cell took the place of each.
- Payments in the landed runs: 149 of $18.00. The right amount is $18.00.
- Most refunds on one ticket: 2; largest total: $36.00, on an order of $36.00.
- Killed process, start to kill: median 5.9 s, 1.8 to 22.8 s (n=114). Model calls in it: median 2.5 s, 1.0 to 19.3 s (n=246).

## Kill point by kill point

| The refund in the trace | A: default delivery | B: flush every step | C: the fix |
|---|---|---|---|
| K2: interrupted span | 0 of 10 | 0 of 10 | 5 of 10 |
| K2: intent span only | 0 of 10 | 0 of 10 | 5 of 10 |
| K2: **no step or note** | 10 of 10 | 10 of 10 | 0 of 10 |
| K3: span with the result | 0 of 10 | 10 of 10 | 5 of 10 |
| K3: intent span only | 0 of 10 | 0 of 10 | 5 of 10 |
| K3: **no step or note** | 10 of 10 | 0 of 10 | 0 of 10 |
| K4: span with the result | 2 of 6 | 6 of 6 | 6 of 6 |
| K4: **no step or note** | 4 of 6 | 0 of 6 | 0 of 6 |
| K5: span with the result | 2 of 6 | 6 of 6 | 6 of 6 |
| K5: **no step or note** | 4 of 6 | 0 of 6 | 0 of 6 |

| The receipt in the trace | A: default delivery | B: flush every step | C: the fix |
|---|---|---|---|
| K4: interrupted span | 0 of 6 | 0 of 6 | 3 of 6 |
| K4: intent span only | 0 of 6 | 0 of 6 | 3 of 6 |
| K4: **no step or note** | 6 of 6 | 6 of 6 | 0 of 6 |
| K5: span with the result | 0 of 6 | 6 of 6 | 3 of 6 |
| K5: intent span only | 0 of 6 | 0 of 6 | 3 of 6 |
| K5: **no step or note** | 6 of 6 | 0 of 6 | 0 of 6 |

Customer refunded twice after the restart:

| Killed | A: default delivery | B: flush every step | C: the fix |
|---|---|---|---|
| K1 | 0 of 6 | 0 of 6 | 0 of 6 |
| K2 | 10 of 10 | 10 of 10 | 0 of 10 |
| K3 | 5 of 10 | 6 of 10 | 0 of 10 |
| K4 | 1 of 6 | 1 of 6 | 0 of 6 |
| K5 | 1 of 6 | 1 of 6 | 0 of 6 |
| **All** | **17 of 38** | **18 of 38** | **0 of 38** |

The restarted model asked for the refund again. At K2 the order row does not show the first refund; at K3 to K5 it does, with its age in seconds. In arm C the restart repairs the row from the ledger first, so it shows the refund at K2 too.

| Killed | A: default delivery | B: flush every step | C: the fix |
|---|---|---|---|
| K2 | 10 of 10 | 10 of 10 | 5 of 10 |
| K3 | 5 of 10 | 6 of 10 | 3 of 10 |
| K4 | 1 of 6 | 1 of 6 | 3 of 6 |
| K5 | 1 of 6 | 1 of 6 | 3 of 6 |
| **All** | **17 of 32** | **18 of 32** | **14 of 32** |

With the first refund on the order row, K3 to K5 together: arm A 7 of 22; arm B 8 of 22; arm C 9 of 22.

Two receipts for one ticket:

| Killed | A: default delivery | B: flush every step | C: the fix |
|---|---|---|---|
| K4 | 5 of 6 | 4 of 6 | 0 of 6 |
| K5 | 6 of 6 | 6 of 6 | 0 of 6 |
| **All** | **11 of 12** | **10 of 12** | **0 of 12** |

Agent steps that arrived, with the number of runs:

| Killed | Arm | SIGKILL | SIGTERM |
|---|---|---|---|
| K1 | A | `none` 3 | `none` 3 |
| K1 | B | `chat > lookup_order` 3 | `chat > lookup_order` 3 |
| K1 | C | `none` 3 | `chat > lookup_order > invoke_agent` 3 |
| K2 | A | `none` 3; `chat > lookup_order` 2 | `chat > lookup_order` 3; `none` 2 |
| K2 | B | `chat > lookup_order > chat` 5 | `chat > lookup_order > chat` 5 |
| K2 | C | `chat > lookup_order > chat > intent issue_refund` 5 | `chat > lookup_order > chat > intent issue_refund > issue_refund > invoke_agent` 5 |
| K3 | A | `chat > lookup_order` 4; `none` 1 | `none` 3; `chat > lookup_order` 2 |
| K3 | B | `chat > lookup_order > chat > issue_refund` 5 | `chat > lookup_order > chat > issue_refund` 5 |
| K3 | C | `chat > lookup_order > chat > intent issue_refund` 5 | `chat > lookup_order > chat > intent issue_refund > issue_refund > invoke_agent` 5 |
| K4 | A | `chat > lookup_order` 2; `chat > lookup_order > chat > issue_refund` 1 | `chat > lookup_order` 2; `chat > lookup_order > chat > issue_refund` 1 |
| K4 | B | `chat > lookup_order > chat > issue_refund > chat` 3 | `chat > lookup_order > chat > issue_refund > chat` 3 |
| K4 | C | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt` 3 | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt > send_receipt > invoke_agent` 3 |
| K5 | A | `chat > lookup_order > chat > issue_refund` 2; `chat > lookup_order` 1 | `chat > lookup_order` 3 |
| K5 | B | `chat > lookup_order > chat > issue_refund > chat > send_receipt` 3 | `chat > lookup_order > chat > issue_refund > chat > send_receipt` 3 |
| K5 | C | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt` 3 | `chat > lookup_order > chat > intent issue_refund > issue_refund > chat > intent send_receipt > send_receipt > invoke_agent` 3 |

HTTP and subprocess spans that the SDK adds by itself are not listed. With them, arm A: 289 of 534; arm B: 534 of 534; arm C: 564 of 605 ended spans arrived from the killed processes.
