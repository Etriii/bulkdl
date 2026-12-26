"""Helpers that keep Playwright's sync driver pipe alive during user pauses and delays.

Why this exists:
Playwright launches Chromium with `--remote-debugging-pipe` and attaches to new tabs/iframes
with `Target.setAutoAttach({ waitForDebuggerOnStart: true })`. When Python blocks on the main
thread (e.g. raw `input()` or long `time.sleep()`), `playwright.sync_api` stops draining the
Node.js driver's stdout pipe. On Windows (4 KB pipe buffer), the driver blocks on stdout and
stops resuming new tabs/navigations in Chromium, making the browser appear frozen / offline.

Always use `wait_for_user_input(page, prompt)` and `sleep_with_browser(page, seconds)` while a
`playwright.sync_api` browser is open.
"""

from __future__ import annotations

import ast
import builtins
import queue
import sys
import threading
import time
from typing import Any, Callable, Optional


def _pump_playwright(page_or_context: Any, ms: int) -> bool:
    """Pump Playwright's sync event loop for `ms` milliseconds.

    Returns True if Playwright handled the wait, False if no open page was available.
    """
    candidates: list[Any] = []
    if page_or_context is not None:
        if hasattr(page_or_context, "wait_for_timeout"):
            candidates.append(page_or_context)
            ctx = getattr(page_or_context, "context", None)
            if ctx is not None and hasattr(ctx, "pages"):
                for p in ctx.pages:
                    if p is not page_or_context:
                        candidates.append(p)
        elif hasattr(page_or_context, "pages"):
            candidates.extend(page_or_context.pages)

    for candidate in candidates:
        try:
            is_closed = getattr(candidate, "is_closed", None)
            if callable(is_closed) and is_closed():
                continue
            candidate.wait_for_timeout(ms)
            return True
        except Exception:
            continue
    return False


def wait_for_user_input(
    page_or_context: Any,
    prompt: str = "",
    *,
    poll_ms: int = 150,
    input_fn: Optional[Callable[[str], str]] = None,
) -> str:
    """Read a line from stdin without blocking Playwright's sync event loop.

    The blocking `input()` call runs in a daemon thread while the main thread continuously
    pumps Playwright's event loop so new tabs, popups, logins, and verification frames
    never freeze or lose network responsiveness.
    """
    result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)
    reader_fn = input_fn or builtins.input

    def _reader() -> None:
        try:
            if prompt:
                try:
                    sys.stdout.flush()
                except Exception:
                    pass
            value = reader_fn(prompt)
            result_queue.put(("ok", value))
        except BaseException as exc:  # noqa: BLE001
            result_queue.put(("err", exc))

    reader_thread = threading.Thread(target=_reader, name="bulkdl-user-input", daemon=True)
    reader_thread.start()

    safe_poll_ms = max(20, int(poll_ms))
    fallback_sleep = safe_poll_ms / 1000.0

    while True:
        try:
            kind, payload = result_queue.get_nowait()
        except queue.Empty:
            if not _pump_playwright(page_or_context, safe_poll_ms):
                time.sleep(fallback_sleep)
            continue

        if kind == "ok":
            return str(payload)
        raise payload


def sleep_with_browser(
    page_or_context: Any,
    seconds: float,
    *,
    poll_ms: int = 200,
) -> None:
    """Sleep for `seconds` while keeping Playwright's sync event loop drained."""
    if seconds <= 0:
        return
    deadline = time.monotonic() + seconds
    safe_poll_ms = max(20, int(poll_ms))
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        step_ms = max(1, min(safe_poll_ms, int(remaining * 1000)))
        if not _pump_playwright(page_or_context, step_ms):
            time.sleep(min(remaining, step_ms / 1000.0))


def has_blocking_playwright_input(source_code: str) -> bool:
    """Return True if Python source imports/uses sync_playwright and calls raw builtin `input()`."""
    if "sync_playwright" not in source_code:
        return False
    try:
        tree = ast.parse(source_code)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "input":
            return True
    return False
