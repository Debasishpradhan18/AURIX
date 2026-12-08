"""Playwright-based browser controller supporting Chrome, Edge, and Brave."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover - optional when running without playwright
    async_playwright = None  # type: ignore[assignment]

from aurix.actions import ActionResult
from aurix.security import PolicyError, sanitize_untrusted_text, validate_http_url


BROWSER_CANDIDATES: dict[str, tuple[str, ...]] = {
    "chrome": (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ),
    "edge": (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ),
    "brave": (
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
    ),
}

_SENSITIVE_INTERACT_TERMS = (
    "pay",
    "purchase",
    "buy now",
    "checkout",
    "place order",
    "submit",
    "delete",
    "remove",
    "password",
    "sign in",
    "login",
    "log in",
    "send",
)


def detect_browser_executable(preference: str = "auto") -> tuple[str, str | None]:
    """Return (browser_label, executable_path_or_None) for Chrome, Edge, Brave, or Chromium."""
    pref = (preference or "auto").strip().lower()
    order = ["chrome", "edge", "brave"] if pref == "auto" else [pref]
    if pref == "chromium":
        return "chromium", None

    for name in order:
        for candidate in BROWSER_CANDIDATES.get(name, ()):
            if candidate and Path(candidate).is_file():
                return name, candidate

    if pref == "auto":
        return "chromium", None
    raise FileNotFoundError(
        f"Requested browser '{pref}' was not found in standard Windows installation paths."
    )


class BrowserController:
    """Manages a visible Playwright browser session, tabs, Google search, and page interaction."""

    def __init__(
        self,
        *,
        browser_preference: str = "auto",
        timeout_seconds: float = 25.0,
        playwright_factory: Callable[[], Any] | None = None,
        executable_detector: Callable[[str], tuple[str, str | None]] | None = None,
    ) -> None:
        self.browser_preference = browser_preference
        self.timeout_ms = int(max(3.0, timeout_seconds) * 1000)
        self._playwright_factory = playwright_factory or async_playwright
        self._executable_detector = executable_detector or detect_browser_executable

        self._lock = asyncio.Lock()
        self._pw_cm: Any = None
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._pages: list[Any] = []
        self._active_index: int = 0
        self._active_browser_label: str = ""

    def _prune_closed_pages(self) -> None:
        self._pages = [p for p in self._pages if not p.is_closed()]
        if not self._pages:
            self._active_index = 0
        elif self._active_index >= len(self._pages):
            self._active_index = len(self._pages) - 1

    async def ensure_page(
        self,
        *,
        browser: str | None = None,
        new_tab: bool = False,
    ) -> tuple[Any, str]:
        """Return an open Playwright Page (launching browser lazily if needed)."""
        async with self._lock:
            self._prune_closed_pages()
            pref = (browser or self.browser_preference or "auto").strip().lower()

            if self._browser is None or not self._browser.is_connected():
                if self._playwright_factory is None:
                    raise RuntimeError("playwright is not installed.")
                label, exe_path = self._executable_detector(pref)
                self._pw_cm = self._playwright_factory()
                self._pw = await self._pw_cm.start()
                launch_kwargs: dict[str, Any] = {
                    "headless": False,
                    "args": [
                        "--autoplay-policy=no-user-gesture-required",
                        "--disable-blink-features=AutomationControlled",
                    ],
                }
                if exe_path is not None:
                    launch_kwargs["executable_path"] = exe_path
                self._browser = await self._pw.chromium.launch(**launch_kwargs)
                self._context = await self._browser.new_context(
                    viewport={"width": 1280, "height": 800}
                )
                page = await self._context.new_page()
                page.set_default_timeout(self.timeout_ms)
                self._pages = [page]
                self._active_index = 0
                self._active_browser_label = label
                return page, label

            if new_tab or not self._pages:
                page = await self._context.new_page()
                page.set_default_timeout(self.timeout_ms)
                self._pages.append(page)
                self._active_index = len(self._pages) - 1
            return self._pages[self._active_index], self._active_browser_label

    async def find_page_by_url_substring(self, needle: str) -> Any | None:
        """Return active or first open page whose URL contains `needle`."""
        async with self._lock:
            self._prune_closed_pages()
            if not self._pages:
                return None
            active = self._pages[self._active_index]
            if needle in (active.url or "").lower():
                return active
            for idx, page in enumerate(self._pages):
                if needle in (page.url or "").lower():
                    self._active_index = idx
                    return page
            return None

    async def browser_open_url(
        self,
        url: str,
        browser: str = "auto",
        new_tab: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        """Open a validated http(s) URL in Chrome, Edge, or Brave and verify loaded title/URL."""
        try:
            safe_url = validate_http_url(url)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="browser_open_url",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )

        try:
            page, label = await self.ensure_page(browser=browser, new_tab=new_tab)
            await page.goto(safe_url, wait_until="domcontentloaded")
            title = sanitize_untrusted_text(await page.title(), max_chars=160)
            final_url = str(page.url)
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="browser_open_url",
                status="failed",
                ok=False,
                message=f"Failed to open URL '{safe_url}': {exc}",
                error_code="BROWSER_NAVIGATION_FAILED",
            )

        return ActionResult(
            action_id=action_id,
            tool_name="browser_open_url",
            status="verified",
            ok=True,
            message=f"Opened {final_url} in {label} ({title}).",
            evidence={
                "browser": label,
                "url": final_url,
                "title": title,
                "tab_count": len(self._pages),
            },
        )

    async def browser_search_google(
        self,
        query: str,
        browser: str = "auto",
        new_tab: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        """Search Google via Playwright and return top untrusted search result snippets."""
        search_url = f"https://www.google.com/search?q={quote_plus(query.strip())}"
        try:
            page, label = await self.ensure_page(browser=browser, new_tab=new_tab)
            await page.goto(search_url, wait_until="domcontentloaded")
            final_url = str(page.url)
            title = sanitize_untrusted_text(await page.title(), max_chars=160)

            if "/sorry/" in final_url.lower():
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_search_google",
                    status="failed",
                    ok=False,
                    message=(
                        "Google presented an anti-bot/CAPTCHA check. AURIX cannot bypass CAPTCHAs; "
                        "complete it manually in the browser window if needed."
                    ),
                    evidence={"browser": label, "url": final_url},
                    error_code="CAPTCHA_BLOCKED",
                )

            raw_results = await page.evaluate(
                """() => {
                    const out = [];
                    const headings = document.querySelectorAll('a h3');
                    for (const h3 of headings) {
                        const link = h3.closest('a');
                        if (!link || !link.href) continue;
                        out.push({title: h3.innerText || '', url: link.href});
                        if (out.length >= 5) break;
                    }
                    return out;
                }"""
            )
            results = [
                {
                    "title": sanitize_untrusted_text(str(item.get("title", "")), max_chars=140),
                    "url": str(item.get("url", "")),
                }
                for item in (raw_results or [])
            ]
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="browser_search_google",
                status="failed",
                ok=False,
                message=f"Google search failed: {exc}",
                error_code="BROWSER_SEARCH_FAILED",
            )

        return ActionResult(
            action_id=action_id,
            tool_name="browser_search_google",
            status="verified",
            ok=True,
            message=f"Searched Google in {label} for '{query}' ({len(results)} visible results).",
            evidence={
                "browser": label,
                "url": final_url,
                "title": title,
                "results": results,
            },
        )

    async def browser_manage_tabs(
        self,
        action: str,
        tab_index: int | None = None,
        title_query: str = "",
        *,
        action_id: str,
    ) -> ActionResult:
        """List, create, switch, or close browser tabs."""
        act = action.strip().lower()
        async with self._lock:
            self._prune_closed_pages()
            if act == "new":
                if self._context is None or self._browser is None or not self._browser.is_connected():
                    # Release lock before ensure_page acquires it.
                    pass
                else:
                    page = await self._context.new_page()
                    page.set_default_timeout(self.timeout_ms)
                    self._pages.append(page)
                    self._active_index = len(self._pages) - 1
                    return ActionResult(
                        action_id=action_id,
                        tool_name="browser_manage_tabs",
                        status="verified",
                        ok=True,
                        message=f"Opened new browser tab #{self._active_index + 1}.",
                        evidence={"active_tab": self._active_index + 1, "tab_count": len(self._pages)},
                    )

        if act == "new":
            page, label = await self.ensure_page(new_tab=True)
            return ActionResult(
                action_id=action_id,
                tool_name="browser_manage_tabs",
                status="verified",
                ok=True,
                message=f"Opened new browser tab in {label}.",
                evidence={"active_tab": self._active_index + 1, "tab_count": len(self._pages)},
            )

        async with self._lock:
            self._prune_closed_pages()
            if not self._pages:
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_manage_tabs",
                    status="failed",
                    ok=False,
                    message="No open browser tabs.",
                    error_code="NO_OPEN_TABS",
                )

            if act == "list":
                tabs = []
                for idx, page in enumerate(self._pages):
                    t = sanitize_untrusted_text(await page.title(), max_chars=120)
                    tabs.append(
                        {
                            "tab": idx + 1,
                            "active": idx == self._active_index,
                            "title": t,
                            "url": str(page.url),
                        }
                    )
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_manage_tabs",
                    status="verified",
                    ok=True,
                    message=f"{len(tabs)} browser tab(s) open.",
                    evidence={"tabs": tabs},
                )

            target_idx: int | None = None
            if tab_index is not None:
                if 1 <= tab_index <= len(self._pages):
                    target_idx = tab_index - 1
            elif title_query.strip():
                needle = title_query.strip().lower()
                for idx, page in enumerate(self._pages):
                    title_l = (await page.title()).lower()
                    if needle in title_l or needle in (page.url or "").lower():
                        target_idx = idx
                        break

            if act == "switch":
                if target_idx is None:
                    return ActionResult(
                        action_id=action_id,
                        tool_name="browser_manage_tabs",
                        status="failed",
                        ok=False,
                        message="Could not find the requested tab to switch to.",
                        error_code="TAB_NOT_FOUND",
                    )
                self._active_index = target_idx
                page = self._pages[target_idx]
                await page.bring_to_front()
                title = sanitize_untrusted_text(await page.title(), max_chars=120)
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_manage_tabs",
                    status="verified",
                    ok=True,
                    message=f"Switched to tab #{target_idx + 1}: {title}.",
                    evidence={"active_tab": target_idx + 1, "url": str(page.url), "title": title},
                )

            if act == "close":
                idx_to_close = target_idx if target_idx is not None else self._active_index
                page = self._pages.pop(idx_to_close)
                await page.close()
                self._prune_closed_pages()
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_manage_tabs",
                    status="verified",
                    ok=True,
                    message=f"Closed tab #{idx_to_close + 1}. {len(self._pages)} tab(s) remaining.",
                    evidence={"tab_count": len(self._pages)},
                )

        return ActionResult(
            action_id=action_id,
            tool_name="browser_manage_tabs",
            status="failed",
            ok=False,
            message=f"Unsupported tab action '{action}'.",
            error_code="INVALID_ARGUMENT",
        )

    async def browser_interact(
        self,
        action: str,
        target: str = "",
        value: str = "",
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        """Interact with visible elements on the active page safely."""
        act = action.strip().lower()
        if act in {"click", "type"} and not confirmed:
            combined_l = f"{target} {value}".lower()
            if any(term in combined_l for term in _SENSITIVE_INTERACT_TERMS):
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_interact",
                    status="approval_required",
                    ok=False,
                    message=(
                        f"Confirmation required before '{act}' on sensitive target '{target}'. "
                        "Ask the user to confirm, then retry with confirmed=true."
                    ),
                    error_code="CONFIRMATION_REQUIRED",
                )

        async with self._lock:
            self._prune_closed_pages()
            if not self._pages:
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_interact",
                    status="failed",
                    ok=False,
                    message="No open browser page to interact with.",
                    error_code="NO_OPEN_TABS",
                )
            page = self._pages[self._active_index]

        try:
            if act == "read_text":
                text = await page.inner_text("body")
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_interact",
                    status="verified",
                    ok=True,
                    message="Extracted visible page text (marked as untrusted data).",
                    evidence={
                        "url": str(page.url),
                        "text": sanitize_untrusted_text(text, max_chars=1500),
                    },
                )

            if act == "scroll":
                direction = (value or target or "down").strip().lower()
                delta = -600 if "up" in direction else 600
                await page.mouse.wheel(0, delta)
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_interact",
                    status="verified",
                    ok=True,
                    message=f"Scrolled {'up' if delta < 0 else 'down'} on {page.url}.",
                    evidence={"url": str(page.url), "delta_y": delta},
                )

            if act == "press_key":
                key = (value or target).strip()
                if not key:
                    return ActionResult(
                        action_id=action_id,
                        tool_name="browser_interact",
                        status="failed",
                        ok=False,
                        message="press_key requires a key name in 'value' or 'target'.",
                        error_code="INVALID_ARGUMENT",
                    )
                await page.keyboard.press(key)
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_interact",
                    status="verified",
                    ok=True,
                    message=f"Pressed key '{key}' in browser.",
                    evidence={"url": str(page.url), "key": key},
                )

            if not target.strip():
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_interact",
                    status="failed",
                    ok=False,
                    message=f"Action '{act}' requires a visible element description/selector in 'target'.",
                    error_code="INVALID_ARGUMENT",
                )

            locator = await self._find_visible_locator(page, target.strip())
            if locator is None:
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_interact",
                    status="failed",
                    ok=False,
                    message=f"No visible element matching '{target}' was found on the page.",
                    error_code="ELEMENT_NOT_FOUND",
                )

            if act == "click":
                await locator.click()
                await page.wait_for_load_state("domcontentloaded")
                title = sanitize_untrusted_text(await page.title(), max_chars=120)
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_interact",
                    status="verified",
                    ok=True,
                    message=f"Clicked '{target}'. Current page: {title}.",
                    evidence={"url": str(page.url), "title": title},
                )

            if act == "type":
                await locator.fill(value)
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_interact",
                    status="verified",
                    ok=True,
                    message=f"Entered text into '{target}'.",
                    evidence={"url": str(page.url), "target": target},
                )

            return ActionResult(
                action_id=action_id,
                tool_name="browser_interact",
                status="failed",
                ok=False,
                message=f"Unsupported browser_interact action '{action}'.",
                error_code="INVALID_ARGUMENT",
            )
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="browser_interact",
                status="failed",
                ok=False,
                message=f"Browser interaction '{act}' failed: {exc}",
                error_code="BROWSER_INTERACTION_FAILED",
            )

    async def _find_visible_locator(self, page: Any, target: str) -> Any | None:
        """Locate the first visible matching button, link, input, text, or CSS element."""
        candidates = [
            page.get_by_role("button", name=target),
            page.get_by_role("link", name=target),
            page.get_by_label(target),
            page.get_by_placeholder(target),
            page.get_by_text(target),
            page.locator(target),
        ]
        for group in candidates:
            try:
                loc = group.first
                if await loc.is_visible():
                    return loc
            except Exception:
                continue
        return None

    async def close(self) -> None:
        """Close open Playwright browser, context, and runtime cleanly."""
        async with self._lock:
            for page in list(self._pages):
                try:
                    if not page.is_closed():
                        await page.close()
                except Exception:
                    pass
            self._pages.clear()
            if self._context is not None:
                try:
                    await self._context.close()
                except Exception:
                    pass
                self._context = None
            if self._browser is not None:
                try:
                    await self._browser.close()
                except Exception:
                    pass
                self._browser = None
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
                self._pw = None
            self._pw_cm = None
