"""Regression tests ensuring Playwright's sync driver pipe is never blocked by raw input() or time.sleep()."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from bulkdl.adapters import AdapterContext
from bulkdl.browser_session import (
    has_blocking_playwright_input,
    sleep_with_browser,
    wait_for_user_input,
)


class _FakeContext:
    def __init__(self, pages: list[_FakePage]) -> None:
        self.pages = pages


class _FakePage:
    def __init__(self, closed: bool = False) -> None:
        self.closed = closed
        self.waits: list[int] = []
        self.context: _FakeContext | None = None

    def is_closed(self) -> bool:
        return self.closed

    def wait_for_timeout(self, ms: int) -> None:
        if self.closed:
            raise RuntimeError("Target page has been closed")
        self.waits.append(ms)
        time.sleep(ms / 1000.0)


def test_wait_for_user_input_pumps_playwright_while_waiting() -> None:
    page = _FakePage()
    seen_prompts: list[str] = []

    def slow_input(prompt: str) -> str:
        seen_prompts.append(prompt)
        time.sleep(0.18)
        return "done"

    ans = wait_for_user_input(page, "Press enter: ", poll_ms=30, input_fn=slow_input)
    assert ans == "done"
    assert seen_prompts == ["Press enter: "]
    assert len(page.waits) >= 2


def test_wait_for_user_input_propagates_eof() -> None:
    page = _FakePage()

    def eof_input(_prompt: str) -> str:
        raise EOFError

    with pytest.raises(EOFError):
        wait_for_user_input(page, "Prompt: ", poll_ms=25, input_fn=eof_input)


def test_wait_for_user_input_falls_back_to_other_open_tab_when_original_closed() -> None:
    closed_tab = _FakePage(closed=True)
    open_tab = _FakePage(closed=False)
    ctx = _FakeContext([closed_tab, open_tab])
    closed_tab.context = ctx
    open_tab.context = ctx

    def slow_input(_prompt: str) -> str:
        time.sleep(0.1)
        return "ok"

    ans = wait_for_user_input(closed_tab, "Prompt: ", poll_ms=25, input_fn=slow_input)
    assert ans == "ok"
    assert closed_tab.waits == []
    assert len(open_tab.waits) >= 1


def test_sleep_with_browser_pumps_playwright_events() -> None:
    page = _FakePage()
    sleep_with_browser(page, 0.12, poll_ms=40)
    assert len(page.waits) >= 2
    assert sum(page.waits) >= 80


def test_adapter_context_exposes_non_blocking_browser_helpers(tmp_path: Path, monkeypatch) -> None:
    page = _FakePage()
    ctx = AdapterContext(
        adapter_name="demo",
        output_dir=tmp_path / "dl",
        browser_profile_dir=tmp_path / "profile",
        limit_new=5,
        max_pages=2,
        dry_run=True,
        delay_override=None,
        headless=False,
        is_already_downloaded=lambda _item: False,
        on_downloaded=lambda _item, _f: None,
        on_skipped=lambda _item: None,
        on_failed=lambda _item, _r: None,
    )

    monkeypatch.setattr("builtins.input", lambda _prompt="": "continue")
    assert ctx.wait_for_user(page, "Wait: ") == "continue"

    ctx.sleep_with_browser(page, 0.06)
    assert len(page.waits) >= 1


def test_has_blocking_playwright_input_detection() -> None:
    bad_code = (
        "from playwright.sync_api import sync_playwright\n"
        "def pause():\n"
        "    return input('press enter')\n"
    )
    good_code = (
        "from playwright.sync_api import sync_playwright\n"
        "from bulkdl.browser_session import wait_for_user_input\n"
        "def pause(page, ctx):\n"
        "    # never call input() directly\n"
        "    ctx.wait_for_user(page, 'press enter')\n"
        "    return wait_for_user_input(page, 'press enter')\n"
    )
    assert has_blocking_playwright_input(bad_code) is True
    assert has_blocking_playwright_input(good_code) is False


def test_no_raw_blocking_input_in_bulkdl_playwright_modules() -> None:
    src_root = Path(__file__).resolve().parent.parent / "src" / "bulkdl"
    for rel in ("inspector.py", "engines/browser_engine.py"):
        source = (src_root / rel).read_text(encoding="utf-8")
        assert not has_blocking_playwright_input(source), (
            f"{rel} must use wait_for_user_input() instead of raw input() while Playwright is open"
        )
