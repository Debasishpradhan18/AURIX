"""YouTube search, verified media playback, autoplay handling, and playback controls."""

from __future__ import annotations

import asyncio
from typing import Any, Callable
from urllib.parse import quote_plus

from aurix.actions import ActionResult
from aurix.security import sanitize_untrusted_text
from aurix.tools.browser_tools import BrowserController


def _score_video_candidate(query: str, title: str) -> int:
    tokens = [t for t in query.lower().split() if len(t) >= 2]
    title_l = title.lower()
    score = sum(1 for tok in tokens if tok in title_l)
    if "official" in title_l:
        score += 1
    if "#shorts" in title_l or "shorts" in title_l:
        score -= 1
    return score


class YouTubeMediaController:
    """Automates YouTube search and playback verification using Playwright."""

    def __init__(
        self,
        browser: BrowserController,
        *,
        on_media_state_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.browser = browser
        self._on_media_state_change = on_media_state_change

    def _notify_media(self, playing: bool) -> None:
        if self._on_media_state_change is not None:
            try:
                self._on_media_state_change(playing)
            except Exception:
                pass

    async def _dismiss_consent_if_present(self, page: Any) -> None:
        for label in ("Accept all", "Reject all", "I agree"):
            try:
                btn = page.get_by_role("button", name=label).first
                if await btn.is_visible():
                    await btn.click()
                    await asyncio.sleep(0.2)
                    return
            except Exception:
                continue

    async def _read_video_state(self, page: Any) -> dict[str, Any]:
        state = await page.evaluate(
            """() => {
                const video = document.querySelector('video');
                if (!video) return {found: false};
                const adShowing = Boolean(
                    document.querySelector('.ad-showing, .ytp-ad-player-overlay')
                );
                return {
                    found: true,
                    paused: Boolean(video.paused),
                    ended: Boolean(video.ended),
                    muted: Boolean(video.muted),
                    volume: Number(video.volume),
                    currentTime: Number(video.currentTime),
                    duration: Number(video.duration || 0),
                    readyState: Number(video.readyState),
                    adPlaying: adShowing,
                };
            }"""
        )
        return dict(state or {"found": False})

    async def youtube_play(
        self,
        query: str,
        result_index: int = 1,
        browser: str = "auto",
        *,
        action_id: str,
    ) -> ActionResult:
        """Search YouTube for `query`, select a result, handle autoplay, and verify playback."""
        cleaned_query = query.strip()
        if not cleaned_query:
            return ActionResult(
                action_id=action_id,
                tool_name="youtube_play",
                status="failed",
                ok=False,
                message="youtube_play requires a non-empty search query.",
                error_code="INVALID_ARGUMENT",
            )

        search_url = f"https://www.youtube.com/results?search_query={quote_plus(cleaned_query)}"
        try:
            page, label = await self.browser.ensure_page(browser=browser)
            await page.goto(search_url, wait_until="domcontentloaded")
            await self._dismiss_consent_if_present(page)

            try:
                await page.wait_for_selector("ytd-video-renderer a#video-title", timeout=10000)
            except Exception:
                pass

            raw_candidates = await page.evaluate(
                """() => {
                    const out = [];
                    const items = document.querySelectorAll('ytd-video-renderer');
                    for (const item of items) {
                        const a = item.querySelector('a#video-title');
                        if (!a) continue;
                        const href = a.getAttribute('href') || '';
                        if (!href.includes('/watch')) continue;
                        const channelEl = item.querySelector('#channel-name a, ytd-channel-name a');
                        out.push({
                            title: (a.innerText || a.getAttribute('title') || '').trim(),
                            href,
                            channel: channelEl ? (channelEl.innerText || '').trim() : '',
                        });
                        if (out.length >= 5) break;
                    }
                    return out;
                }"""
            )
            candidates = [
                {
                    "index": idx + 1,
                    "title": sanitize_untrusted_text(str(c.get("title", "")), max_chars=140),
                    "channel": sanitize_untrusted_text(str(c.get("channel", "")), max_chars=80),
                    "href": str(c.get("href", "")),
                }
                for idx, c in enumerate(raw_candidates or [])
                if c.get("href")
            ]

            if not candidates:
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_play",
                    status="failed",
                    ok=False,
                    message=f"No playable YouTube videos found for '{cleaned_query}'.",
                    evidence={"query": cleaned_query, "browser": label, "candidates": []},
                    error_code="NO_RESULTS",
                )

            chosen_idx = max(1, min(len(candidates), int(result_index))) - 1
            if result_index == 1 and len(candidates) > 1:
                best_pos = max(
                    range(len(candidates)),
                    key=lambda idx: (_score_video_candidate(cleaned_query, candidates[idx]["title"]), -idx),
                )
                chosen_idx = best_pos

            chosen = candidates[chosen_idx]
            target_href = chosen["href"]
            watch_url = (
                target_href
                if target_href.startswith("http")
                else f"https://www.youtube.com{target_href}"
            )
            await page.goto(watch_url, wait_until="domcontentloaded")
            await page.wait_for_selector("video", timeout=10000)
            await asyncio.sleep(0.35)

            state1 = await self._read_video_state(page)
            if state1.get("found") and state1.get("paused"):
                # Handle browser autoplay restriction by triggering explicit user-gesture play.
                try:
                    play_btn = page.locator(".ytp-play-button").first
                    if await play_btn.is_visible():
                        await play_btn.click()
                    else:
                        await page.locator("video").first.click()
                except Exception:
                    await page.keyboard.press("k")
                await asyncio.sleep(0.45)
                state1 = await self._read_video_state(page)

            await asyncio.sleep(0.45)
            state2 = await self._read_video_state(page)
            page_title = sanitize_untrusted_text(await page.title(), max_chars=140)

            t1 = float(state1.get("currentTime", 0.0))
            t2 = float(state2.get("currentTime", 0.0))
            playing = bool(state2.get("found")) and not bool(state2.get("paused")) and (
                t2 > t1 or t2 > 0.05 or int(state2.get("readyState", 0)) >= 3
            )

            if playing:
                self._notify_media(True)
                ad_note = " (an ad is currently playing before the video)" if state2.get("adPlaying") else ""
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_play",
                    status="verified",
                    ok=True,
                    message=f"Playing '{chosen['title']}' on YouTube in {label}{ad_note}.",
                    evidence={
                        "browser": label,
                        "url": str(page.url),
                        "page_title": page_title,
                        "selected": chosen,
                        "candidates": candidates,
                        "video_state": state2,
                    },
                )

            self._notify_media(False)
            return ActionResult(
                action_id=action_id,
                tool_name="youtube_play",
                status="unverified",
                ok=False,
                message=(
                    f"Opened '{chosen['title']}' on YouTube, but playback appears paused "
                    "(possible browser autoplay restriction or ad prompt)."
                ),
                evidence={
                    "browser": label,
                    "url": str(page.url),
                    "selected": chosen,
                    "candidates": candidates,
                    "video_state": state2,
                },
                error_code="AUTOPLAY_BLOCKED",
            )
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="youtube_play",
                status="failed",
                ok=False,
                message=f"YouTube playback failed for '{cleaned_query}': {exc}",
                error_code="YOUTUBE_FAILED",
            )

    async def youtube_control(
        self,
        action: str,
        value: int | None = None,
        *,
        action_id: str,
    ) -> ActionResult:
        """Pause, resume, mute, unmute, adjust player volume, skip next, or inspect YouTube."""
        act = action.strip().lower()
        page = await self.browser.find_page_by_url_substring("youtube.com")
        if page is None:
            return ActionResult(
                action_id=action_id,
                tool_name="youtube_control",
                status="failed",
                ok=False,
                message="No active YouTube tab is open.",
                error_code="NO_ACTIVE_YOUTUBE_PAGE",
            )

        try:
            state = await self._read_video_state(page)
            if not state.get("found"):
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_control",
                    status="failed",
                    ok=False,
                    message="No YouTube video player found on the active page.",
                    error_code="VIDEO_NOT_FOUND",
                )

            if act == "status":
                title = sanitize_untrusted_text(await page.title(), max_chars=140)
                playing = not bool(state.get("paused"))
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_control",
                    status="verified",
                    ok=True,
                    message=(
                        f"YouTube '{title}' is {'playing' if playing else 'paused'} "
                        f"at {round(float(state.get('volume', 1.0)) * 100)}% player volume."
                    ),
                    evidence={"url": str(page.url), "title": title, "video_state": state},
                )

            if act == "pause":
                await page.evaluate("() => { const v = document.querySelector('video'); if (v) v.pause(); }")
                await asyncio.sleep(0.15)
                after = await self._read_video_state(page)
                if not after.get("paused"):
                    return ActionResult(
                        action_id=action_id,
                        tool_name="youtube_control",
                        status="failed",
                        ok=False,
                        message="Attempted to pause YouTube, but video remained playing.",
                        evidence={"video_state": after},
                        error_code="PAUSE_FAILED",
                    )
                self._notify_media(False)
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_control",
                    status="verified",
                    ok=True,
                    message="Paused YouTube playback.",
                    evidence={"url": str(page.url), "video_state": after},
                )

            if act == "resume":
                await page.evaluate(
                    "async () => { const v = document.querySelector('video'); if (v) await v.play(); }"
                )
                await asyncio.sleep(0.25)
                after = await self._read_video_state(page)
                if after.get("paused"):
                    return ActionResult(
                        action_id=action_id,
                        tool_name="youtube_control",
                        status="unverified",
                        ok=False,
                        message="Attempted to resume YouTube, but playback stayed paused.",
                        evidence={"video_state": after},
                        error_code="AUTOPLAY_BLOCKED",
                    )
                self._notify_media(True)
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_control",
                    status="verified",
                    ok=True,
                    message="Resumed YouTube playback.",
                    evidence={"url": str(page.url), "video_state": after},
                )

            if act in {"mute", "unmute"}:
                want_muted = act == "mute"
                await page.evaluate(
                    "(m) => { const v = document.querySelector('video'); if (v) v.muted = m; }",
                    want_muted,
                )
                after = await self._read_video_state(page)
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_control",
                    status="verified",
                    ok=True,
                    message=f"{'Muted' if after.get('muted') else 'Unmuted'} YouTube player.",
                    evidence={"url": str(page.url), "video_state": after},
                )

            if act == "volume":
                if value is None or not 0 <= int(value) <= 100:
                    return ActionResult(
                        action_id=action_id,
                        tool_name="youtube_control",
                        status="failed",
                        ok=False,
                        message="youtube_control action 'volume' requires 'value' between 0 and 100.",
                        error_code="INVALID_ARGUMENT",
                    )
                target_vol = max(0.0, min(1.0, int(value) / 100.0))
                await page.evaluate(
                    "(vol) => { const v = document.querySelector('video'); if (v) { v.muted = false; v.volume = vol; } }",
                    target_vol,
                )
                after = await self._read_video_state(page)
                pct = int(round(float(after.get("volume", target_vol)) * 100))
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_control",
                    status="verified",
                    ok=True,
                    message=f"Set YouTube player volume to {pct}%.",
                    evidence={"url": str(page.url), "video_state": after},
                )

            if act == "next":
                next_btn = page.locator(".ytp-next-button").first
                if await next_btn.is_visible():
                    await next_btn.click()
                    await asyncio.sleep(0.5)
                    title = sanitize_untrusted_text(await page.title(), max_chars=140)
                    return ActionResult(
                        action_id=action_id,
                        tool_name="youtube_control",
                        status="verified",
                        ok=True,
                        message=f"Skipped to next YouTube video: {title}.",
                        evidence={"url": str(page.url), "title": title},
                    )
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_control",
                    status="failed",
                    ok=False,
                    message="Next video button is not available on the player.",
                    error_code="ELEMENT_NOT_FOUND",
                )

            return ActionResult(
                action_id=action_id,
                tool_name="youtube_control",
                status="failed",
                ok=False,
                message=f"Unsupported youtube_control action '{action}'.",
                error_code="INVALID_ARGUMENT",
            )
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="youtube_control",
                status="failed",
                ok=False,
                message=f"YouTube control '{act}' failed: {exc}",
                error_code="YOUTUBE_FAILED",
            )
