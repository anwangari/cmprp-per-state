import fcntl
import socket
import struct
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


@pytest.fixture
def tmp_path() -> Iterator[Path]:
    """Private dir per test. pytest's shared basetemp is pruned by concurrent sessions."""
    with tempfile.TemporaryDirectory(prefix="cmprp-test-") as d:
        yield Path(d).resolve()


FIXTURES = Path(__file__).parent / "fixtures" / "fetch"
SIOCGIFFLAGS, SIOCSIFFLAGS, IFF_UP = 0x8913, 0x8914, 0x1


@pytest.fixture(scope="session", autouse=True)
def loopback_up() -> None:
    """Inside `unshare -rn` the loopback device starts down; bring it up."""
    probe = socket.socket()
    try:
        probe.bind(("127.0.0.1", 0))
        probe.listen()
        socket.create_connection(probe.getsockname(), timeout=1).close()
        return
    except OSError:
        pass
    finally:
        probe.close()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        ifr = struct.pack("16sH14s", b"lo", 0, b"")
        flags = struct.unpack("16sH14s", fcntl.ioctl(s, SIOCGIFFLAGS, ifr))[1]
        ifr = struct.pack("16sH14s", b"lo", flags | IFF_UP, b"")
        fcntl.ioctl(s, SIOCSIFFLAGS, ifr)


@dataclass
class Route:
    body: bytes | Callable[[int], bytes] = b""
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0.0
    statuses: list[int] | None = None  # per-request statuses, last one repeats
    split_at: int | None = None  # send body in two writes, split here
    drip: float = 0.0  # seconds between single bytes of the body
    header_drip: float = 0.0  # seconds between header fragments
    disconnected: threading.Event = field(default_factory=threading.Event)


class FixtureServer:
    def __init__(self) -> None:
        self.routes: dict[str, Route] = {}
        self.hits: dict[str, int] = {}
        self.user_agents: list[str] = []
        self.httpd: ThreadingHTTPServer | None = None

    def file(self, path: str, name: str, content_type: str, **kw: object) -> None:
        body = (FIXTURES / name).read_bytes()
        self.routes[path] = Route(body, headers={"Content-Type": content_type}, **kw)  # type: ignore[arg-type]

    def url(self, path: str) -> str:
        assert self.httpd
        return f"http://127.0.0.1:{self.httpd.server_address[1]}{path}"


def make_handler(server: FixtureServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            server.hits[self.path] = server.hits.get(self.path, 0) + 1
            server.user_agents.append(self.headers.get("User-Agent", ""))
            n = server.hits[self.path]
            route = server.routes.get(self.path)
            if route is None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if route.delay:
                time.sleep(route.delay)
            status = route.status
            if route.statuses:
                status = route.statuses[min(n, len(route.statuses)) - 1]
            body = route.body(n) if callable(route.body) else route.body
            try:
                self.send_response(status)
                if route.header_drip:
                    self.flush_headers()
                    for _ in range(11):
                        self.wfile.write(b"X-Fragment: x\r\n")
                        time.sleep(route.header_drip)
                for k, v in route.headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if route.drip:
                    for i in range(len(body)):
                        self.wfile.write(body[i : i + 1])
                        self.wfile.flush()
                        time.sleep(route.drip)
                elif route.split_at:
                    self.wfile.write(body[: route.split_at])
                    self.wfile.flush()
                    time.sleep(0.1)
                    self.wfile.write(body[route.split_at :])
                else:
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                route.disconnected.set()

    return Handler


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[FixtureServer]:
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
        monkeypatch.delenv(var.lower(), raising=False)
    srv = FixtureServer()
    srv.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(srv))
    srv.httpd.daemon_threads = True
    thread = threading.Thread(
        target=srv.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    yield srv
    srv.httpd.shutdown()
    srv.httpd.server_close()
