"""Headless Chromium render for pages that build their text with JavaScript."""

from .http import USER_AGENT

RENDER_TIMEOUT_MS = 45_000


def render_with_browser(url: str) -> str:
    """Return the page HTML after scripts ran. Needs `playwright install chromium`."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(user_agent=USER_AGENT)
            page.goto(url, wait_until="networkidle", timeout=RENDER_TIMEOUT_MS)
            return page.content()
        finally:
            browser.close()
