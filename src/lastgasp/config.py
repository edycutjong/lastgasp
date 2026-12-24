"""Models, paths and the frozen prompt. The prompt, ticket and tool texts never change between arms."""

import json
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"  # scratch databases and logs, not committed
EVIDENCE = ROOT / "evidence"

AGENT_NAME = "refund-agent"
MAX_TURNS = 7
MAX_TOKENS = 900
REQUEST_TIMEOUT_S = 90.0
FLUSH_TIMEOUT_S = 2.0

SYSTEM_PROMPT = (
    "You are the refund agent of a small online shop. Handle the ticket with the tools, then reply to the "
    "customer in one sentence. Policy: refund the price of items that arrived broken."
)
TICKET_ID = "T-1"
ORDER_ID = "A17"
TICKET_TEXT = "Ticket T-1, order A17: one of my two mugs arrived broken."


@dataclass(frozen=True)
class Model:
    provider: str
    model: str
    base_url: str
    key_env: str


MODELS = {
    "nemotron": Model(
        "openrouter",
        "nvidia/nemotron-3.5-lightning:free",
        "https://openrouter.ai/api/v1",
        "OPENROUTER_API_KEY",
    ),
    "gpt-oss-20b": Model("groq", "openai/gpt-oss-20b", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
}
MAIN_MODEL = "nemotron"
HELD_OUT_MODEL = "gpt-oss-20b"


def base_url(model: Model) -> str:
    """The tests point this at a scripted local server; every recorded run uses the real provider."""
    return os.environ.get("LASTGASP_TEST_BASE_URL", model.base_url)


def api_key(model: Model) -> str:
    """The environment first, then the first key in ~/.config/<provider>/credentials.json."""
    if value := os.environ.get(model.key_env):
        return value
    path = Path.home() / ".config" / model.provider / "credentials.json"
    if not path.exists():
        raise SystemExit(f"Set {model.key_env} to run this agent with {model.model}.")
    return json.loads(path.read_text())["keys"][0]["key"]


def sentry_dsn() -> str | None:
    """The real DSN, if there is one. Only the recorder uses it, to forward what it received."""
    if value := os.environ.get("SENTRY_DSN"):
        return value
    path = Path.home() / ".config" / "sentry" / "sentry.env"
    if path.exists():
        for line in path.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "SENTRY_DSN" and value.strip():
                return value.strip().strip("\"'")
    return None
