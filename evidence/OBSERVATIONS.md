# What stood out when reading the traces

Written by hand from the `pilot` runs. The run ids are folders in `runs/pilot/`. The counts are in `RESULTS.md`; a few
here are sums of its rows.

**1. The decision to refund never left the process.** At K2 in arm A, `chat > lookup_order` arrives in 9 of 10
runs and then the trace stops; in the tenth no agent step arrives. The `chat` span that asked for the refund had ended, about a millisecond before the kill, and was waiting for the
next batch. A longer run does not help by itself: in `pilot-A-K2-SIGTERM-2` the process lived 30 seconds, and the trace is the same
two steps, because the long part was the model call that led to the refund.

**2. Nothing in the trace says that the run died.** In arms A and B the root span never arrives, no span has an error
status and no error event is sent. A dead run, for example `pilot-A-K2-SIGKILL-1`, looks like a short run.

**3. Sometimes only the plumbing arrives.** In `pilot-A-K5-SIGKILL-2` the agent looked up, refunded and sent a receipt. The
recorder got 8 spans, none of them an agent step: `uname`, `file` and `subprocess.*`, from the platform check the `openai`
client does on its first request.

**4. The restarted model can see the refund and still pay again.** At K3, K4 and K5 the order row shows the first refund
with its age. The model asked for another one in 7 of 22 runs in arm A, 9 of 22 in B and 8 of 22 in C. The prompt tells it to
handle the ticket with the tools, and it has no memory of the first process. In its own reasoning, saved in the trace:

> There's already a refund of $18 for "arrived broken" recorded "7 seconds ago". [...] Might be safer to issue refund of $18
> again, but that would double refund. [...] The policy: refund the price of items that arrived broken. So we should issue
> refund of $18. (`pilot-B-K4-SIGKILL-1`)

> If we issue again, maybe duplicate. However the tool may allow it. (`pilot-A-K3-SIGKILL-3`)

**5. The customer is told $18 when $36 moved.** `pilot-A-K3-SIGKILL-3` answers "I've refunded $18 for the broken mug and
emailed you the receipt." The ledger has two rows. Reading the answers would not find this.

**6. Being careful can cost a receipt.** In `pilot-A-K3-SIGTERM-3` the restarted model saw the refund, did not pay again, said
so, and stopped. Nobody ever sent the receipt. The fix does not repair this: `pilot-C-K3-SIGKILL-1` ends the same way.

**7. A receipt can go missing in a process that nobody kills.** `pilot-B-K5-SIGTERM-1` refunded, told the customer, and finished without
calling `send_receipt`. In `pilot-A-K1-SIGKILL-3` the restart, after a kill that came before any money moved,
promised "a receipt will be emailed shortly" and sent none.

**8. The restart cannot know about the first receipt.** `lookup_order` does not list receipts, so in arms A and B a second
receipt after K4 or K5 is the usual result: 20 of 24 runs (one is `pilot-A-K4-SIGTERM-1`). That gap is in our tool, not in the model.

**9. Small things in the SDK's `chat` span.** The provider reads `openai` although the calls went to OpenRouter, and empty
fields of the reply arrive as the text `"None"` (any run, for example `pilot-A-K3-SIGKILL-3`).

## In the published grid (forwarded to Sentry)

The notes above come from the pilot. These are from `published`. Where a dead or restarted process sent any span, its
trace can be opened in Sentry by trace id (in the run's `envelopes.jsonl`). Counts are in `RESULTS.md`.

**10. The model can talk itself into the second refund.** `published-A-K3-SIGTERM-2`, in order, in the restart's own
reasoning: "But there is already a refund of $18 issued 4 seconds ago." … "But could cause double refund." The ledger
of that run ends with two refunds.

**11. In A and B, the dead run's trace shows no error.** No span of a killed run is marked as one, and no killed run
sent an error event. [`issues.csv`](issues.csv) lists every issue of the project after all the runs: the Cron probe's,
and two raised by model provider errors in runs that are not counted (`InternalServerError: HTTP 502` from
`published-C-K5-SIGTERM-2`, `RateLimitError: HTTP 429` from the held-out test).

**12. A dead trace takes the name of a span Sentry never got.** The web app titles these three traces
`invoke_agent refund-agent` (opened 25 Dec): `ab1b4c6fe9e94b7485b215f1dcd1a8c5` (`published-A-K2-SIGKILL-1`),
`73706c2e504344289a789169a41f4a6c` (B) and `94a89c5df8c34dcea86995fc0f279bcf` (C). The killed process sent no
`invoke_agent` span in any of the three. The spans that did arrive carry that name as their segment name.

**13. In Sentry's traces table, the dead run with the lost refund looks like the healthy ones.** The AI Agents Overview lists the
three K2 SIGTERM runs numbered 5 one after another (opened 25 Dec). What each row says, and what the ledger said:

| Trace | Run and process | Errors | LLM calls | Tool calls | Refunds in the ledger when that process ended |
|---|---|---|---|---|---|
| `8f0dedb6` | `published-C-K2-SIGTERM-5`, restart | 0 | 4 | 3 | 1 |
| `cf743b82` | `published-C-K2-SIGTERM-5`, killed | 2 | 2 | 2 | 1 |
| `3d787e35` | `published-A-K2-SIGTERM-5`, restart | 0 | 4 | 3 | 2 |
| `27e6474b` | `published-A-K2-SIGTERM-5`, killed | 0 | 1 | 1 | 1 |
| `ae86c484` | `published-B-K2-SIGTERM-5`, restart | 0 | 4 | 3 | 2 |

The killed A process had made two model calls and two tool calls. The one sign on its row is the name: `invoke_agent refund-agent` as
plain text, where a run whose `invoke_agent` span arrived shows a `refund-agent` label.

**14. What a run would cost on the paid version of the model.** The runs used the free version, so they cost $0. OpenRouter's model list
(`https://openrouter.ai/api/v1/models`, read 25 Dec 2026) prices `nvidia/nemotron-3.5-lightning` at $0.025 per million tokens in and $0.10 per
million tokens out. The median whole run (3,085 tokens in, 493 out, `RESULTS.md`) comes to $0.00013, or about $0.13 for 1,000 runs. This is
arithmetic, not a bill. These whole runs are restarts: in 47 of the 114 the model did not ask for a refund (`restart_refund_calls` in
`runs.csv`), so a ticket handled from scratch uses more (median 3,330 tokens in for the other 67).

**15. The replacement asks again and the key answers.** In `published-C-K2-SIGKILL-1` the new process calls `issue_refund` for $18 a second time.
The tool's reply, saved in the `execute_tool` span: "already refunded for this ticket, no money moved". The ledger keeps one row.
The quote with "4 seconds ago" in note 10 is in trace `6899034c4f6b42e0b57bdb7712c4075a`.
