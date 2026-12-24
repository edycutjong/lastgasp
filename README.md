# lastgasp

**My agent refunded a customer, its process was killed, and the trace that got out never shows the refund.**

![A black sheet of paper torn off halfway over a ledger page. It reads "The trace stopped." The ledger page reads "$18.00. The money didn't."](docs/cover.png)

lastgasp is a small refund agent traced with the Sentry Python SDK, plus a harness that kills it around every
tool call and puts the trace that got out next to the payment ledger. Built for the
[Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02) on DEV.

The picture is drawn from one real killed run. "Got out" means received by a recorder on the same machine:
**the runs below were not sent to Sentry.**

## The grid

114 killed runs, `sentry-sdk` 3.1.0, model `nvidia/nemotron-3.5-lightning:free`, one Mac. After each kill a new
process gets the same ticket. The table counts the 32 runs per arm in which the money had already moved.

| | A: SDK default delivery | B: A + `flush()` after every step | C: the fix |
|---|---|---|---|
| **No sign of the refund in the trace** | **29 of 32** | **10 of 32** | **0 of 32** |
| The same, killed inside the refund step | 10 of 10 | 10 of 10 | 0 of 10 |
| Customer refunded twice after the restart | 17 of 32 | 19 of 32 | 0 of 32 \* |

\* The idempotency key does that, not the tracing. In arm C the restarted model still asked for the refund again
in 13 of 32 runs.

- **A span is sent only after it ends.** Flushing after every step cannot send the step that is still running when
  the process dies.
- **SIGTERM, what `docker stop` sends first, was hardly kinder than SIGKILL.** Arm A showed no sign of the
  refund in 14 of 16 runs, against 15 of 16.
- **Held-out check, small numbers:** a second model (`openai/gpt-oss-20b`), killed at random moments after the fix
  was frozen. Money had moved in 2 runs of A and 3 of C; a sign of it got out in 0 of 2 and 3 of 3. Arm C is one
  moment short of the plan (provider's daily limit).

Every count, kill point by kill point: [`evidence/RESULTS.md`](evidence/RESULTS.md). What stood out in the
traces, with run ids: [`evidence/OBSERVATIONS.md`](evidence/OBSERVATIONS.md).

## The fix

Say what is about to happen, and get that out of the process before doing it. In short:

```python
with sentry_sdk.start_span(name="intent issue_refund", attributes={"sentry.op": "lastgasp.intent"}):
    pass                            # already ended, so it can be sent
sentry_sdk.flush(timeout=2.0)       # waits for the send, at most 2 s
issue_refund(order_id, amount)      # dying in here no longer hides the attempt
```

Around it: an idempotency key for each ticket and order, a SIGTERM handler that lets open spans end, and, after a
restart, a `decide` span that asks the ledger whether the money moved, with the same conversation id and a link to
the dead run. The code is in [`agent.py`](src/lastgasp/agent.py) and [`tracing.py`](src/lastgasp/tracing.py).

Measured price: median 3.0 ms for each intent flush (n=97) with the recorder on the same machine, about 2 s
when the server is silent, and 2 more spans per run.

## Quick start

You need git, [uv](https://docs.astral.sh/uv/) and a free [OpenRouter key](https://openrouter.ai/keys). Tested on
macOS only.

```bash
git clone https://github.com/edycutjong/lastgasp && cd lastgasp
uv sync
export OPENROUTER_API_KEY=...

uv run python -m lastgasp.run --arm A --kill K2    # kill it just after the money moved, then redeliver the ticket
uv run python -m lastgasp.run --arm C --kill K2    # the same kill, with the fix
uv run python -m lastgasp.compare scratch --short  # what got out, next to what happened
```

For the arm A run you should see something like this:

```text
scratch-A-K2-SIGKILL-1  (ok)
  ended before the process died  chat > lookup_order > chat
  arrived at the recorder        chat > lookup_order
  money moved before the kill    yes
  refund in that trace           none
  ledger at the end              2 refunds, $36.00
```

These are real model calls, so your run can differ. The two runs take about a dozen requests.

To run the grid, one kill in each cell of arms A and C (20 runs, roughly 120 requests):

```bash
uv run python -m lastgasp.grid --batch mine --arms A,C --runs 1
uv run python -m lastgasp.compare mine --short
```

OpenRouter gives 50 free requests a day to an account that has bought less than $10 of credit, and 1,000 after
that ([limits](https://openrouter.ai/docs/api-reference/limits)). The 50 are enough for the two runs above, not for
the grid. A saved grid run is not repeated, so you can stop and start again.

To rebuild every published number from the saved runs, with no key:

```bash
uv run python -m lastgasp.report    # rewrites evidence/RESULTS.md and the CSV files
uv run pytest -q                    # the tests script the model's replies, so they need no key
```

## How the recorder works

```
 harness process                            worker process (the one that is killed)
 ┌──────────────────────────┐               ┌─────────────────────────────────┐
 │ recorder: saves every    │ ◀── HTTP ──── │ sentry_sdk, DSN = the recorder  │
 │ envelope it receives     │               │ agent loop ── model, 3 tools    │
 └──────────────────────────┘               └───────┬─────────────────┬───────┘
                                                    ▼                 ▼
                                      ended.jsonl: every span     SQLite: orders and
                                      that ended                  the payment ledger
```

The recorder is outside the process that dies, so what it holds is what left that process. The worker also writes
each span to disk the moment it ends. Ended spans, arrived spans and the ledger give three views of one run.

`run` and `grid` take `--forward`, which also passes each envelope on to the project in `SENTRY_DSN`. It has not
been tried against a real Sentry project yet.

## What is real and what is invented

**Real:** the model, its tool calls, the Sentry SDK, the spans, the process kills, the database writes.
**Invented:** the shop, its customer and the order. The money moves in a SQLite ledger, not at a bank. The harness
kills the process on purpose.

The harness also changes a few defaults, so that nothing private is traced: `server_name` is fixed, local paths
are removed from spans, stack variables and source lines are off, and the `openai` client's retries are off.

## Limits

- One ticket, one agent, one Mac. Arm C ran after arms A and B, not mixed with them.
- The recorder is local, so an upload takes milliseconds. Over a real network a process can die in the middle of one.
- An intent is not a payment. Killed between the intent and the ledger write, the trace says "about to refund" and
  no money moved (3 of 3 probe runs). Only the ledger knows.
- If spans cannot be delivered, the refund still goes ahead. With the recorder silent or unreachable, nothing about
  it got out in 6 of 6 probe runs, and `flush()` does not tell the agent.
- If the ticket is never delivered again, nobody looks in the ledger.
- The parts of the fix were not tested one at a time.
- In arm C, after SIGKILL just after the refund returned, the trace has only the intent, where arm B has the
  finished refund span (0 of 5 against 5 of 5).

## Layout

| Path | What is in it |
|---|---|
| `src/lastgasp/` | the agent, tools, ledger, recorder, kill harness and report |
| `evidence/` | one folder per saved run: envelopes received, spans ended, what really happened ([guide](evidence/README.md)) |
| `tests/` | the tools, the worker, the fix, the harness, the report and the privacy rules |

AI tools helped to build and write this project.

## Licence

[MIT](LICENSE)
