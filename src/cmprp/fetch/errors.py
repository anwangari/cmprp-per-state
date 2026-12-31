"""The only exception the fetcher raises."""

KINDS = (
    "http_404",
    "http_4xx",
    "http_5xx",
    "timeout",
    "connect",
    "redirect_loop",
    "bad_redirect",
    "too_large",
    "empty",
    "pdf_parse",
    "zip",
    "snapshot_write",
)


class FetchError(Exception):
    def __init__(self, kind: str, url: str) -> None:
        super().__init__(f"{kind}: {url}")
        self.kind = kind
        self.url = url
