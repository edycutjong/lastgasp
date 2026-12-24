# lastgasp

Kill a refund agent at every step, then compare the trace that got out with the payment ledger.

Built for the Sentry Agent Tracing Challenge on DEV. Work in progress.

```bash
uv sync
uv run pytest -q                               # scripted model, no key needed
export OPENROUTER_API_KEY=...                  # a free key is enough
uv run python -m lastgasp.run --clean 1        # one real run
uv run python -m lastgasp.run --kill K2        # kill it after the money moved
```

The shop, its customer and the money are invented. The model, its tool calls, the Sentry SDK, the spans, the
kills and the database writes are real.
