"""
browser.py — Persistent Chromium browser control for Agent Runtime.
Uses Playwright with a persistent browser profile stored in AGENT_BROWSER_DIR.
Profile survives container restarts (it lives on a named volume).
"""
import asyncio
import base64
import os
from pathlib import Path

from playwright.async_api import async_playwright, Browser, BrowserContext, Page

BROWSER_DIR = Path(os.environ.get("AGENT_BROWSER_DIR", "/browser-profile"))
BROWSER_DIR.mkdir(parents=True, exist_ok=True)

_playwright = None
_context: BrowserContext | None = None
_page: Page | None = None


async def _get_context() -> BrowserContext:
    global _playwright, _context
    if _context is None:
        _playwright = await async_playwright().start()
        _context = await _playwright.chromium.launch_persistent_context(
            user_data_dir=str(BROWSER_DIR),
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        )
    return _context


async def _get_page() -> Page:
    global _page
    ctx = await _get_context()
    if _page is None or _page.is_closed():
        pages = ctx.pages
        _page = pages[0] if pages else await ctx.new_page()
    return _page


async def navigate(url: str) -> dict:
    """Navigate to a URL and return page title + final URL."""
    page = await _get_page()
    response = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
    return {
        "url": page.url,
        "title": await page.title(),
        "status": response.status if response else None,
    }


async def screenshot() -> str:
    """Return a base64-encoded PNG screenshot of the current page."""
    page = await _get_page()
    data = await page.screenshot(type="png", full_page=False)
    return base64.b64encode(data).decode()


async def get_content() -> str:
    """Return the full HTML content of the current page."""
    page = await _get_page()
    return await page.content()


async def click(selector: str) -> dict:
    page = await _get_page()
    await page.click(selector)
    return {"action": "click", "selector": selector, "url": page.url}


async def type_text(selector: str, text: str) -> dict:
    page = await _get_page()
    await page.fill(selector, text)
    return {"action": "type", "selector": selector}


async def evaluate(script: str) -> object:
    """Run arbitrary JavaScript in the page context."""
    page = await _get_page()
    return await page.evaluate(script)


async def new_tab() -> dict:
    ctx = await _get_context()
    global _page
    _page = await ctx.new_page()
    return {"tab": "new", "url": _page.url}


async def close_browser():
    global _playwright, _context, _page
    if _context:
        await _context.close()
    if _playwright:
        await _playwright.stop()
    _context = None
    _page = None
    _playwright = None
