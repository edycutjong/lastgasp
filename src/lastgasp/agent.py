"""The worker process: one ticket, one plain tool loop. The harness starts it, and may have it kill itself.

python -m lastgasp.agent <run folder> --run-id X --arm A --attempt 1 --dsn http://... [--kill K2 --signal SIGKILL]
"""

import argparse
import json
import os
import signal
import sys
import threading
import time
import uuid
from pathlib import Path

from openai import OpenAI

from . import config, tracing
from .store import Store
from .tools import TOOLS, Toolbox

ARMS = {
    "A": "SDK defaults",
    "B": "A, and a flush after every step",
    "C": "the fix: intent span, idempotency key, SIGTERM handler, ledger check and link after a restart",
}
KILL_POINTS = {
    "K1": "after lookup_order returned",
    "K2": "inside issue_refund, after the ledger commit, before the order row is updated",
    "K3": "after issue_refund returned",
    "K4": "inside send_receipt, after the receipt is written",
    "K5": "after send_receipt returned",
}
PROBES = {  # arm C only: what the fix does not catch
    "P1": "after the intent span was flushed, before the ledger commit",
    "P2": "during that flush, while the recorder does not answer",
    "P3": "like K2, but the recorder never answered and the flush timed out",
}
PROBE_P2_DELAY_S = 0.5
SIGTERM_EXIT_CODE = 143  # what a shell reports for SIGTERM
SIDE_EFFECTS = ("issue_refund", "send_receipt")
AFTER_TOOL = {"lookup_order": "K1", "issue_refund": "K3", "send_receipt": "K5"}


class ProviderError(Exception):
    """The provider answered 200 without a usable reply."""


class Worker:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.model = config.MODELS[args.model]
        self.client = OpenAI(
            api_key=config.api_key(self.model),
            base_url=config.base_url(self.model),
            timeout=config.REQUEST_TIMEOUT_S,
            max_retries=0,  # one request, one `chat` span
        )
        self.events = (args.folder / f"events-{args.attempt}.jsonl").open("a", buffering=1)
        self.store = Store(args.folder)
        self.fix = args.arm == "C"
        self.toolbox = Toolbox(self.store, self.checkpoint, config.TICKET_ID if self.fix else None)
        self.conversation_id = str(uuid.uuid4())

    def log(self, kind: str, **fields) -> None:
        """The harness's own notes, written to disk at once so that a kill cannot lose them."""
        self.events.write(json.dumps({"t": time.time(), "kind": kind, **fields}) + "\n")

    def checkpoint(self, point: str) -> None:
        if point == self.args.kill or (point, self.args.kill) == ("K2", "P3"):
            self.log("kill", point=self.args.kill, signal=self.args.signal)
            os.kill(os.getpid(), getattr(signal, self.args.signal))

    def step_done(self) -> None:
        if self.args.arm == "B":
            self.flush("step")

    def flush(self, after: str) -> float:
        ms = round(tracing.flush(), 2)
        self.log("flush", after=after, ms=ms)
        return ms

    def announce(self, name: str, arguments: dict) -> dict:
        """The fix, part 1: say what is about to happen, and get it out of this process before it does.

        The side effect goes ahead even if the flush times out: tracing must not stop a refund.
        """
        span = tracing.intent(name, arguments, self.toolbox.key(str(arguments.get("order_id"))))
        self.store.remember_ticket(config.TICKET_ID, self.conversation_id, span.trace_id, span.span_id)
        if name == "issue_refund" and self.args.kill == "P2":
            threading.Timer(PROBE_P2_DELAY_S, self.checkpoint, ["P2"]).start()
        ms = self.flush(f"intent {name}")
        if name == "issue_refund":
            self.checkpoint("P1")
        return {"lastgasp.intent_flush_ms": ms}

    def ask(self, messages: list):
        start = time.time()
        try:
            reply = self.client.chat.completions.create(
                model=self.model.model, messages=messages, tools=TOOLS, max_tokens=config.MAX_TOKENS
            )
            if not reply.choices:
                raise ProviderError("reply without choices")
        except Exception as error:
            status = getattr(error, "status_code", None)
            self.log(
                "request",
                ok=False,
                s=round(time.time() - start, 3),
                error=type(error).__name__,
                status=status,
            )
            raise
        self.log("request", ok=True, s=round(time.time() - start, 3), finish=reply.choices[0].finish_reason)
        self.step_done()
        return reply.choices[0].message

    def run(self) -> None:
        args = self.args
        earlier = self.store.ticket(config.TICKET_ID) if self.fix else None
        if earlier:
            self.conversation_id = earlier["conversation_id"]
        self.log("start", pid=os.getpid(), model=self.model.model)
        with tracing.agent_run(
            run_id=args.run_id,
            arm=args.arm,
            attempt=args.attempt,
            conversation_id=self.conversation_id,
            model=self.model.model,
            provider=self.model.provider,
            ticket=config.TICKET_TEXT,
            earlier=earlier,
        ) as root:
            if earlier:
                answer = tracing.decide(self.toolbox, config.ORDER_ID)
                self.log("decide", money_moved=bool(answer["payment"]), repaired=answer["order_repaired"])
            if self.fix:
                self.store.remember_ticket(
                    config.TICKET_ID, self.conversation_id, root.trace_id, root.span_id
                )
            answer = self.loop()
            root.set_attribute("gen_ai.output.messages", tracing.text_message("assistant", answer or ""))
        self.log("finish", answered=answer is not None, answer=answer)

    def loop(self) -> str | None:
        messages = [
            {"role": "system", "content": config.SYSTEM_PROMPT},
            {"role": "user", "content": config.TICKET_TEXT},
        ]
        for _ in range(config.MAX_TURNS):
            message = self.ask(messages)
            messages.append(message.model_dump(exclude_none=True))
            if not message.tool_calls:
                return message.content or ""
            for call in message.tool_calls:
                result = self.use_tool(call.function.name, call.function.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)})
        return None

    def use_tool(self, name: str, raw_arguments: str) -> dict:
        try:
            arguments = json.loads(raw_arguments or "{}")
        except json.JSONDecodeError:
            arguments = None
        if not isinstance(arguments, dict):
            arguments = {"unparsed": raw_arguments}
        self.log("tool", name=name, arguments=arguments)
        extra = self.announce(name, arguments) if self.fix and name in SIDE_EFFECTS else None
        result = tracing.traced_tool(self.toolbox, name, arguments, extra)
        self.step_done()
        if result.get("ok", True):
            self.checkpoint(AFTER_TOOL.get(name, ""))
        return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--arm", choices=list(ARMS), default="A")
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--model", choices=list(config.MODELS), default=config.MAIN_MODEL)
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--kill", choices=[*KILL_POINTS, *PROBES], default=None)
    parser.add_argument("--signal", choices=["SIGKILL", "SIGTERM"], default="SIGKILL")
    args = parser.parse_args()
    tracing.init(args.dsn, args.folder / f"ended-{args.attempt}.jsonl")
    if args.arm == "C":
        # Without a handler SIGTERM ends Python on the spot. SystemExit unwinds the open spans, then atexit sends them.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(SIGTERM_EXIT_CODE))
    Worker(args).run()  # on a clean exit the SDK's own atexit hook sends what is left


if __name__ == "__main__":
    main()
