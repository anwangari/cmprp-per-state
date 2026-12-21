"""Headless Chromium render for pages that build their text with JavaScript."""

from dataclasses import dataclass

from .http import USER_AGENT

RENDER_TIMEOUT_MS = 45_000


@dataclass
class Rendered:
    html: str
    final_url: str | None = None
    status: int | None = None


def render_with_browser(url: str) -> Rendered:
    """Return the DOM HTML after scripts ran. Needs `playwright install chromium`."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(user_agent=USER_AGENT)
            response = page.goto(
                url, wait_until="networkidle", timeout=RENDER_TIMEOUT_MS
            )
            status = response.status if response else None
            return Rendered(page.content(), page.url, status)
        finally:
            browser.close()
