# lastgasp

**My agent refunded a customer, its process was killed, and the Sentry trace never shows the refund.**

Killed inside the refund step with default delivery, that was so in 10 runs of 10
(`nvidia/nemotron-3.5-lightning:free`, `sentry-sdk` 3.1.0).

![A black sheet of paper torn off halfway over a ledger page. It reads "The trace stopped." The ledger page reads "$18.00. The money didn't."](docs/cover.png)

lastgasp is a small refund agent and a test rig that has it killed around every tool call, then puts the trace next to
the payment ledger. Built for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)
on DEV.

A **trace** is the record of one agent run. Each step in it, such as a model call or a tool call, is a **span**.
The Sentry SDK sends a span only after that step ends, in batches about every 5 seconds. A killed process takes
whatever it had not sent with it.

The grid below was sent to a real Sentry project and read back through its API: **3,623 spans left the processes, and Sentry returns all 3,623.** The loss happens before Sentry, in the process that dies. The picture is drawn from
one of those runs, [`published-A-K2-SIGKILL-1`](evidence/runs/published/published-A-K2-SIGKILL-1).

## The grid

114 killed runs, `sentry-sdk` 3.1.0, model `nvidia/nemotron-3.5-lightning:free`, one Mac. After each kill a new
process gets the same ticket. The table counts the 32 runs per setup (`--arm` in the commands) in which the money had already moved.

| Money had moved, then the kill | A: default delivery | B: also send after every step | C: the fix |
|---|---|---|---|
| **No refund step or note in the trace** | **28 of 32** | **10 of 32** | **0 of 32** |
| ... and not even the model asking for one | 28 of 32 | 0 of 32 | 0 of 32 |
| A refund span got out | 4 of 32 | 22 of 32 | 22 of 32 |
| Only the fix's "about to refund" note got out | 0 of 32 | 0 of 32 | 10 of 32 |
| Customer refunded twice after the restart | 17 of 32 | 18 of 32 | 0 of 32 \* |

\* The fix's payment key does that, not its tracing. Sending more often does not stop a second payment. In C the
restarted model still asked for the refund again in 14 of 32 runs.

- **Flushing (sending at once) after every step gets the model's request out, but not the step the process dies in.** Killed inside the
  refund step itself, B's trace had no refund step in 10 of 10 runs. In all 10 the model had asked for one, which
  does not say that it ran. A showed neither in 10 of 10. C had a refund step (5 runs) or its note (5 runs).
- **Without a signal handler, SIGTERM was hardly kinder than SIGKILL.** SIGTERM is the polite "please stop" that
  `docker stop` sends before it forces the matter with SIGKILL. In setup A the trace had no refund step or note in
  15 of 16 SIGTERM runs, against 13 of 16 SIGKILL runs. These were plain macOS processes; inside a container the result can differ.
- **A second model** (`openai/gpt-oss-20b`), with the agent process killed at random moments after the fix was
  frozen (small numbers): when money had moved, the trace had a refund step or note in 0 of 2 runs without the fix
  and 3 of 3 with it (in one of the 3, only the note). These runs are shorter than one 5-second batch,
  so nothing arriving without the fix is what to expect. One planned fix run is missing (provider's daily limit).
  That pass stayed local. A second pass went to Sentry, with the first 3 of the 6 moments for each setup (the daily
  limit covered no more): money had moved in one run of each, and the refund was in the trace with the fix (1 of 1)
  and not without it (0 of 1).

Every count, kill point by kill point: [`evidence/RESULTS.md`](evidence/RESULTS.md). What stood out in the
traces, with run ids: [`evidence/OBSERVATIONS.md`](evidence/OBSERVATIONS.md).

## How Sentry counts a killed run

Read from Sentry's API for the same runs, with the dashboard's filters taken from
[Sentry's source](https://github.com/getsentry/sentry/blob/de17df9872c9d8aeb1d2996a2413b22355032bb9/static/app/views/insights/pages/agents/utils/query.tsx).

- **It is not an Agent Run.** The dashboard counts runs by the `invoke_agent` span, which ends last. In A and B not
  one of the 76 killed runs has it in Sentry, after either signal. In C the SIGTERM handler gets it out: 19 of 19,
  marked as errors. After SIGKILL, 0 of 19. The spans that did arrive still name their trace
  `invoke_agent refund-agent`, and the dead traces we opened in the web app are titled that way.
- **The refunds do not add up.** For A's 38 killed runs and their restarts the ledger holds 55 refunds. Sentry has 27
  `issue_refund` calls to count.
- **Conversations counts no error for A or B.** 61 of their killed runs sent at least one AI span. Each is listed as
  a conversation of its own, with 0 errors and no agent name.
- **The fix's note is in the trace only.** `intent issue_refund` is not an AI span: the data behind the
  conversation page held it for none of the 32 C runs that sent one. Open the trace to see it.
- **A Cron check-in reported the run that stayed dead, not the one restarted at once** (two runs of each,
  [`cron.csv`](evidence/cron.csv)). Killed and never restarted: an issue event both times, seen 107 s and 108 s
  after the kill (the first opened the monitor's issue, the second joined it). Killed and restarted at once: the
  check-in was marked `timeout`, no issue event followed, and the customer had been refunded twice, both times.

## The fix

Say what is about to happen, and get that out of the process before doing it. In short:

```python
with sentry_sdk.start_span(name="intent issue_refund", attributes={"sentry.op": "lastgasp.intent"}):
    pass  # already ended, so it can be sent
sentry_sdk.flush(timeout=2.0)  # waits for the send, at most 2 s
issue_refund(order_id, amount)  # if the send worked, dying here no longer hides the attempt
```

Around it:

- a payment key per ticket and order, so the same refund cannot be paid twice (an idempotency key);
- a SIGTERM handler that lets open spans end and be sent;
- after a restart, a `decide` span that asks the ledger whether the money moved. The new run keeps the
  conversation id, and its `invoke_agent` span (the run as a whole) links to the dead run.

To copy it into your own agent, take [`examples/announce.py`](examples/announce.py). The code used here is in [`agent.py`](src/lastgasp/agent.py) and [`tracing.py`](src/lastgasp/tracing.py). Measured price:
median 2.1 ms for each intent flush (n=99) with the recorder on the same machine, median 28.5 ms for a flush sent
straight to Sentry (n=40), about 2 s when the server is silent, and 10 agent spans instead of 8 in a run nobody kills.

## Quick start

You need git, [uv](https://docs.astral.sh/uv/) and a free [OpenRouter key](https://openrouter.ai/keys). Tested on
macOS only. Put your key in place of the dots:

```bash
git clone https://github.com/edycutjong/lastgasp && cd lastgasp
uv sync
export OPENROUTER_API_KEY=...
```

Now kill the agent just after the money moved (`K2`), once without and once with the fix. Each `run` command then
restarts the agent on the same ticket. The last command shows what got out, next to what happened:

```bash
uv run python -m lastgasp.run --arm A --kill K2
uv run python -m lastgasp.run --arm C --kill K2
uv run python -m lastgasp.compare scratch --short
```

To watch a run step by step while it happens, as in the demo video, use two terminals. If it finds a DSN (`SENTRY_DSN`,
or the file `~/.config/sentry/sentry.env`), the live view also sends the trace to that Sentry project. The second
terminal shows the last run's payments until the new run starts:

```bash
uv run python -m lastgasp.live --arm A --kill K2   # the steps, and whether each one was sent
uv run python -m lastgasp.live ledger              # the payments
```

`compare` prints one block for each run, like these two from the published grid
(`uv run python -m lastgasp.compare published --short`). These are live model calls, so yours can differ:

```text
published-A-K2-SIGKILL-1  (ok)
  ended before the process died  chat > lookup_order > chat
  arrived at the recorder        chat > lookup_order
  money moved before the kill    yes
  refund step or note in it      none
  ledger at the end              2 refunds, $36.00

published-C-K2-SIGKILL-1  (ok)
  ended before the process died  chat > lookup_order > chat > intent issue_refund
  arrived at the recorder        chat > lookup_order > chat > intent issue_refund
  money moved before the kill    yes
  refund step or note in it      intent only
  ledger at the end              1 refund, $18.00
```

The two runs take about a dozen model requests. To kill once at every point, with both signals, in setups A and C
(20 runs, roughly 120 requests):

```bash
uv run python -m lastgasp.grid --batch mine --arms A,C --runs 1
uv run python -m lastgasp.compare mine --short
```

OpenRouter gives 50 free requests a day, or 1,000 once the account has bought about $10 of credit
([limits](https://openrouter.ai/docs/api-reference/limits)). The 50 are enough for the two runs, not for the
grid. A saved grid run is not repeated, so you can stop and start again.

To rebuild the result tables from the saved files, and to run the tests, you need no key:

```bash
uv run python -m lastgasp.report
uv run pytest -q     # 120 tests; none calls a model or Sentry
```

## How the recorder works

```text
 test rig process                           worker process (the one that is killed)
 ┌──────────────────────────┐               ┌─────────────────────────────────┐
 │ recorder: saves whatever │ ◀── HTTP ──── │ Sentry SDK, pointed at the      │
 │ the SDK sends            │               │ recorder · agent loop · 3 tools │
 └──────────────────────────┘               └───────┬─────────────────┬───────┘
                                                    ▼                 ▼
                                      a file: every span          SQLite: orders and
                                      that ended                  the payment ledger
```

The recorder is outside the process that dies, so what it holds is what left that process. The worker also writes
each span to disk the moment it ends. Ended spans, arrived spans and the ledger give three views of one run.

`run` and `grid` take `--forward`, which also passes everything on to the Sentry project in `SENTRY_DSN` (its
address); the published grid ran that way. With a read token in `SENTRY_AUTH_TOKEN` (`org:read`, `project:read`,
`event:read`), `lastgasp.shown` compares what left with what Sentry returns, `lastgasp.views` reads the
Conversations list, `lastgasp.issues` lists the project's issues, and `lastgasp.cron` runs the dead-run alert probe.

## What is real and what is invented

**Real:** the model, its tool calls, the Sentry SDK, the spans, the process kills, the database writes.
**Invented:** the shop, its customer and the order. The money moves in a SQLite ledger, not at a bank. The test rig
kills the process on purpose.

It also changes a few defaults. So that nothing private is traced, the server name is fixed, home-folder paths are
removed from spans, and stack variables and source lines are off. So that one model request is one span, the
`openai` client's retries are off.

## Limits

- **The timing matters.** The refund here is one local database write, done within milliseconds of the model
  asking for it. With a payment call of several seconds, even the default delivery could have sent that decision
  before the kill.
- One ticket, one agent, one Mac.
- The recorder is local, so an upload takes milliseconds. Over a real network a process can die in the middle of one.
- "About to refund" is not a payment. Killed between that note and the ledger write, the trace announces a refund
  and no money moved (3 of 3 probe runs). Only the ledger knows.
- If spans cannot be delivered, the refund still goes ahead. With the recorder silent or unreachable, nothing about
  it got out in 6 of 6 probe runs, and `flush()` does not tell the agent.
- If the ticket is never delivered again, nobody looks in the ledger.
- The parts of the fix were not tested one at a time.
- The fix can show less than B: after SIGKILL just after the refund returned, C has only the note where B has the
  finished refund span (0 of 5 against 5 of 5).

## More

The saved runs, one folder each, are described in [`evidence/README.md`](evidence/README.md). The agent, ledger,
recorder, test rig and report are in `src/lastgasp/`; the tests are in `tests/`.

AI agents wrote the code and the text of this project; a human started it, set up the Sentry account and decides what gets published. [MIT licence](LICENSE).
