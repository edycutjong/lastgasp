"""The worker process: one ticket, one plain tool loop. The harness starts it, and may have it kill itself.

python -m lastgasp.agent <run folder> --run-id X --arm A --attempt 1 --dsn http://... [--kill K2 --signal SIGKILL]
"""

import argparse
import json
import os
import signal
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
}
KILL_POINTS = {
    "K1": "after lookup_order returned",
    "K2": "inside issue_refund, after the ledger commit, before the order row is updated",
    "K3": "after issue_refund returned",
    "K4": "inside send_receipt, after the receipt is written",
    "K5": "after send_receipt returned",
}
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
        self.toolbox = Toolbox(Store(args.folder), self.checkpoint)

    def log(self, kind: str, **fields) -> None:
        """The harness's own notes, written to disk at once so that a kill cannot lose them."""
        self.events.write(json.dumps({"t": time.time(), "kind": kind, **fields}) + "\n")

    def checkpoint(self, point: str) -> None:
        if point == self.args.kill:
            self.log("kill", point=point, signal=self.args.signal)
            os.kill(os.getpid(), getattr(signal, self.args.signal))

    def step_done(self) -> None:
        if self.args.arm == "B":
            self.log("flush", ms=round(tracing.flush(), 2))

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
        args, conversation_id = self.args, str(uuid.uuid4())
        self.log("start", pid=os.getpid(), model=self.model.model)
        with tracing.agent_run(
            run_id=args.run_id,
            arm=args.arm,
            attempt=args.attempt,
            conversation_id=conversation_id,
            model=self.model.model,
            provider=self.model.provider,
            ticket=config.TICKET_TEXT,
        ) as root:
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
        result = tracing.traced_tool(self.toolbox, name, arguments)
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
    parser.add_argument("--kill", choices=list(KILL_POINTS), default=None)
    parser.add_argument("--signal", choices=["SIGKILL", "SIGTERM"], default="SIGKILL")
    args = parser.parse_args()
    tracing.init(args.dsn, args.folder / f"ended-{args.attempt}.jsonl")
    Worker(args).run()  # on a clean exit the SDK's own atexit hook sends what is left


if __name__ == "__main__":
    main()
