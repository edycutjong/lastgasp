# lastgasp

Kill a refund agent around every tool call, then compare the trace that got out with the payment ledger.

Built for the Sentry Agent Tracing Challenge on DEV. Work in progress. The numbers are in
[`evidence/RESULTS.md`](evidence/RESULTS.md).

```bash
uv sync
uv run pytest -q                               # scripted model, no key needed
export OPENROUTER_API_KEY=...                  # the default model is a `:free` one
uv run python -m lastgasp.run --clean 1        # one real run
uv run python -m lastgasp.run --kill K2        # kill it just after the money moved, then deliver the ticket again
uv run python -m lastgasp.compare scratch      # what arrived next to what happened
uv run python -m lastgasp.report               # rebuild evidence/RESULTS.md from the saved runs, no key needed
```

The shop, its customer and the money are invented. The model, its tool calls, the Sentry SDK, the spans, the
kills and the database writes are real. The kill is injected by the harness.

## What the harness changes

Arm A is the SDK with its default delivery: no extra flush, no idempotency key. Around it:

- Spans go to a recorder on this machine, not to Sentry. An upload takes milliseconds here, so fewer spans
  are caught in the middle of an upload when the process dies than over a real network. None of the runs saved so
  far was sent to Sentry.
- `before_send_span` removes local paths and writes each ended span to a file. `server_name` is fixed, because the
  default is this machine's hostname. Stack frame variables and source lines are off.
- The `openai` client's own retries are off, so one request is one `chat` span.
- After a process ends, the harness waits half a second for bytes already on the wire.
- On macOS the `openai` client runs `uname` and `file` on its first request. The SDK records that as eight spans,
  and they start its five-second batch timer. That is default behaviour, so it stays.
