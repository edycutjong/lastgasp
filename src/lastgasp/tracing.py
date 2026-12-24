"""Sentry setup. Every span is sent by the real SDK; this module only names spans and removes local details."""

import json
import re
import time
from contextlib import contextmanager
from pathlib import Path

import sentry_sdk

from .config import AGENT_NAME, FLUSH_TIMEOUT_S
from .tools import DESCRIPTIONS, ToolError

SERVER_NAME = "lastgasp-worker"  # the SDK's default is this machine's hostname
HOME = str(Path.home())
LOCAL_ATTRIBUTES = ("process.command_args", "code.file.path")


def init(dsn: str, ended_log: Path) -> None:
    log = ended_log.open("a", buffering=1)

    def before_send_span(span, _hint):
        """Runs when a span ends, before it is queued: drop local paths, and note that it ended."""
        attributes = {k: hide_home(v) for k, v in span["attributes"].items() if k not in LOCAL_ATTRIBUTES}
        span = {**span, "name": hide_home(span["name"]), "attributes": attributes}
        record = {k: v for k, v in span.items() if not k.startswith("_")}
        log.write(json.dumps(record, default=str) + "\n")
        return span

    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=1.0,
        server_name=SERVER_NAME,
        data_collection={"stack_frame_variables": False, "frame_context_lines": 0},
        before_send_span=before_send_span,
        before_send=scrub_error,
    )


def hide_home(value):
    """The SDK records subprocesses, and the openai client starts one with the Python path in its arguments."""
    if isinstance(value, dict):
        return {k: hide_home(v) for k, v in value.items()}
    if isinstance(value, list):
        return [hide_home(v) for v in value]
    return re.sub(re.escape(HOME) + r"([^\s\"']*/)?", "~/", value) if isinstance(value, str) else value


def scrub_error(event: dict, _hint: dict) -> dict:
    """Keep the error type and stack, drop argv, absolute paths and provider messages (they can name the account)."""
    (event.get("extra") or {}).pop("sys.argv", None)
    for error in (event.get("exception") or {}).get("values") or []:
        if (error.get("module") or "").startswith("openai"):
            status = re.search(r"Error code: (\d+)", error.get("value") or "")
            error["value"] = f"HTTP {status.group(1)}" if status else "provider error"
        for frame in (error.get("stacktrace") or {}).get("frames") or []:
            frame.pop("abs_path", None)
    return hide_home(event)  # breadcrumbs repeat the subprocess arguments


def text_message(role: str, text: str) -> str:
    return json.dumps([{"role": role, "parts": [{"type": "text", "content": text}]}])


@contextmanager
def agent_run(
    *,
    run_id: str,
    arm: str,
    attempt: int,
    conversation_id: str,
    model: str,
    provider: str,
    ticket: str,
    earlier: dict | None = None,
):
    """The root span. It is sent when the run ends, so a run that is killed never sends it.

    `earlier` is the trace of the process that died on the same ticket: the new run links to it.
    """
    links = [{"trace_id": earlier["trace_id"], "span_id": earlier["span_id"]}] if earlier else None
    with sentry_sdk.new_scope() as scope:
        scope.set_attribute("gen_ai.conversation.id", conversation_id)
        scope.set_attribute("gen_ai.agent.name", AGENT_NAME)
        scope.set_attribute("lastgasp.run_id", run_id)
        scope.set_attribute("lastgasp.arm", arm)
        scope.set_attribute("lastgasp.attempt", attempt)
        with sentry_sdk.start_span(
            name=f"invoke_agent {AGENT_NAME}",
            attributes={
                "sentry.op": "gen_ai.invoke_agent",
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.request.model": model,
                "gen_ai.provider.name": provider,
                "gen_ai.input.messages": text_message("user", ticket),
            },
            links=links,
        ) as span:
            yield span


def intent(tool: str, arguments: dict, key: str | None):
    """A short span that says "about to do this". It has ended before the side effect starts, so it can be sent.

    It has no `gen_ai` op, because Sentry would count a second `execute_tool` span as a second tool call.
    """
    attributes = {"sentry.op": "lastgasp.intent", "lastgasp.intent.tool": tool}
    if key:
        attributes["lastgasp.idempotency_key"] = key
    for name in ("order_id", "amount"):
        if isinstance(arguments.get(name), str | int | float):
            attributes[f"lastgasp.intent.{name}"] = arguments[name]
    with sentry_sdk.start_span(name=f"intent {tool}", attributes=attributes) as span:
        return span


def decide(toolbox, order_id: str) -> dict:
    """After a restart: did the money move? The ledger answers, no model is asked."""
    with sentry_sdk.start_span(
        name="decide did_money_move",
        attributes={"sentry.op": "lastgasp.decide", "lastgasp.idempotency_key": toolbox.key(order_id)},
    ) as span:
        answer = toolbox.did_money_move(order_id)
        span.set_attribute("lastgasp.money_moved", answer["payment"] is not None)
        span.set_attribute("lastgasp.order_repaired", answer["order_repaired"])
        if answer["payment"]:
            span.set_attribute("lastgasp.refund_id", answer["payment"]["refund_id"])
            span.set_attribute("lastgasp.amount", answer["payment"]["amount"])
        return answer


def traced_tool(toolbox, name: str, arguments: dict, extra: dict | None = None) -> dict:
    """Run one tool inside its `execute_tool` span. A refusal goes back to the model and marks the span failed."""
    with sentry_sdk.start_span(
        name=f"execute_tool {name}",
        attributes={
            "sentry.op": "gen_ai.execute_tool",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": name,
            "gen_ai.tool.description": DESCRIPTIONS.get(name, ""),
            "gen_ai.tool.call.arguments": json.dumps(arguments),
            **(extra or {}),
        },
    ) as span:
        try:
            result = toolbox.call(name, arguments)
        except ToolError as error:
            result = {"ok": False, "error": str(error)}
            span.status = "error"
            span.set_attribute("error.type", type(error).__name__)
        span.set_attribute("gen_ai.tool.call.result", json.dumps(result))
        return result


def flush() -> float:
    """Block until queued spans are sent or the timeout passes; returns the milliseconds it took."""
    start = time.perf_counter()
    sentry_sdk.flush(timeout=FLUSH_TIMEOUT_S)
    return (time.perf_counter() - start) * 1000
