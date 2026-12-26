"""Tests for pre-flight URL feasibility checks (module, CLI `bulkdl check`, and TUI gate)."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from bulkdl.cli import app
from bulkdl.preflight import check_url_feasibility

runner = CliRunner()


def test_preflight_flags_known_turnstile_gated_host() -> None:
    report = check_url_feasibility(
        "https://pixabay.com/sound-effects/search/ai/",
        matched_handler="pixabay-sound-effects",
        http_fetch=lambda _u, _t: (_ for _ in ()).throw(AssertionError("should not need HTTP probe")),
    )
    assert report.verdict == "likely_blocked"
    assert "Turnstile" in report.explanation


def test_preflight_detects_active_cloudflare_challenge() -> None:
    report = check_url_feasibility(
        "https://protected.example.com/files",
        http_fetch=lambda u, _t: (
            403,
            u,
            {"content-type": "text/html", "cf-mitigated": "challenge"},
            "<html><title>Just a moment...</title><script src='https://challenges.cloudflare.com/turnstile/v0/api.js'></script></html>",
        ),
    )
    assert report.verdict == "likely_blocked"
    assert report.status_code == 403
    assert "anti-bot" in report.headline.lower() or "verification" in report.headline.lower()


def test_preflight_detects_login_redirect() -> None:
    report = check_url_feasibility(
        "https://members.example.com/library",
        http_fetch=lambda _u, _t: (
            200,
            "https://members.example.com/accounts/login/?next=/library",
            {"content-type": "text/html"},
            "<html><body>Sign in</body></html>",
        ),
    )
    assert report.verdict == "caution"
    assert "login" in report.headline.lower()


def test_preflight_marks_json_api_ready() -> None:
    report = check_url_feasibility(
        "https://commons.wikimedia.org/w/api.php?action=query&format=json",
        matched_handler="wikimedia-commons-api",
        http_fetch=lambda u, _t: (
            200,
            u,
            {"content-type": "application/json; charset=utf-8"},
            '{"query": {"pages": {}}}',
        ),
    )
    assert report.verdict == "ready"
    assert report.status_code == 200


def test_preflight_marks_html_with_direct_media_links_ready() -> None:
    report = check_url_feasibility(
        "https://archive.example.org/sfx/",
        http_fetch=lambda u, _t: (
            200,
            u,
            {"content-type": "text/html"},
            "<html><body><h1>SFX Pack</h1><a href='/audio/beep.mp3'>Beep</a><a href='/audio/boom.wav'>Boom</a></body></html>",
        ),
    )
    assert report.verdict == "ready"
    assert any("direct media/file links" in s for s in report.signals)


def test_preflight_flags_js_shell_as_caution() -> None:
    report = check_url_feasibility(
        "https://spa.example.org/sounds",
        http_fetch=lambda u, _t: (
            200,
            u,
            {"content-type": "text/html"},
            "<html><body><div id='root'></div><script src='/app.js'></script></body></html>",
        ),
    )
    assert report.verdict == "caution"
    assert "javascript" in report.headline.lower()


def test_preflight_handles_network_error_cleanly() -> None:
    def broken_fetch(_u: str, _t: float):
        raise RuntimeError("DNS lookup failed")

    report = check_url_feasibility("https://nonexistent.invalid/sfx", http_fetch=broken_fetch)
    assert report.verdict == "unreachable"
    assert "DNS lookup failed" in report.explanation


def test_cli_check_command_verdicts_and_exit_codes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BULKDL_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "160")

    # Known gated site returns exit code 2 with clear warning
    res_blocked = runner.invoke(app, ["check", "https://pixabay.com/sound-effects/search/ai/"])
    assert res_blocked.exit_code == 2
    assert "LIKELY BLOCKED" in res_blocked.stdout
    assert "Turnstile" in res_blocked.stdout

    # Ready site returns exit code 0
    monkeypatch.setattr(
        "bulkdl.preflight._default_http_fetch",
        lambda u, _t, _h=None: (200, u, {"content-type": "application/json"}, '{"items": []}'),
    )
    res_ready = runner.invoke(app, ["check", "https://api.example.org/sounds.json"])
    assert res_ready.exit_code == 0
    assert "READY" in res_ready.stdout


def test_tui_preflight_gate_stops_when_user_declines_blocked_url(tmp_path: Path, monkeypatch) -> None:
    from bulkdl.tui import InteractiveCLI

    monkeypatch.setenv("BULKDL_HOME", str(tmp_path))
    cli = InteractiveCLI(root=tmp_path)

    asked: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        "bulkdl.tui._ask_confirm",
        lambda msg, default=False: (asked.append((msg, default)) or False),
    )

    proceed = cli._run_preflight_gate("https://pixabay.com/sound-effects/search/ai/")
    assert proceed is False
    assert len(asked) == 1
    assert asked[0][1] is False
