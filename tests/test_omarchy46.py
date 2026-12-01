"""Omarchy 4.6: hardware-limited themes, dropped built-ins, icon sets, doctor."""

import subprocess
from pathlib import Path

from omastore import local as local_mod
from omastore.actions import apply_icons, apply_item, remove
from omastore.app import action_groups, item_markdown
from omastore.filters import INSTALLED_SECTION_LABELS, Query, apply_query, installed_section
from omastore.local import (
    LocalState,
    hardware_limited_themes,
    icon_set_id,
    load_local,
    overlay,
    theme_list_name,
    version_tuple,
)
from omastore.models import Item


def _done(stdout: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["omarchy"], code, stdout, "")


def _fake_omarchy(answers: dict[tuple[str, ...], subprocess.CompletedProcess[str]]):
    def run(*args: str, **_kwargs) -> subprocess.CompletedProcess[str]:
        return answers.get(tuple(args), _done("", 1))

    return run


def _machine(tmp_path: Path, monkeypatch, *, icons: bool = False) -> Path:
    """A home and an $OMARCHY_PATH under tmp_path. Returns the Omarchy root."""
    root = tmp_path / "omarchy"
    (root / "themes" / "tokyo-night").mkdir(parents=True)
    (root / "themes" / "anduril-bluechip").mkdir()
    (root / "themes" / "anduril-bluechip" / "hardware").write_text("anduril,bluechip\n")
    (root / "bin").mkdir()
    if icons:
        (root / "bin" / "omarchy-icons-list").write_text("#!/bin/bash\n")
        (root / "icons" / "papercraft").mkdir(parents=True)
        (root / "icons" / "arcade").mkdir()
    home = tmp_path / "home"
    (home / ".config" / "omarchy" / "themes").mkdir(parents=True)
    monkeypatch.setenv("OMARCHY_PATH", str(root))
    monkeypatch.setattr(local_mod, "_home", lambda: home)
    return root


def test_version_tuple_reads_release_and_rc() -> None:
    assert version_tuple("4.5.0-3") == (4, 5, 0)
    assert version_tuple("4.6.0-rc2") == (4, 6, 0)
    assert version_tuple("4.0.0.alpha") == (4, 0, 0)
    assert version_tuple("") == ()
    assert version_tuple("nightly") == ()
    assert version_tuple("4.6.0-rc2") >= (4, 6)
    assert version_tuple("4.5.0-3")[:2] < (4, 6)


def test_hardware_limited_theme_is_hidden_when_omarchy_does_not_list_it(tmp_path, monkeypatch) -> None:
    root = _machine(tmp_path, monkeypatch)
    assert hardware_limited_themes(root / "themes") == {"anduril-bluechip"}
    monkeypatch.setattr(
        local_mod,
        "run_omarchy",
        _fake_omarchy(
            {
                ("theme", "list"): _done("Tokyo Night\n"),  # 4.6 leaves the Bluechip theme out
                ("theme", "current"): _done("Tokyo Night\n"),
                ("plugin", "list", "--json"): _done("[]"),
            }
        ),
    )
    state = load_local()
    assert "anduril-bluechip" not in state.stock_slugs
    assert "tokyo-night" in state.stock_slugs
    assert state.hidden_stock_slugs == {"anduril-bluechip"}
    assert [item.id for item in overlay([], state)] == ["tokyo-night"]


def test_hardware_limited_theme_stays_when_listed_or_in_use(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch)
    listed = {
        ("theme", "list"): _done("Anduril Bluechip\nTokyo Night\n"),  # 4.5, or the machine it is for
        ("theme", "current"): _done("Tokyo Night\n"),
        ("plugin", "list", "--json"): _done("[]"),
    }
    monkeypatch.setattr(local_mod, "run_omarchy", _fake_omarchy(listed))
    assert "anduril-bluechip" in load_local().stock_slugs

    in_use = dict(listed)
    in_use[("theme", "list")] = _done("Tokyo Night\n")
    in_use[("theme", "current")] = _done("Anduril Bluechip\n")  # `omarchy theme set` still applies it
    monkeypatch.setattr(local_mod, "run_omarchy", _fake_omarchy(in_use))
    state = load_local()
    assert "anduril-bluechip" in state.stock_slugs
    assert state.hidden_stock_slugs == set()


def test_hardware_limited_theme_stays_when_theme_list_failed(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch)
    monkeypatch.setattr(local_mod, "run_omarchy", _fake_omarchy({}))  # every call fails
    assert "anduril-bluechip" in load_local().stock_slugs


def test_catalog_builtin_this_omarchy_does_not_ship_is_not_stock() -> None:
    # Osaka Jade is built-in in the catalog (cut from 4.5) and gone from 4.6.
    gone = Item(kind="theme", id="osaka-jade", name="Osaka Jade", builtin=True)
    kept = Item(kind="theme", id="tokyo-night", name="Tokyo Night", builtin=True)
    local = LocalState(theme_names={"tokyo-night": "Tokyo Night"}, stock_slugs={"tokyo-night"}, theme_dirs=({}, {}))
    out = {item.id: item for item in overlay([gone, kept], local)}
    assert out["osaka-jade"].unshipped is True
    assert out["osaka-jade"].installed is False
    assert out["osaka-jade"].status_label == "not in this Omarchy"
    assert out["osaka-jade"].can_install is False
    assert out["tokyo-night"].unshipped is False
    assert out["tokyo-night"].status_label == "installed · stock"
    stock = apply_query(list(out.values()), Query(status="stock"), "themes")
    assert [item.id for item in stock] == ["tokyo-night"]
    assert "does not ship it" in item_markdown(out["osaka-jade"], include_readme=False)


def test_unshipped_is_not_guessed_when_stock_themes_are_unreadable() -> None:
    item = Item(kind="theme", id="osaka-jade", name="Osaka Jade", builtin=True)
    out = overlay([item], LocalState(theme_dirs=({}, {})))  # no stock dir found at all
    assert out[0].unshipped is False


def test_theme_list_name_uses_the_directory_index_not_the_disk(monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("one listing per pass: no per-alias disk probe")

    monkeypatch.setattr(local_mod, "_existing_child", boom)
    monkeypatch.setattr(local_mod, "installed_theme_path", boom)
    local = LocalState(theme_dirs=({"my-theme": "My-Theme"}, {"nord": "nord"}))
    assert theme_list_name({"my-theme"}, local) == "My-Theme"
    assert theme_list_name({"nord"}, local) == "nord"
    assert theme_list_name({"missing"}, local) == ""


def test_icon_sets_are_absent_before_4_6(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch, icons=False)
    calls: list[tuple[str, ...]] = []

    def run(*args: str, **_kwargs):
        calls.append(tuple(args))
        return _done("", 1)

    monkeypatch.setattr(local_mod, "run_omarchy", run)
    state = load_local()
    assert state.icon_sets == {}
    assert not any(call[0] == "icons" for call in calls), "4.5 has no `omarchy icons`; do not call it"


def test_icon_sets_load_and_show_on_the_installed_tab(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch, icons=True)
    (tmp_path / "home" / ".config" / "omarchy" / "icons" / "neon").mkdir(parents=True)
    monkeypatch.setattr(
        local_mod,
        "run_omarchy",
        _fake_omarchy(
            {
                ("theme", "list"): _done("Tokyo Night\n"),
                ("theme", "current"): _done("Tokyo Night\n"),
                ("plugin", "list", "--json"): _done("[]"),
                ("icons", "list"): _done("Arcade\nNeon\nOriginal\nPapercraft\n"),
                ("icons", "current", "--id"): _done("arcade\n"),
            }
        ),
    )
    state = load_local()
    assert state.icon_sets == {"arcade": "Arcade", "neon": "Neon", "original": "Original", "papercraft": "Papercraft"}
    assert state.current_icons == "arcade"
    items = overlay([], state)
    sets = {item.id: item for item in items if item.kind == "icons"}
    assert sets["arcade"].current and not sets["arcade"].can_apply
    assert sets["papercraft"].can_apply and not sets["papercraft"].can_remove  # built-in
    assert sets["neon"].extra and sets["neon"].can_apply and sets["neon"].can_remove
    assert not any(item.can_install or item.can_update or item.can_enable for item in sets.values())
    shown = apply_query(items, Query(), "installed")
    assert [item.id for item in shown if item.kind == "icons"] == ["arcade", "neon", "original", "papercraft"]
    assert INSTALLED_SECTION_LABELS[installed_section(sets["neon"])] == "icon sets"
    assert apply_query(items, Query(), "themes") and all(i.kind == "theme" for i in apply_query(items, Query(), "themes"))
    assert apply_query(items, Query(), "plugins") == []
    do, look = action_groups(sets["neon"])
    assert do == ["[a] apply", "[x] remove"]
    assert look == ["[p] zoom"]
    assert "scan:" not in item_markdown(sets["neon"])


def test_icon_set_id_matches_the_folder_omarchy_uses() -> None:
    assert icon_set_id("Papercraft") == "papercraft"
    assert icon_set_id(" My Set ") == "my-set"


def test_apply_and_remove_icon_set_run_omarchy_icons(monkeypatch) -> None:
    calls: list[tuple[str, ...]] = []

    def run(*args: str, **_kwargs):
        calls.append(tuple(args))
        return _done("ok")

    monkeypatch.setattr("omastore.actions.run_omarchy", run)
    neon = Item(kind="icons", id="neon", name="Neon", installed=True, extra=True)
    assert apply_item(neon).ok
    assert remove(neon).ok
    assert calls == [("icons", "set", "neon"), ("icons", "remove", "neon")]
    assert apply_icons(Item(kind="theme", id="nord", name="Nord")).ok is False
    assert apply_icons(Item(kind="icons", id="-rf", name="x")).ok is False
    assert len(calls) == 2


def test_doctor_reports_version_and_missing_sandbox(monkeypatch) -> None:
    from omastore import doctor

    monkeypatch.setattr("omastore.local.omarchy_version", lambda: "4.6.0-rc2")
    monkeypatch.setattr("omastore.local.icon_sets_supported", lambda: True)
    monkeypatch.setattr("omastore.local.load_local", lambda: LocalState(theme_names={"nord": "Nord"}))
    monkeypatch.setattr("omastore.scan.bwrap_available", lambda: False)
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.delenv("OMASTORE_MCP_ALLOW_MUTATE", raising=False)
    monkeypatch.delenv("OMSTORE_MCP_ALLOW_MUTATE", raising=False)
    rows = {check.name: check for check in doctor.run_checks()}
    assert rows["omarchy"].status == "ok" and rows["omarchy"].detail == "4.6.0-rc2"
    assert rows["icon sets"].status == "ok"
    assert rows["scan sandbox"].status == "warn" and "bubblewrap" in rows["scan sandbox"].hint
    assert rows["mcp"].status == "ok"

    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    missing = {check.name: check for check in doctor.run_checks()}
    assert missing["omarchy"].status == "fail"
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("omastore.local.omarchy_version", lambda: "3.9.1")
    assert {check.name: check for check in doctor.run_checks()}["omarchy"].status == "fail"
