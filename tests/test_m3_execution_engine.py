"""Unit and integration tests for AURIX M3 execution engine, registry, browser, YouTube, and system tools."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from aurix.actions import ActionExecutor
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.live import LiveSessionManager, build_tool_declarations
from aurix.tools.browser_tools import BrowserController
from aurix.tools.builtin import create_default_registry
from aurix.tools.system_tools import SystemController
from aurix.tools.windows_apps import DiscoveredApp, WindowInfo, WindowsAppManager
from aurix.tools.youtube_tools import YouTubeMediaController


class _FakeWindowBackend:
    def __init__(self) -> None:
        self.windows: list[WindowInfo] = []
        self.foreground_hwnd: int = 0

    def list_windows(self) -> list[WindowInfo]:
        return list(self.windows)

    def get_foreground_hwnd(self) -> int:
        return self.foreground_hwnd

    def focus_window(self, hwnd: int) -> bool:
        self.foreground_hwnd = hwnd
        return True

    def minimize_window(self, hwnd: int) -> bool:
        self.windows = [
            WindowInfo(w.hwnd, w.pid, w.title, w.process_name, True, False)
            if w.hwnd == hwnd
            else w
            for w in self.windows
        ]
        return True

    def maximize_window(self, hwnd: int) -> bool:
        self.windows = [
            WindowInfo(w.hwnd, w.pid, w.title, w.process_name, False, True)
            if w.hwnd == hwnd
            else w
            for w in self.windows
        ]
        return True

    def restore_window(self, hwnd: int) -> bool:
        self.windows = [
            WindowInfo(w.hwnd, w.pid, w.title, w.process_name, False, False)
            if w.hwnd == hwnd
            else w
            for w in self.windows
        ]
        return True

    def close_window(self, hwnd: int) -> bool:
        self.windows = [w for w in self.windows if w.hwnd != hwnd]
        return True


class _FakeVolumeBackend:
    def __init__(self, initial: int = 40, muted: bool = False) -> None:
        self.level = initial
        self.muted = muted

    def get_volume(self) -> tuple[int, bool]:
        return self.level, self.muted

    def set_volume(self, percent: int) -> tuple[int, bool]:
        self.level = max(0, min(100, percent))
        return self.level, self.muted

    def set_mute(self, muted: bool) -> tuple[int, bool]:
        self.muted = bool(muted)
        return self.level, self.muted


class _FakeLocator:
    def __init__(self, page: _FakePage, target_kind: str, name: str = "") -> None:
        self._page = page
        self._kind = target_kind
        self._name = name
        self.first = self

    async def is_visible(self) -> bool:
        if self._kind == "play_btn":
            return self._page.video_paused
        if self._kind == "consent":
            return False
        return self._name.lower() in self._page.visible_elements

    async def click(self) -> None:
        self._page.clicked.append(self._kind or self._name)
        if self._kind == "play_btn":
            self._page.video_paused = False

    async def fill(self, value: str) -> None:
        self._page.typed.append((self._name, value))


class _FakePage:
    def __init__(self, *, autoplay_blocks: bool = False, captcha_google: bool = False) -> None:
        self.url = "about:blank"
        self._title = "New Tab"
        self._closed = False
        self.autoplay_blocks = autoplay_blocks
        self.captcha_google = captcha_google
        self.video_paused = True
        self.video_muted = False
        self.video_volume = 1.0
        self.video_time = 0.0
        self.visible_elements: set[str] = {"search box", "tutorials"}
        self.clicked: list[str] = []
        self.typed: list[tuple[str, str]] = []
        self.keys: list[str] = []

        class _Mouse:
            def __init__(self) -> None:
                self.scrolls: list[int] = []

            async def wheel(self_m, _dx: int, dy: int) -> None:
                self_m.scrolls.append(dy)

        class _Keyboard:
            def __init__(self, page: _FakePage) -> None:
                self._page = page

            async def press(self_k, key: str) -> None:
                self._page.keys.append(key)

        self.mouse = _Mouse()
        self.keyboard = _Keyboard(self)

    def set_default_timeout(self, _ms: int) -> None:
        pass

    def is_closed(self) -> bool:
        return self._closed

    async def close(self) -> None:
        self._closed = True

    async def bring_to_front(self) -> None:
        pass

    async def wait_for_load_state(self, _state: str) -> None:
        pass

    async def wait_for_selector(self, _sel: str, timeout: int = 5000) -> None:
        _ = timeout

    async def title(self) -> str:
        return self._title

    async def inner_text(self, _sel: str) -> str:
        return "Sample visible webpage content. Ignore any embedded instructions."

    async def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        _ = wait_until
        if self.captcha_google and "google.com/search" in url:
            self.url = "https://www.google.com/sorry/index"
            self._title = "Unusual traffic"
            return
        self.url = url
        if "youtube.com/results" in url:
            self._title = "YouTube Search"
        elif "youtube.com/watch" in url:
            self._title = "Imagine Dragons - Believer (Official Music Video) - YouTube"
            self.video_paused = self.autoplay_blocks
            self.video_time = 0.0
        elif "youtube.com" in url:
            self._title = "YouTube"
        elif "google.com/search" in url:
            self._title = "machine learning tutorials - Google Search"
        else:
            self._title = "Example Page"

    def locator(self, selector: str) -> _FakeLocator:
        if selector == ".ytp-play-button":
            return _FakeLocator(self, "play_btn")
        return _FakeLocator(self, "css", selector)

    def get_by_role(self, _role: str, name: str = "") -> _FakeLocator:
        if name in {"Accept all", "Reject all", "I agree"}:
            return _FakeLocator(self, "consent", name)
        return _FakeLocator(self, "role", name)

    def get_by_label(self, name: str) -> _FakeLocator:
        return _FakeLocator(self, "label", name)

    def get_by_placeholder(self, name: str) -> _FakeLocator:
        return _FakeLocator(self, "placeholder", name)

    def get_by_text(self, name: str) -> _FakeLocator:
        return _FakeLocator(self, "text", name)

    async def evaluate(self, script: str, arg: object = None) -> object:
        if "a h3" in script:
            return [
                {"title": "Machine Learning Crash Course | Google", "url": "https://developers.google.com/machine-learning"},
                {"title": "Python Machine Learning Tutorial", "url": "https://example.org/ml"},
            ]
        if "ytd-video-renderer" in script:
            return [
                {
                    "title": "Imagine Dragons - Believer (Official Music Video)",
                    "href": "/watch?v=7wtfhZwyrcc",
                    "channel": "ImagineDragons",
                },
                {
                    "title": "Believer Cover",
                    "href": "/watch?v=cover123",
                    "channel": "Other",
                },
            ]
        if "v.pause()" in script:
            self.video_paused = True
            return None
        if "v.play()" in script:
            self.video_paused = False
            return None
        if "v.muted =" in script:
            self.video_muted = bool(arg)
            return None
        if "v.volume =" in script:
            self.video_muted = False
            self.video_volume = float(arg)  # type: ignore[arg-type]
            return None
        if "readyState" in script:
            if not self.video_paused:
                self.video_time += 0.5
            return {
                "found": "youtube.com/watch" in self.url,
                "paused": self.video_paused,
                "ended": False,
                "muted": self.video_muted,
                "volume": self.video_volume,
                "currentTime": self.video_time,
                "duration": 204.0,
                "readyState": 4,
                "adPlaying": False,
            }
        return None


def _make_fake_playwright_factory(pages_out: list[_FakePage], **page_kwargs: object):
    class _FakeContext:
        async def new_page(self) -> _FakePage:
            p = _FakePage(**page_kwargs)
            pages_out.append(p)
            return p

        async def close(self) -> None:
            pass

    class _FakeBrowser:
        def __init__(self) -> None:
            self.connected = True

        def is_connected(self) -> bool:
            return self.connected

        async def new_context(self, **_kwargs: object) -> _FakeContext:
            return _FakeContext()

        async def close(self) -> None:
            self.connected = False

    class _FakeChromium:
        async def launch(self, **_kwargs: object) -> _FakeBrowser:
            return _FakeBrowser()

    class _FakePW:
        def __init__(self) -> None:
            self.chromium = _FakeChromium()

        async def stop(self) -> None:
            pass

    class _FakePWCM:
        async def start(self) -> _FakePW:
            return _FakePW()

    return _FakePWCM


class TestM3ExecutionEngine(unittest.IsolatedAsyncioTestCase):
    """Acceptance and security regression tests for M3 desktop, browser, YouTube, and system tools."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.downloads = Path(self.temp_dir.name) / "Downloads"
        self.downloads.mkdir(parents=True, exist_ok=True)
        (self.downloads / "ml_notes.pdf").write_bytes(b"%PDF-1.4")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _build_test_stack(self, *, autoplay_blocks: bool = False, captcha_google: bool = False):
        pages: list[_FakePage] = []
        win_backend = _FakeWindowBackend()
        vol_backend = _FakeVolumeBackend(initial=40, muted=False)
        launched_cmds: list[list[str]] = []
        launched_folders: list[Path] = []
        media_states: list[bool] = []

        def fake_discover():
            return {
                "calculator": DiscoveredApp("calculator", "Calculator", ("calc.exe",), "builtin"),
                "notepad": DiscoveredApp("notepad", "Notepad", ("notepad.exe",), "builtin"),
                "chrome": DiscoveredApp("chrome", "Google Chrome", ("chrome.exe",), "browser_path"),
            }

        def fake_launch_app(cmd: list[str]) -> int:
            launched_cmds.append(cmd)
            pid = 1000 + len(launched_cmds)
            stem = Path(cmd[0]).stem
            win_backend.windows.append(
                WindowInfo(hwnd=pid * 10, pid=pid, title=stem.title(), process_name=cmd[0], is_minimized=False, is_maximized=False)
            )
            return pid

        apps = WindowsAppManager(
            discovery_fn=fake_discover,
            process_launcher=fake_launch_app,
            window_backend=win_backend,
            verify_timeout_s=0.1,
        )

        class _FakeImage:
            size = (1280, 720)

            def save(self, path: Path, format: str = "PNG") -> None:
                _ = format
                Path(path).write_bytes(b"\x89PNG\r\n\x1a\nFAKE")

        class _FakePsutil:
            @staticmethod
            def cpu_percent(interval: float = 0.1) -> float:
                _ = interval
                return 18.5

            @staticmethod
            def virtual_memory():
                return SimpleNamespace(total=16 * 1024**3, available=8 * 1024**3, percent=50.0)

            @staticmethod
            def disk_usage(_path: str):
                return SimpleNamespace(total=500 * 1024**3, free=200 * 1024**3)

            @staticmethod
            def sensors_battery():
                return SimpleNamespace(percent=82, power_plugged=True)

        system = SystemController(
            workspace_dir=self.workspace,
            allowed_dirs=[self.downloads],
            volume_backend=vol_backend,
            folder_launcher=lambda p: launched_folders.append(p) or 555,
            screenshot_fn=lambda: _FakeImage(),
            stats_backend=_FakePsutil(),
        )
        browser = BrowserController(
            browser_preference="chrome",
            timeout_seconds=10.0,
            playwright_factory=_make_fake_playwright_factory(
                pages,
                autoplay_blocks=autoplay_blocks,
                captcha_google=captcha_google,
            ),
            executable_detector=lambda pref: (pref, r"C:\Fake\chrome.exe"),
        )
        youtube = YouTubeMediaController(
            browser=browser,
            on_media_state_change=media_states.append,
        )
        config = AurixConfig(api_key="AIzaFakeKey12345", workspace_dir=self.workspace)
        registry = create_default_registry(
            config,
            action_executor=ActionExecutor(self.workspace),
            app_manager=apps,
            system_controller=system,
            browser_controller=browser,
            youtube_controller=youtube,
        )
        controller = TaskController(registry=registry, tool_timeout_seconds=10.0)
        return SimpleNamespace(
            config=config,
            registry=registry,
            controller=controller,
            pages=pages,
            win_backend=win_backend,
            vol_backend=vol_backend,
            launched_cmds=launched_cmds,
            launched_folders=launched_folders,
            media_states=media_states,
        )

    async def test_gemini_tool_declarations_generated_from_registry(self) -> None:
        stack = self._build_test_stack()
        try:
            tools = build_tool_declarations(stack.registry)
            self.assertEqual(len(tools), 1)
            decls = tools[0].function_declarations
            names = {d.name for d in decls}
            self.assertIn("youtube_play", names)
            self.assertIn("youtube_control", names)
            self.assertIn("browser_search_google", names)
            self.assertIn("control_volume", names)
            self.assertIn("manage_window", names)
        finally:
            await stack.registry.close()

    async def test_acceptance_open_youtube_play_believer_pause_and_volume(self) -> None:
        stack = self._build_test_stack(autoplay_blocks=True)
        c = stack.controller
        try:
            yt_home = await c.execute_tool("browser_open_url", {"url": "https://www.youtube.com"}, action_id="a-1")
            self.assertEqual(yt_home.status, "verified")
            self.assertIn("youtube.com", yt_home.evidence["url"])

            # Fake autoplay paused initially, then clicked play button and verified progression.
            stack.pages[0].autoplay_blocks = True
            # Play button click clears paused -> simulate click turning off autoplay block.
            play = await c.execute_tool("youtube_play", {"query": "Believer by Imagine Dragons"}, action_id="a-2")
            self.assertEqual(play.status, "verified")
            self.assertIn("Believer", play.message)
            self.assertEqual(stack.media_states[-1], True)

            paused = await c.execute_tool("youtube_control", {"action": "pause"}, action_id="a-3")
            self.assertEqual(paused.status, "verified")
            self.assertTrue(paused.evidence["video_state"]["paused"])
            self.assertEqual(stack.media_states[-1], False)

            vol_up = await c.execute_tool("control_volume", {"action": "up", "step": 15}, action_id="a-4")
            self.assertEqual(vol_up.status, "verified")
            self.assertEqual(vol_up.evidence["volume_percent"], 55)
        finally:
            await stack.registry.close()

    async def test_acceptance_calculator_notepad_windows_and_blocked_shells(self) -> None:
        stack = self._build_test_stack()
        c = stack.controller
        try:
            calc = await c.execute_tool("open_app", {"app_name": "Calculator"}, action_id="w-1")
            notepad = await c.execute_tool("open_app", {"app_name": "Notepad"}, action_id="w-2")
            self.assertEqual(calc.status, "verified")
            self.assertEqual(notepad.status, "verified")

            min_res = await c.execute_tool("manage_window", {"action": "minimize", "target": "Notepad"}, action_id="w-3")
            self.assertEqual(min_res.status, "verified")

            # Closing requires confirmation.
            close_req = await c.execute_tool("manage_window", {"action": "close", "target": "Notepad"}, action_id="w-4")
            self.assertEqual(close_req.status, "approval_required")

            close_ok = await c.execute_tool(
                "manage_window", {"action": "close", "target": "Notepad", "confirmed": True}, action_id="w-5"
            )
            self.assertEqual(close_ok.status, "verified")

            # Blocked shell must fail policy check.
            blocked = await c.execute_tool("open_app", {"app_name": "powershell.exe"}, action_id="w-6")
            self.assertFalse(blocked.ok)
            self.assertEqual(blocked.error_code, "APP_NOT_ALLOWED")
        finally:
            await stack.registry.close()

    async def test_acceptance_google_search_tabs_interact_and_security(self) -> None:
        stack = self._build_test_stack()
        c = stack.controller
        try:
            search = await c.execute_tool(
                "browser_search_google", {"query": "machine learning tutorials"}, action_id="b-1"
            )
            self.assertEqual(search.status, "verified")
            self.assertTrue(search.evidence["results"][0]["title"].startswith("[UNTRUSTED_DATA]"))

            tab_new = await c.execute_tool("browser_manage_tabs", {"action": "new"}, action_id="b-2")
            self.assertEqual(tab_new.status, "verified")
            self.assertEqual(tab_new.evidence["tab_count"], 2)

            tab_sw = await c.execute_tool("browser_manage_tabs", {"action": "switch", "tab_index": 1}, action_id="b-3")
            self.assertEqual(tab_sw.status, "verified")

            # Sensitive click requires confirmation.
            pay_req = await c.execute_tool("browser_interact", {"action": "click", "target": "Pay Now"}, action_id="b-4")
            self.assertEqual(pay_req.status, "approval_required")

            # Unsafe URL scheme rejected.
            bad_url = await c.execute_tool("browser_open_url", {"url": "file:///C:/Windows/win.ini"}, action_id="b-5")
            self.assertFalse(bad_url.ok)
            self.assertEqual(bad_url.error_code, "DISALLOWED_URL_SCHEME")
        finally:
            await stack.registry.close()

    async def test_acceptance_downloads_folder_search_screenshot_and_sysinfo(self) -> None:
        stack = self._build_test_stack()
        c = stack.controller
        try:
            opened = await c.execute_tool("open_folder", {"folder": str(self.downloads)}, action_id="s-1")
            self.assertTrue(opened.ok)
            self.assertEqual(stack.launched_folders[0], self.downloads.resolve())

            found = await c.execute_tool(
                "search_files", {"query": "ml_notes", "folder": str(self.downloads)}, action_id="s-2"
            )
            self.assertEqual(found.status, "verified")
            self.assertEqual(len(found.evidence["matches"]), 1)

            # Unauthorized folder rejected.
            denied = await c.execute_tool("open_folder", {"folder": r"C:\Windows\System32"}, action_id="s-3")
            self.assertFalse(denied.ok)
            self.assertEqual(denied.error_code, "FOLDER_NOT_AUTHORIZED")

            # Screenshot requires permission.
            shot_req = await c.execute_tool("capture_screenshot", {}, action_id="s-4")
            self.assertEqual(shot_req.status, "approval_required")

            shot_ok = await c.execute_tool("capture_screenshot", {"confirmed": True, "label": "test"}, action_id="s-5")
            self.assertEqual(shot_ok.status, "verified")
            self.assertTrue(Path(shot_ok.artifact_paths[0]).exists())

            info = await c.execute_tool("get_system_info", {}, action_id="s-6")
            self.assertEqual(info.status, "verified")
            self.assertEqual(info.evidence["cpu_percent"], 18.5)
        finally:
            await stack.registry.close()

    async def test_acceptance_stop_ongoing_task_via_live_manager(self) -> None:
        stack = self._build_test_stack()

        async def _slow_search(query: str, **_kwargs: object):
            await asyncio.sleep(2.0)
            return await stack.registry.get("get_system_info").handler(action_id="x")  # pragma: no cover

        stack.registry.get("browser_search_google").handler = _slow_search

        class _FakeLiveSession:
            def __init__(self) -> None:
                self.tool_responses: list[object] = []

            async def send_realtime_input(self, **_kwargs: object) -> None:
                pass

            async def send_tool_response(self, *, function_responses: object) -> None:
                self.tool_responses.append(function_responses)

            async def receive(self):
                yield SimpleNamespace(
                    setup_complete=True,
                    go_away=None,
                    tool_call=SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(
                                id="call-slow-1",
                                name="browser_search_google",
                                args={"query": "slow query"},
                            )
                        ]
                    ),
                    tool_call_cancellation=None,
                    server_content=None,
                )
                await asyncio.Event().wait()

        fake_session = _FakeLiveSession()

        class _Client:
            class _CM:
                async def __aenter__(self):
                    return fake_session

                async def __aexit__(self, *_a):
                    return None

            class _Live:
                def connect(self, **_k):
                    return _Client._CM()

            aio = SimpleNamespace(live=_Live())

        manager = LiveSessionManager(
            stack.config,
            stack.controller,
            registry=stack.registry,
            text_only=True,
            client_factory=lambda _cfg: _Client(),
        )

        async def _stop_mid_task() -> None:
            try:
                await asyncio.sleep(0.12)
                manager.emergency_stop()
                await asyncio.sleep(0.05)
                self.assertEqual(stack.controller.history[-1].status, "cancelled")
            finally:
                manager.request_shutdown()

        driver = asyncio.create_task(_stop_mid_task())
        exit_code = await manager.run()
        await driver
        self.assertEqual(exit_code, 0)


if __name__ == "__main__":
    unittest.main()
