"""Windows port logic that can be exercised cross-platform.

Everything here runs on macOS: pure path-safety rules, app-name resolution against
a fake Start Menu directory, the ui_control exe-resolution branch (via a
monkeypatched IS_WINDOWS flag), and the platform-neutral file move/undo logic.
Genuinely Windows-only behavior (ctypes, COM, taskkill) is covered only by the
graceful-degradation paths, which must return a clear ToolError on macOS.
"""
import os
import sys

import pytest

from prototype import apps_win, platform_api, tools_win, ui_control
from prototype.apps import AppIndex
from prototype.memory import MemoryStore
from prototype.tools import FirstOptionAsker, ToolError, expand_path

CFG = {"llm": {"model": "test", "base_url": "http://127.0.0.1:1/v1"}, "user_name": "",
       "memory": {"enabled": False}, "search_url": "https://www.google.com/search?q="}


def _hands(tmp_path, cfg=None):
    cfg = cfg or CFG
    mem = MemoryStore(cfg=cfg, path=tmp_path / "memory.json")
    return tools_win.WinHands(cfg, FirstOptionAsker(), home=tmp_path, memory=mem)


# --------------------------------------------------------------- app index (apps_win)

def test_start_menu_scan_builds_an_index(tmp_path):
    programs = tmp_path / "Programs"
    (programs / "Accessories").mkdir(parents=True)
    for shortcut in ("Google Chrome.lnk", "Notepad.lnk", "Visual Studio Code.lnk"):
        (programs / shortcut).write_text("")
    (programs / "Accessories" / "Calculator.lnk").write_text("")

    names = apps_win.scan_installed([programs])
    assert names == ["Calculator", "Google Chrome", "Notepad", "Visual Studio Code"]

    targets = apps_win.installed_apps([programs])
    assert targets["Notepad"].endswith("Notepad.lnk")

    idx = AppIndex(names)
    assert idx.resolve("chrome") == "Google Chrome"   # alias
    assert idx.resolve("vs code") == "Visual Studio Code"
    assert idx.resolve("calculator") == "Calculator"
    assert idx.resolve("nonexistent app xyz") is None


def test_scan_missing_dir_is_empty():
    assert apps_win.scan_installed([os.path.join(os.sep, "no", "such", "dir")]) == []


# --------------------------------------------------------------- ui_control exe resolution

def test_windows_branch_resolves_va_uia(tmp_path, monkeypatch):
    exe = tmp_path / "va-uia.exe"
    exe.write_text("")
    exe.chmod(0o755)  # _launcher needs os.access(..., X_OK)
    monkeypatch.setattr(ui_control, "IS_WINDOWS", True)
    monkeypatch.delenv("VA_MAC_CUA", raising=False)
    monkeypatch.setenv("VA_UIA", str(exe))
    assert ui_control.find_mac_cua({}) == [str(exe)]


def test_windows_config_uia_takes_precedence(tmp_path, monkeypatch):
    first = tmp_path / "configured.exe"
    second = tmp_path / "env.exe"
    for f in (first, second):
        f.write_text("")
        f.chmod(0o755)
    monkeypatch.setattr(ui_control, "IS_WINDOWS", True)
    monkeypatch.setenv("VA_UIA", str(second))
    assert ui_control.find_mac_cua({"ui": {"uia": str(first)}}) == [str(first)]


def test_mac_branch_unchanged(tmp_path, monkeypatch):
    # With IS_WINDOWS False, a $VA_UIA exe must NOT be picked up; only mac sources.
    exe = tmp_path / "va-uia.exe"
    exe.write_text("")
    exe.chmod(0o755)
    monkeypatch.setattr(ui_control, "IS_WINDOWS", False)
    monkeypatch.setenv("VA_UIA", str(exe))
    monkeypatch.delenv("VA_MAC_CUA", raising=False)
    # On macOS find_mac_cua may resolve a local references/mac-cua checkout, so the
    # result is not necessarily None here. The invariant is that the Windows $VA_UIA
    # exe is never chosen on the mac branch.
    result = ui_control.find_mac_cua({})
    assert result is None or str(exe) not in result


# --------------------------------------------------------------- path safety

def test_safe_file_blocks_outside_home(tmp_path):
    h = _hands(tmp_path)
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("x")
    with pytest.raises(ToolError, match="outside your home folder"):
        h._safe_file(str(outside))


def test_safe_file_blocks_appdata(tmp_path):
    h = _hands(tmp_path)
    appdata = tmp_path / "AppData" / "Roaming" / "secret.txt"
    appdata.parent.mkdir(parents=True)
    appdata.write_text("x")
    with pytest.raises(ToolError, match="AppData"):
        h._safe_file(str(appdata))


def test_safe_file_blocks_whole_profile_folder(tmp_path):
    h = _hands(tmp_path)
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    with pytest.raises(ToolError, match="whole Downloads folder"):
        h._safe_file(str(downloads))


def test_safe_file_allows_normal_file(tmp_path):
    h = _hands(tmp_path)
    f = tmp_path / "Downloads" / "report.pdf"
    f.parent.mkdir()
    f.write_text("x")
    assert h._safe_file(str(f)) == f


# --------------------------------------------------------------- move + undo (platform neutral)

def test_expand_path_accepts_windows_backslashes(tmp_path):
    # The Windows file index hands paths back as ~\Downloads\file. expand_path used to
    # only match ~/, so trash/move of a found file failed with "doesn't exist" and the
    # risky-action + undo flow never completed. Both separators must resolve the same.
    home = tmp_path
    forward = expand_path("~/Downloads/throwaway.txt", home=home)
    backslash = expand_path("~\\Downloads\\throwaway.txt", home=home)
    assert backslash == forward == home / "Downloads" / "throwaway.txt"
    assert expand_path("~\\", home=home) == home
    # a bare folder alias still resolves, and a backslash-joined alias path too
    assert expand_path("Downloads\\a.pdf", home=home) == home / "Downloads" / "a.pdf"


def test_move_then_undo_round_trips(tmp_path):
    h = _hands(tmp_path)
    dl = tmp_path / "Downloads"
    dl.mkdir()
    src = dl / "a.pdf"
    src.write_text("hello")

    res = h.move_files([str(src)], "sorted")
    assert res["moved"] == 1
    moved = dl / "sorted" / "a.pdf"
    assert moved.exists() and not src.exists()

    msg = h.undo_last()
    assert "Restored 1" in msg
    assert src.exists() and not moved.exists()


# --------------------------------------------------------------- file search (pathlib)

def test_search_files_matches_by_name(tmp_path):
    h = _hands(tmp_path)
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Documents" / "budget2026.xlsx").write_text("x")
    (tmp_path / "Documents" / "notes.txt").write_text("x")
    (tmp_path / "AppData").mkdir()
    (tmp_path / "AppData" / "budget_cache.xlsx").write_text("x")  # skipped dir

    out = h.search_files("budget")
    paths = [f["path"] for f in out["files"]]
    assert any("budget2026.xlsx" in p for p in paths)
    assert not any("AppData" in p for p in paths)


def test_search_files_kind_filter(tmp_path):
    h = _hands(tmp_path)
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Documents" / "report.pdf").write_text("x")
    (tmp_path / "Documents" / "report.txt").write_text("x")
    out = h.search_files("report", kind="pdf")
    assert out["count"] == 1 and out["files"][0]["path"].endswith("report.pdf")


# --------------------------------------------------------------- web

def test_open_url_uses_platform_open(tmp_path, monkeypatch):
    h = _hands(tmp_path)
    opened = []
    monkeypatch.setattr(platform_api, "open_url", lambda u, **k: opened.append(u))
    assert h.open_url("example.com") == "Opened example.com"
    assert opened == ["https://example.com"]


def test_web_search_builds_query(tmp_path, monkeypatch):
    h = _hands(tmp_path)
    opened = []
    monkeypatch.setattr(platform_api, "open_url", lambda u, **k: opened.append(u))
    assert h.web_search("cute cats") == "Searched the web for cute cats"
    assert opened[0] == "https://www.google.com/search?q=cute+cats"


# --------------------------------------------------------------- graceful "not yet" stubs

def test_apple_only_tools_degrade(tmp_path):
    h = _hands(tmp_path)
    for call in (lambda: h.create_reminder("buy milk"),
                 lambda: h.list_reminders(),
                 lambda: h.create_event("standup", "tomorrow 9am"),
                 lambda: h.list_events("today")):
        with pytest.raises(ToolError, match="not available on Windows yet"):
            call()


def test_lookup_contact_without_memory_degrades(tmp_path):
    h = _hands(tmp_path)
    with pytest.raises(ToolError, match="not available on Windows yet"):
        h.lookup_contact("John Smith")


def test_gmail_compose_opens_draft(tmp_path, monkeypatch):
    h = _hands(tmp_path)
    opened = []
    monkeypatch.setattr(platform_api, "open_url", lambda u, **k: opened.append(u))
    msg = h.gmail_compose("a@b.com", "Hi", "there")
    assert "Draft to a@b.com is open" in msg
    assert opened and opened[0].startswith("https://mail.google.com/mail/?view=cm")


def test_gmail_search_opens_and_notes(tmp_path, monkeypatch):
    h = _hands(tmp_path)
    monkeypatch.setattr(platform_api, "open_url", lambda u, **k: None)
    out = h.gmail_search("from:boss")
    assert out["results"] == [] and "not available on windows yet" in out["note"].lower()


def test_media_control_unknown_action(tmp_path):
    h = _hands(tmp_path)
    with pytest.raises(ToolError, match="unknown media action"):
        h.media_control("rewind")


@pytest.mark.skipif(sys.platform == "win32", reason="checks the macOS degradation, not Windows behavior")
def test_set_volume_without_pycaw_degrades(tmp_path):
    h = _hands(tmp_path)
    with pytest.raises(ToolError, match="not available on Windows yet"):
        h.set_volume(level=50)


@pytest.mark.skipif(sys.platform == "win32", reason="checks the macOS degradation, not Windows behavior")
def test_list_windows_degrades_off_windows(tmp_path):
    h = _hands(tmp_path)
    with pytest.raises(ToolError, match="not available on Windows yet"):
        h.list_windows()


@pytest.mark.skipif(sys.platform == "win32", reason="checks the macOS degradation, not Windows behavior")
def test_frontmost_app_safe_off_windows(tmp_path):
    assert _hands(tmp_path).frontmost_app() == ""


@pytest.mark.skipif(sys.platform == "win32", reason="checks the macOS degradation, not Windows behavior")
def test_finder_selection_safe_off_windows(tmp_path):
    out = _hands(tmp_path).finder_selection()
    assert out["count"] == 0 and "files" in out


# --------------------------------------------------------------- platform_api windows helpers

def test_cred_target_is_stable():
    assert platform_api._win_cred_target("voice-agent", "acct") == "voice-agent:acct"


@pytest.mark.skipif(sys.platform != "win32", reason="Credential Manager is Windows-only")
def test_keychain_round_trip_windows():
    svc, acct = "voice-agent-test", "pytest"
    assert platform_api.keychain_get(svc, acct) == ""  # absent reads never raise
