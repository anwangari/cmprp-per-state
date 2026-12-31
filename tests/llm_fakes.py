"""A fake chat-completions provider on loopback, and answers built from the schema."""

import json
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from cmprp.config import LLMConfig, load_llm_config

PROVIDER_A, PROVIDER_B = "acmeprov", "zetaprov"
MODEL_A, MODEL_B = "acme-large-1", "zeta/small-2"
FIRST, SECOND = f"{PROVIDER_A}/{MODEL_A}", f"{PROVIDER_B}/{MODEL_B}"
KEYS = {"FAKE_KEY_A": "key-a", "FAKE_KEY_B": "key-b"}


@dataclass
class Reply:
    body: Any = None  # bytes are sent as they are, anything else as JSON
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    reason: str | None = None
    action: str = "send"  # or "drop", "cut" (half a body), "hang"
    before: Callable[[], object] | None = None


@dataclass
class Request:
    path: str
    headers: dict[str, str]
    raw: bytes

    @property
    def json(self) -> dict:
        return json.loads(self.raw)

    @property
    def system(self) -> str:
        return self.json["messages"][0]["content"]

    @property
    def user(self) -> str:
        return self.json["messages"][-1]["content"]


class FakeProvider:
    """Plays the queued replies in order and records each request."""

    def __init__(self) -> None:
        self.replies: list[Reply] = []
        self.requests: list[Request] = []
        self.closing = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                headers = {k.lower(): v for k, v in self.headers.items()}
                fake.requests.append(Request(self.path, headers, raw))
                reply = fake.replies.pop(0) if fake.replies else Reply(status=418)
                fake.play(self, reply)

            do_GET = do_POST

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        serve = {"poll_interval": 0.01}
        threading.Thread(
            target=self.httpd.serve_forever, kwargs=serve, daemon=True
        ).start()

    def play(self, handler: BaseHTTPRequestHandler, reply: Reply) -> None:
        if reply.before:
            reply.before()
        if reply.action == "hang":
            self.closing.wait(30)
        if reply.action in ("hang", "drop"):
            handler.connection.shutdown(socket.SHUT_RDWR)
            return
        raw = reply.body
        if not isinstance(raw, bytes):
            raw = json.dumps(raw).encode()
        handler.send_response(reply.status, reply.reason)
        for name, value in reply.headers.items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw[: len(raw) // 2] if reply.action == "cut" else raw)

    def close(self) -> None:
        self.closing.set()
        self.httpd.shutdown()
        self.httpd.server_close()


USAGE = {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}


def answered(
    content: Any, *, finish: Any = "stop", usage: Any = USAGE, **message: Any
) -> Reply:
    """A 200 reply. `content` is text, or an object to send as JSON text."""
    if content is not None and not isinstance(content, str):
        content = json.dumps(content)
    message = {"role": "assistant", "content": content, **message}
    body = {"choices": [{"message": message, "finish_reason": finish}]}
    if usage is not None:
        body["usage"] = usage
    return Reply(body)


def sample(node: dict, breaking: str | None = None) -> Any:
    """A full answer for a schema. `breaking` names one keyword to violate."""
    types = node["type"] if isinstance(node["type"], list) else [node["type"]]
    if "enum" in node:
        return node["enum"][0]
    if "object" in types:
        return {k: sample(v, breaking) for k, v in node["properties"].items()}
    if "array" in types:
        return [sample(node["items"], breaking)]
    if "string" in types:
        return "" if breaking == "minLength" and "minLength" in node else "text"
    return -1 if breaking == "minimum" and "minimum" in node else 1


CONFIG = """
[run]
max_cost_usd = 100

[providers.{provider_a}]
base_url = "{url}"
api_key_env = "FAKE_KEY_A"

[providers.{provider_b}]
base_url = "{url}/"
api_key_env = "FAKE_KEY_B"

[models.main]
provider = "{provider_a}"
model = "{model_a}"
output_mode = "json_schema"
max_tokens_field = "max_completion_tokens"
context_tokens = 1000000
max_output_tokens = 1000
timeout_seconds = 5
input_usd_per_mtok = 2.00
cached_input_usd_per_mtok = 0.50
output_usd_per_mtok = 10.00

[models.backup]
provider = "{provider_b}"
model = "{model_b}"
output_mode = "json_object"
max_tokens_field = "max_tokens"
context_tokens = 1000000
max_output_tokens = 2000
timeout_seconds = 5
input_usd_per_mtok = 3.00
output_usd_per_mtok = 20.00

[roles]
extract = "main"
handbook = "backup"
fallback = "backup"
"""


def config_text(url: str = "http://127.0.0.1:9/v1", *edits: tuple[str, str]) -> str:
    """The test config. Each edit replaces the first match of a piece of text."""
    text = CONFIG.format(
        url=url,
        provider_a=PROVIDER_A,
        provider_b=PROVIDER_B,
        model_a=MODEL_A,
        model_b=MODEL_B,
    )
    for old, new in edits:
        assert old in text, old
        text = text.replace(old, new, 1)
    return text


def load(folder: Path, text: str) -> LLMConfig:
    path = folder / "llm.toml"
    path.write_text(text, encoding="utf-8")
    return load_llm_config(path)
