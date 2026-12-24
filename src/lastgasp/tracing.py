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
    *, run_id: str, arm: str, attempt: int, conversation_id: str, model: str, provider: str, ticket: str
):
    """The root span. It is sent when the run ends, so a run that is killed never sends it."""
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
        ) as span:
            yield span


def traced_tool(toolbox, name: str, arguments: dict) -> dict:
    """Run one tool inside its `execute_tool` span. A refusal goes back to the model and marks the span failed."""
    with sentry_sdk.start_span(
        name=f"execute_tool {name}",
        attributes={
            "sentry.op": "gen_ai.execute_tool",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": name,
            "gen_ai.tool.description": DESCRIPTIONS.get(name, ""),
            "gen_ai.tool.call.arguments": json.dumps(arguments),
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
