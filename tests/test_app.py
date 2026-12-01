from omastore.app import (
    action_groups,
    action_hints,
    confirm_prompt,
    filter_bar,
    format_action_hints,
    format_status,
    item_markdown,
    next_shot_zoom,
    pack_prompt,
    shot_crop_box,
    palette_text,
    sort_items,
)
from omastore.filters import Query
from omastore.models import Item


def test_sort_puts_current_first() -> None:
    items = [
        Item(kind="theme", id="a", name="A", stars=10),
        Item(kind="theme", id="b", name="B", stars=1, installed=True, current=True),
        Item(kind="theme", id="c", name="C", stars=50, installed=True),
    ]
    ordered = sort_items(items, "themes")
    assert [item.id for item in ordered] == ["b", "c", "a"]


def test_click_never_activates() -> None:
    """Click on the list only selects; it does not call _act."""
    from types import SimpleNamespace

    from omastore.app import OmaStoreApp

    app = OmaStoreApp()
    app.selected = Item(
        kind="theme",
        id="void",
        name="Void",
        install_url="https://github.com/x/void",
        install_available=True,
    )
    acts: list[str] = []
    app._act = lambda name: acts.append(name)  # type: ignore[method-assign]
    app._select_key = lambda *args, **kwargs: None  # type: ignore[method-assign]

    app._click_list()
    assert app._list_pointer is True
    event = SimpleNamespace(option_id="theme__void")
    app.on_option_selected(event)  # type: ignore[arg-type]
    assert acts == []
    assert app._list_pointer is False

    app.on_option_selected(event)  # type: ignore[arg-type]
    assert acts == ["install"]


def test_list_prompt_marks_installed_themes() -> None:
    from omastore.app import list_prompt

    current = Item(kind="theme", id="spacex", name="Spacex", installed=True, current=True)
    extra = Item(kind="theme", id="lumon", name="Lumon", installed=True, extra=True)
    catalog = Item(kind="theme", id="void", name="Void")
    on = list_prompt(current)
    have = list_prompt(extra)
    missing = list_prompt(catalog)
    assert "●" in on.plain
    assert "●" in have.plain
    assert "○" in missing.plain
    assert "green" in str(on.spans)
    assert "cyan" in str(have.spans)
    assert "dim" in str(missing.spans)


def test_try_requires_installed_theme() -> None:
    from omastore.app import OmaStoreApp

    app = OmaStoreApp()
    app.selected = Item(kind="theme", id="void", name="Void")
    notes: list[str] = []
    app.notify = lambda message, **_kwargs: notes.append(str(message))  # type: ignore[method-assign]
    app.action_try_theme()
    assert notes
    assert "not installed" in notes[0]


def test_list_prompt_marks_verification() -> None:
    from omastore.app import list_prompt

    verified = Item(kind="plugin", id="ok", name="Ok", verification="verified")
    unverified = Item(kind="plugin", id="raw", name="Raw", verification="unverified")
    builtin = Item(kind="plugin", id="clock", name="Clock", first_party=True)
    ok = list_prompt(verified)
    raw = list_prompt(unverified)
    clock = list_prompt(builtin)
    assert "✓" in ok.plain
    assert "-" in raw.plain
    assert "verified" not in ok.plain
    assert "unverified" not in raw.plain
    assert "green" in str(ok.spans)
    assert "yellow" in str(raw.spans)
    assert "Clock" in clock.plain


def test_action_groups_includes_by_author() -> None:
    from omastore.app import action_groups

    item = Item(kind="theme", id="x", name="X", author="OldJobobo", repo="https://github.com/OldJobobo/x")
    _do, look = action_groups(item)
    assert "[g] by author" in look


def test_action_groups_skip_try_apply_on_current_theme() -> None:
    from omastore.app import action_groups

    current = Item(kind="theme", id="vantablack", name="Vantablack", installed=True, current=True, builtin=True)
    do, _look = action_groups(current)
    assert "[t] try" not in do
    assert "[a] apply" not in do
    extra = Item(kind="theme", id="lumon", name="Lumon", installed=True, extra=True)
    do, _look = action_groups(extra)
    assert "[t] try" in do
    assert "[a] apply" in do


def test_list_prompt_installed_tab_skips_stars_and_badges() -> None:
    from omastore.app import list_prompt

    plugin = Item(kind="plugin", id="x", name="Demo", installed=True, verification="verified", stars=99)
    line = list_prompt(plugin, tab="installed")
    assert "✓" not in line.plain
    assert "*99" not in line.plain


def test_list_prompt_marks_outdated() -> None:
    from omastore.app import list_prompt

    behind = Item(kind="plugin", id="old", name="Old", installed=True, outdated=True, verification="verified")
    line = list_prompt(behind)
    assert "↑" in line.plain
    assert "yellow" in str(line.spans)
    fresh = list_prompt(Item(kind="plugin", id="ok", name="Ok", installed=True, verification="verified"))
    assert "↑" not in fresh.plain


def test_list_prompt_keeps_stars_off_the_name() -> None:
    from omastore.app import list_prompt

    item = Item(kind="plugin", id="x", name="Very Long Plugin Name", stars=25634, verification="verified")
    line = list_prompt(item, width=28).plain
    assert "*25634" in line
    assert "★" not in line
    assert line.index("Very") < line.index("*25634")


def test_palette_skips_duplicates() -> None:
    text = palette_text({"background": "#111111", "color0": "#111111", "accent": "#7dcea0"})
    styles = [span.style for span in text.spans]
    assert "on #7dcea0" in styles
    assert styles.count("on #111111") == 1


def test_markdown_can_skip_readme_and_show_loader() -> None:
    item = Item(kind="theme", id="x", name="X", description="hello", readme="# huge")
    light = item_markdown(item, include_readme=False, loading=True)
    assert "hello" in light
    assert "Loading about" in light
    assert "# huge" not in light
    full = item_markdown(item, include_readme=True)
    assert "# huge" in full


def test_markdown_includes_update_available() -> None:
    item = Item(
        kind="plugin",
        id="old",
        name="Old",
        installed=True,
        outdated=True,
        installed_rev="aaaaaaaa",
        latest_rev="bbbbbbbb",
        repo="https://github.com/a/old",
    )
    md = item_markdown(item)
    assert "Update available" in md
    assert "aaaaaaaa"[:8] in md
    assert "bbbbbbbb"[:8] in md
    assert "[u]" in md


def test_markdown_includes_warnings() -> None:
    item = Item(
        kind="theme",
        id="x",
        name="X",
        description="hello",
        author="limehawk",
        warnings=["installs a vscode extension"],
    )
    md = item_markdown(item)
    assert "hello" in md
    assert "installs a vscode extension" in md
    assert "By **limehawk**" in md


def test_preview_binding_exists() -> None:
    from omastore.app import OmaStoreApp, ShotScreen

    assert any(binding.key == "p" and binding.action == "open_preview" for binding in OmaStoreApp.BINDINGS)
    assert any(binding.key == "m" and binding.action == "cycle_maintained" for binding in OmaStoreApp.BINDINGS)
    shot_keys = ",".join(binding.key for binding in ShotScreen.BINDINGS)
    assert "p" not in shot_keys.split(",")
    assert any(binding.action == "open_file" and "o" in binding.key.split(",") for binding in ShotScreen.BINDINGS)


def test_shot_zoom_steps() -> None:
    assert next_shot_zoom(1.0, 1) == 1.5
    assert next_shot_zoom(1.5, 1) == 2.0
    assert next_shot_zoom(4.0, 1) == 4.0
    assert next_shot_zoom(2.0, -1) == 1.5
    assert next_shot_zoom(1.0, -1) == 1.0


def test_shot_bar_lists_keys() -> None:
    from omastore.app import ShotScreen

    bar = ShotScreen("/tmp/preview.png", "Localhost")._bar()
    assert "Localhost" in bar
    lines = bar.split("\n")
    assert len(lines) == 2
    assert "[+] in" in lines[1]
    assert "[arrows] pan" in lines[1]
    assert "[o] open" in lines[1]
    assert "[esc] close" in lines[1]


def test_shot_crop_box_pans_from_center() -> None:
    assert shot_crop_box(100, 80, 1.0, 0, 0) == (0, 0, 100, 80)
    assert shot_crop_box(100, 80, 2.0, 0, 0) == (25, 20, 75, 60)
    left, top, right, bottom = shot_crop_box(100, 80, 2.0, 1.0, 0)
    assert left == 50 and right == 100
    left, top, right, bottom = shot_crop_box(100, 80, 2.0, -1.0, -1.0)
    assert (left, top) == (0, 0)
    left, top, right, bottom = shot_crop_box(100, 80, 2.0, 1.0, 1.0)
    assert right == 100 and bottom == 80


def test_shot_arrow_bindings_pan() -> None:
    from omastore.app import ShotScreen

    actions = {binding.action: binding.key for binding in ShotScreen.BINDINGS}
    assert "left" in actions["pan_left"].split(",")
    assert "right" in actions["pan_right"].split(",")
    assert "up" in actions["pan_up"].split(",")
    assert "down" in actions["pan_down"].split(",")
    screen = ShotScreen("/tmp/preview.png")
    screen.zoom = 2.0
    screen._apply_zoom = lambda: None  # type: ignore[method-assign]
    screen.action_pan_right()
    assert screen.pan_x > 0
    screen.action_pan_left()
    screen.action_pan_left()
    assert screen.pan_x < 0
    screen.action_zoom_fit()
    assert screen.zoom == 1.0
    assert screen.pan_x == 0.0
    assert screen.pan_y == 0.0


def test_shots_cache_starts_empty() -> None:
    from omastore.app import OmaStoreApp

    assert OmaStoreApp()._shots == {}


def test_markdown_mentions_extra_details_not_required() -> None:
    for extra in (True, False):
        item = Item(
            kind="plugin",
            id="demo",
            name="Demo",
            description="workspace overview",
            version="1.2.3",
            license="MIT",
            extra_details=extra,
        )
        try:
            md = item_markdown(item, extra_details=extra)
        except TypeError:
            md = item_markdown(item)
        assert "workspace overview" in md
        assert "1.2.3" in md
        assert "MIT" in md


def test_filter_bar_is_readable() -> None:
    assert "is:all" not in filter_bar(Query())
    themes = filter_bar(Query())
    assert "f all" in themes
    assert "v all" in themes
    assert "s sort:stars" in themes
    assert "0 reset" in themes
    assert "y " not in themes
    bar = filter_bar(Query(status="installed", sort="name"))
    assert "f installed" in bar
    assert "s sort:name" in bar
    plugins = filter_bar(Query(), "plugins")
    assert "f all" in plugins
    assert "y all" in plugins
    assert "m active" in plugins
    assert "0 reset" in plugins
    active = filter_bar(
        Query(status="not-installed", source="community", verified="yes", sort="name"),
        "plugins",
    )
    assert active == "f not-installed   v community   y verified   m active   s sort:name   0 reset"
    assert "f outdated" in filter_bar(Query(status="outdated"), "plugins")
    assert "limehawk" not in filter_bar(Query())
    assert "HANCORE" not in filter_bar(Query(), "plugins")
    assert "m inactive" in filter_bar(Query(maintained="inactive"), "plugins")


def test_status_line_notes_inactive_hidden() -> None:
    line = format_status("1503 plugins", 812, inactive_hidden=691)
    assert "812 shown" in line
    assert "691 inactive hidden" in line


def test_status_line_skips_credits_and_stays_short() -> None:
    line = format_status(
        "304 themes  ·  828 plugins  ·  69 installed",
        785,
        trying="Spacex",
        previous="Spacex",
        outdated=1,
    )
    assert "limehawk" not in line
    assert "HANCORE" not in line
    assert "?" not in line
    aged = format_status("304 themes  ·  828 plugins  ·  69 installed", 785, cache_age="5h old · r refresh")
    assert "5h old · r refresh" in aged
    assert "trying Spacex" in line
    assert "[b] back" in line
    assert "back to Spacex" not in line
    assert "1 outdated" in line
    assert "785 shown" in line


def test_action_groups_split_do_and_open() -> None:
    item = Item(
        kind="theme",
        id="lumon",
        name="Lumon",
        installed=True,
        extra=True,
        install_url="https://github.com/example/lumon",
    )
    do, look = action_groups(item)
    assert "[t] try" in do
    assert "[p] zoom" in look
    assert "[p] zoom" not in do


def test_action_hints_wrap_onto_two_lines() -> None:
    item = Item(
        kind="theme",
        id="lumon",
        name="Lumon",
        installed=True,
        extra=True,
        install_url="https://github.com/example/lumon",
    )
    hints = action_hints(item)
    assert "[t] try" in hints
    assert "[p] zoom" in hints
    packed = format_action_hints(hints, width=40)
    assert "\n" in packed
    lines = packed.split("\n")
    assert 2 <= len(lines) <= 3
    assert all(len(line) <= 48 for line in lines)
    assert "    " not in packed


def test_render_detail_hides_empty_shots() -> None:
    from rich.text import Text

    from omastore.app import OmaStoreApp

    app = OmaStoreApp()
    stubs: dict[str, _ShotStub] = {}

    class _ShotStub:
        def __init__(self, key: str) -> None:
            self.key = key
            self.image = None
            self.display = True

        def update(self, value: object = "") -> None:
            self.value = value

    def query_one(selector, cls=None):
        if selector not in stubs:
            stubs[selector] = _ShotStub(selector)
        return stubs[selector]

    app.query_one = query_one  # type: ignore[method-assign]
    item = Item(kind="theme", id="demo", name="Demo")

    app._shots[item.key] = ""
    app._render_detail(item, settled=True)
    assert stubs["#shot"].image is None
    assert stubs["#shot"].display is False

    app._shots[item.key] = "/tmp/preview.png"
    app._render_detail(item, settled=True)
    assert stubs["#shot"].image == "/tmp/preview.png"
    assert stubs["#shot"].display is True

    meta = stubs["#meta"].value
    assert "[p] zoom" in (meta.plain if isinstance(meta, Text) else str(meta))


def test_confirm_prompt_covers_install_enable_and_warnings() -> None:
    item = Item(
        kind="plugin",
        id="x",
        name="X[bold]",
        repo="https://github.com/a/x",
        verification="unverified",
        warnings=["runs unsandboxed code"],
        installed=True,
    )
    install = confirm_prompt("install", item)
    assert 'install plugin “X[bold]”?' in install
    assert "https://github.com/a/x" in install
    assert "verification: unverified" in install
    assert "warnings:" in install
    assert "- runs unsandboxed code" in install
    assert "Community plugins and themes run unsandboxed." in install
    assert "This uses the official omarchy command." in install

    enable = confirm_prompt("enable", item)
    assert 'enable plugin “X[bold]”?' in enable
    assert "Community plugins and themes run unsandboxed." in enable
    assert "official omarchy command" not in enable


def test_confirm_remove_warns_hidden_bar_widgets(monkeypatch) -> None:
    from omastore.app import confirm_prompt
    from omastore.models import Item

    monkeypatch.setattr(
        "omastore.local.layout_remove_warnings",
        lambda plugin_id, *, path=None: [
            "These widgets are hidden inside this plugin. They will be put back on the bar first: omarchy.clock, omarchy.audio"
        ],
    )
    item = Item(kind="plugin", id="groups.plugin", name="Groups", installed=True)
    prompt = confirm_prompt("remove", item)
    assert "warnings:" in prompt
    assert "They will be put back on the bar first" in prompt
    assert "omarchy.clock" in prompt
    install = confirm_prompt("install", item)
    assert "hidden inside this plugin" not in install


def test_theme_update_confirm_covers_all_extra_git_themes() -> None:
    item = Item(kind="theme", id="lumon", name="Lumon", extra=True, install_url="https://github.com/x/lumon")
    prompt = confirm_prompt("update", item)
    assert "update all extra git themes?" in prompt
    assert "Lumon" in prompt


def test_credits_footer_key_is_bracketed() -> None:
    from omastore.app import OmaStoreApp

    binding = next(b for b in OmaStoreApp.BINDINGS if b.action == "credits")
    assert binding.key_display == "[?]"
    assert "credits" in binding.description.lower()


def test_credits_panel_fills_the_screen() -> None:
    from pathlib import Path

    css = (Path(__file__).resolve().parents[1] / "src" / "omastore" / "app.tcss").read_text(encoding="utf-8")
    block = css.split("#credits {", 1)[1].split("#credits-bar", 1)[0]
    assert "width: 1fr" in block
    assert "height: 1fr" in block
    assert "width: 78" not in block
    scroll = css.split("#credits-scroll {", 1)[1].split("}", 1)[0]
    assert "height: 1fr" in scroll
    assert "max-height: 24" not in scroll


def test_credits_screen_shows_version_and_changelog_tab() -> None:
    from omastore import __version__
    from omastore.app import CreditsScreen

    screen = CreditsScreen()
    assert screen.pane == "credits"
    bar = screen._bar()
    assert __version__ in bar
    assert "[c] credits" in bar
    assert "[l] changelog" in bar
    keys = ",".join(binding.key for binding in screen.BINDINGS)
    assert "l" in keys.split(",") or "l,2" in keys
    assert any(binding.action == "show_log" for binding in screen.BINDINGS)
    assert any(binding.action == "show_credits" for binding in screen.BINDINGS)


def test_confirm_screen_disables_markup() -> None:
    from omastore.app import ConfirmScreen

    screen = ConfirmScreen('install plugin “X[bold]”?')
    static = next(screen.compose())
    assert static._render_markup is False
    assert "[y] yes   [n] no" in str(static._Static__content)


def test_act_install_scans_first() -> None:
    from omastore.app import ScanScreen, OmaStoreApp

    pushed: list[object] = []
    ran: list[str] = []
    app = OmaStoreApp()
    app.push_screen = lambda screen, callback=None: pushed.append(screen)  # type: ignore[method-assign]
    app._run_action = lambda name, item, **kwargs: ran.append(name)  # type: ignore[method-assign]
    app.selected = Item(
        kind="plugin",
        id="x",
        name="X",
        install_url="https://github.com/a/x",
        repo="https://github.com/a/x",
    )
    app._act("install")
    assert len(pushed) == 1
    assert isinstance(pushed[0], ScanScreen)
    assert ran == []


def test_scan_warn_confirms_instead_of_findings_abort() -> None:
    from omastore.app import ConfirmScreen, FindingsScreen, OmaStoreApp
    from omastore.scan import Finding, ScanResult

    pushed: list[object] = []
    callbacks: list[object] = []

    def push(screen, callback=None):
        pushed.append(screen)
        callbacks.append(callback)

    app = OmaStoreApp()
    app.push_screen = push  # type: ignore[method-assign]
    item = Item(
        kind="plugin",
        id="x",
        name="X",
        install_url="https://github.com/a/x",
        repo="https://github.com/a/x",
    )
    app._scan_then_install(item)
    warn = ScanResult(
        item_key="plugin:x",
        item_id="x",
        item_name="X",
        kind="plugin",
        repo=item.repo,
        verdict="warn",
        findings=[Finding("warn", "network", "main.qml", 1, "fetch(")],
        source="tree",
    )
    callbacks[0]([warn])
    assert isinstance(pushed[1], ConfirmScreen)
    assert "scan warn" in pushed[1].prompt
    assert "fetch(" in pushed[1].prompt
    assert not any(isinstance(screen, FindingsScreen) for screen in pushed)


def test_scan_block_still_opens_findings() -> None:
    from omastore.app import ConfirmScreen, FindingsScreen, OmaStoreApp
    from omastore.scan import Finding, ScanResult

    pushed: list[object] = []
    callbacks: list[object] = []

    def push(screen, callback=None):
        pushed.append(screen)
        callbacks.append(callback)

    app = OmaStoreApp()
    app.push_screen = push  # type: ignore[method-assign]
    item = Item(
        kind="plugin",
        id="x",
        name="X",
        install_url="https://github.com/a/x",
        repo="https://github.com/a/x",
    )
    app._scan_then_install(item)
    blocked = ScanResult(
        item_key="plugin:x",
        item_id="x",
        item_name="X",
        kind="plugin",
        repo=item.repo,
        verdict="block",
        findings=[Finding("block", "process", "README.md", 1, "curl | bash")],
        source="tree",
    )
    callbacks[0]([blocked])
    assert isinstance(pushed[1], FindingsScreen)
    assert not any(isinstance(screen, ConfirmScreen) for screen in pushed[1:])


def test_findings_screen_abort_is_default() -> None:
    from omastore.app import FindingsScreen
    from omastore.scan import Finding, ScanResult

    item = Item(kind="plugin", id="x", name="X", repo="https://github.com/a/x")
    result = ScanResult(
        item_key="plugin:x",
        item_id="x",
        item_name="X",
        kind="plugin",
        repo=item.repo,
        verdict="block",
        findings=[Finding("block", "network", "main.qml", 2, "fetch(")],
        source="tree",
    )
    screen = FindingsScreen(result, item)
    static = next(screen.compose())
    assert static._render_markup is False
    assert "[n] abort (default)" in str(static._Static__content)
    assert "[r] report" in str(static._Static__content)
    assert "[i] install anyway" in str(static._Static__content)
    keys = ",".join(binding.key for binding in screen.BINDINGS)
    assert "enter" in keys
    abort = next(binding.action for binding in screen.BINDINGS if "enter" in binding.key.split(","))
    assert abort == "abort"


def test_act_confirms_enable_not_apply_or_disable() -> None:
    from omastore.app import ConfirmScreen, OmaStoreApp

    pushed: list[object] = []
    ran: list[str] = []
    app = OmaStoreApp()
    app.push_screen = lambda screen, callback=None: pushed.append(screen)  # type: ignore[method-assign]
    app._run_action = lambda name, item: ran.append(name)  # type: ignore[method-assign]

    app.selected = Item(kind="plugin", id="x", name="X", installed=True, enabled=False)
    app._act("enable")
    assert len(pushed) == 1
    assert isinstance(pushed[0], ConfirmScreen)
    assert "enable plugin" in pushed[0].prompt
    assert ran == []

    pushed.clear()
    app.selected = Item(kind="theme", id="tokyo", name="Tokyo", installed=True)
    app._act("apply")
    assert pushed == []
    assert ran == ["apply"]

    app.selected = Item(kind="plugin", id="x", name="X", installed=True, enabled=True)
    app._act("disable")
    assert pushed == []
    assert ran == ["apply", "disable"]


def test_search_change_is_debounced() -> None:
    from types import SimpleNamespace

    from omastore.app import OmaStoreApp

    app = OmaStoreApp()
    rebuilt: list[str] = []
    app._rebuild_list = lambda: rebuilt.append("rebuild")  # type: ignore[method-assign]
    timers: list[object] = []

    class _Timer:
        def stop(self) -> None:
            timers.append("stop")

    def set_timer(delay: float, callback):
        timers.append((delay, callback))
        return _Timer()

    app.set_timer = set_timer  # type: ignore[method-assign]
    app.on_search_changed(SimpleNamespace(value="lumon"))  # type: ignore[arg-type]
    assert rebuilt == []
    assert timers[-1][0] == 0.2  # type: ignore[index]
    app.on_search_changed(SimpleNamespace(value="lumon night"))  # type: ignore[arg-type]
    assert "stop" in timers
    assert rebuilt == []
    app._settle_search()
    assert rebuilt == ["rebuild"]


def test_reset_filters_clears_cycles_and_prefixes() -> None:
    from types import SimpleNamespace

    from omastore.app import OmaStoreApp
    from omastore.filters import Query

    app = OmaStoreApp()
    app.search = "clipboard is:installed verified:yes"
    app.filters = Query(status="installed", source="community", verified="yes", sort="name", min_stars=5)
    rebuilt: list[str] = []
    app._rebuild_list = lambda: rebuilt.append("rebuild")  # type: ignore[method-assign]
    app._search_focused = lambda: False  # type: ignore[method-assign]
    box = SimpleNamespace(value="clipboard is:installed verified:yes")
    app.query_one = lambda *a, **k: box  # type: ignore[method-assign]
    app.prevent = lambda *_a, **_k: __import__("contextlib").nullcontext()  # type: ignore[method-assign]
    app.action_reset_filters()
    assert app.search == "clipboard"
    assert app.filters.status == "all"
    assert app.filters.source == "all"
    assert app.filters.verified == "all"
    assert app.filters.sort == "name"
    assert app.filters.min_stars == 0
    assert rebuilt == ["rebuild"]


def test_reset_skipped_when_search_focused_or_clean() -> None:
    from omastore.app import OmaStoreApp
    from omastore.filters import Query

    app = OmaStoreApp()
    rebuilt: list[str] = []
    app._rebuild_list = lambda: rebuilt.append("rebuild")  # type: ignore[method-assign]
    app._search_focused = lambda: True  # type: ignore[method-assign]
    app.filters = Query(status="installed")
    app.action_reset_filters()
    assert rebuilt == []
    assert app.filters.status == "installed"

    app._search_focused = lambda: False  # type: ignore[method-assign]
    app.filters = Query()
    app.search = "clipboard"
    app.action_reset_filters()
    assert rebuilt == []


def test_escape_only_blurs_search() -> None:
    from omastore.app import OmaStoreApp

    assert any(binding.key == "escape" and binding.action == "blur_search" for binding in OmaStoreApp.BINDINGS)
    assert not any(binding.action == "blur_or_reset" for binding in OmaStoreApp.BINDINGS)


def test_verified_cycle_ignored_off_plugins() -> None:
    from omastore.app import OmaStoreApp
    from omastore.filters import Query

    app = OmaStoreApp()
    app.tab = "themes"
    app.filters = Query()
    rebuilt: list[str] = []
    app._rebuild_list = lambda: rebuilt.append("rebuild")  # type: ignore[method-assign]
    app._search_focused = lambda: False  # type: ignore[method-assign]
    app.action_cycle_verified()
    assert app.filters.verified == "all"
    assert rebuilt == []
    app.tab = "plugins"
    app.action_cycle_verified()
    assert app.filters.verified == "yes"
    assert rebuilt == ["rebuild"]


def test_shot_open_file_uses_path_uri(monkeypatch) -> None:
    from pathlib import Path

    from omastore.app import ShotScreen

    opened: list[str] = []
    monkeypatch.setattr("omastore.previews._xdg_open", lambda uri: opened.append(uri))
    screen = ShotScreen("/tmp/preview.png", "Localhost")
    notes: list[str] = []
    screen.notify = lambda message, **_kwargs: notes.append(str(message))  # type: ignore[method-assign]
    screen.action_open_file()
    assert opened == [Path("/tmp/preview.png").as_uri()]


def test_workers_exclusive_groups() -> None:
    import inspect

    from omastore.app import OmaStoreApp

    try_src = inspect.getsource(OmaStoreApp._run_try)
    revert_src = inspect.getsource(OmaStoreApp._run_revert)
    action_src = inspect.getsource(OmaStoreApp._run_action)
    pack_src = inspect.getsource(OmaStoreApp._run_pack_install)
    pack_remove_src = inspect.getsource(OmaStoreApp._run_pack_remove)
    rebuild_src = inspect.getsource(OmaStoreApp._rebuild_list)
    assert 'exclusive=True' in try_src and 'group="theme-preview"' in try_src
    assert 'exclusive=False' in revert_src and 'group="theme-preview"' in revert_src
    assert 'exclusive=True' in action_src and 'group="action"' in action_src
    assert 'exclusive=True' in pack_src and 'group="action"' in pack_src
    assert 'exclusive=True' in pack_remove_src and 'group="action"' in pack_remove_src
    assert "preview_status" not in rebuild_src


def test_pack_binding_exists() -> None:
    from omastore.app import OmaStoreApp

    assert any(binding.key == "4" and "packs" in binding.action for binding in OmaStoreApp.BINDINGS)


def test_pack_prompt_counts() -> None:
    from omastore.packs import get_pack

    pack = get_pack("finance")
    open_ = Item(
        kind="plugin",
        id="io.github.5d0tal1gat0r.stocks",
        name="Stocks",
        verification="verified",
        description="stock widget",
        category="Widgets",
        install_url="https://github.com/a/stocks",
    )
    have = Item(
        kind="plugin",
        id="io.github.guettoblasterr.crypto-market-pulse",
        name="Crypto",
        verification="verified",
        description="crypto",
        category="Widgets",
        installed=True,
    )
    line = pack_prompt(pack, [open_, have], width=28).plain
    assert "Finance" in line
    assert "1/2 on" in line
    assert "●" in line


def test_pack_click_never_installs() -> None:
    from types import SimpleNamespace

    from omastore.app import OmaStoreApp
    from omastore.packs import get_pack

    app = OmaStoreApp(start_tab="packs")
    app.tab = "packs"
    app.selected_pack = get_pack("everyday")
    acts: list[str] = []
    app._act_pack = lambda *_args, **_kwargs: acts.append("pack")  # type: ignore[method-assign]
    app._select_key = lambda *args, **kwargs: None  # type: ignore[method-assign]

    app._click_list()
    event = SimpleNamespace(option_id="pack__everyday")
    app.on_option_selected(event)  # type: ignore[arg-type]
    assert acts == []
    app.on_option_selected(event)  # type: ignore[arg-type]
    assert acts == ["pack"]


def test_act_pack_scans_before_confirm() -> None:
    from omastore.app import ScanScreen, OmaStoreApp
    from omastore.packs import get_pack

    app = OmaStoreApp()
    app.tab = "packs"
    app.selected_pack = get_pack("finance")
    app.items = [
        Item(
            kind="plugin",
            id="io.github.5d0tal1gat0r.stocks",
            name="Stocks",
            verification="verified",
            description="stock widget",
            category="Widgets",
            install_url="https://github.com/a/stocks",
            repo="https://github.com/a/stocks",
        )
    ]
    pushed: list[object] = []
    ran: list[object] = []
    app.push_screen = lambda screen, callback=None: pushed.append(screen)  # type: ignore[method-assign]
    app._run_pack_install = lambda *args, **kwargs: ran.append(args)  # type: ignore[method-assign]
    app._act_pack()
    assert len(pushed) == 1
    assert isinstance(pushed[0], ScanScreen)
    assert ran == []


def test_act_pack_remove_confirms_installed_members() -> None:
    from omastore.app import ConfirmScreen, OmaStoreApp
    from omastore.packs import get_pack

    app = OmaStoreApp()
    app.tab = "packs"
    app.selected_pack = get_pack("finance")
    app.items = [
        Item(
            kind="plugin",
            id="io.github.5d0tal1gat0r.stocks",
            name="Stocks",
            verification="verified",
            description="stock widget",
            category="Widgets",
            installed=True,
            repo="https://github.com/a/stocks",
        )
    ]
    pushed: list[object] = []
    ran: list[object] = []
    app.push_screen = lambda screen, callback=None: pushed.append(screen)  # type: ignore[method-assign]
    app._run_pack_remove = lambda *args: ran.append(args)  # type: ignore[method-assign]
    app._act_pack("remove")
    assert len(pushed) == 1
    assert isinstance(pushed[0], ConfirmScreen)
    assert "remove 1 plugin from Finance?" in pushed[0].prompt
    assert "Stocks" in pushed[0].prompt
    assert "https://github.com/a/stocks" in pushed[0].prompt
    assert "also in another pack" in pushed[0].prompt
    assert ran == []


def test_act_pack_nothing_to_remove() -> None:
    from omastore.app import OmaStoreApp
    from omastore.packs import get_pack

    app = OmaStoreApp()
    app.tab = "packs"
    app.selected_pack = get_pack("finance")
    app.items = [
        Item(
            kind="plugin",
            id="io.github.5d0tal1gat0r.stocks",
            name="Stocks",
            verification="verified",
            description="stock widget",
            category="Widgets",
            install_url="https://github.com/a/stocks",
        )
    ]
    notes: list[str] = []
    pushed: list[object] = []
    app.notify = lambda message, **_kwargs: notes.append(str(message))  # type: ignore[method-assign]
    app.push_screen = lambda screen, callback=None: pushed.append(screen)  # type: ignore[method-assign]
    app._act_pack("remove")
    assert pushed == []
    assert notes
    assert "nothing to remove" in notes[0]


def test_act_pack_nothing_to_install() -> None:
    from omastore.app import OmaStoreApp
    from omastore.packs import get_pack

    app = OmaStoreApp()
    app.tab = "packs"
    app.selected_pack = get_pack("finance")
    app.items = [
        Item(
            kind="plugin",
            id="io.github.5d0tal1gat0r.stocks",
            name="Stocks",
            verification="verified",
            description="stock widget",
            category="Widgets",
            installed=True,
        )
    ]
    notes: list[str] = []
    pushed: list[object] = []
    app.notify = lambda message, **_kwargs: notes.append(str(message))  # type: ignore[method-assign]
    app.push_screen = lambda screen, callback=None: pushed.append(screen)  # type: ignore[method-assign]
    app._act_pack()
    assert pushed == []
    assert notes
    assert "nothing to install" in notes[0]


def test_notice_screen_disables_markup() -> None:
    from omastore.app import NoticeScreen

    screen = NoticeScreen()
    static = next(screen.compose())
    assert static._render_markup is False
    body = str(static._Static__content)
    assert "unsandboxed" in body.lower()
    assert "limehawk" in body.lower()
    assert "HANCORE" in body
    assert "[y] continue" in body
    assert "[e] everyday pack" in body


def test_maybe_notice_skipped_when_seen(monkeypatch) -> None:
    from omastore.app import OmaStoreApp
    from omastore import notice

    monkeypatch.setattr(notice, "seen", lambda: True)
    app = OmaStoreApp()
    pushed: list[object] = []
    app.push_screen = lambda *args, **kwargs: pushed.append(args)  # type: ignore[method-assign]
    app._maybe_notice()
    assert pushed == []


def test_maybe_notice_shows_when_unseen(monkeypatch) -> None:
    from omastore.app import NoticeScreen, OmaStoreApp
    from omastore import notice

    monkeypatch.setattr(notice, "seen", lambda: False)
    app = OmaStoreApp()
    pushed: list[object] = []
    app.push_screen = lambda screen, callback=None: pushed.append(screen)  # type: ignore[method-assign]
    app._maybe_notice()
    assert len(pushed) == 1
    assert isinstance(pushed[0], NoticeScreen)


def test_notice_everyday_opens_packs_tab(monkeypatch) -> None:
    from omastore.app import OmaStoreApp
    from omastore import notice

    marked: list[str] = []
    monkeypatch.setattr(notice, "mark_seen", lambda: marked.append("seen"))
    app = OmaStoreApp()
    tabs: list[str] = []
    selected: list[str] = []
    app.action_set_tab = lambda tab: tabs.append(tab)  # type: ignore[method-assign]
    app._select_pack = lambda pack: selected.append(pack.id if pack else "")  # type: ignore[method-assign]
    app._notice_done("everyday")
    assert marked == ["seen"]
    assert tabs == ["packs"]
    assert selected == ["everyday"]


class _Box:
    value = ""


class _Prevent:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_item_key_from_href() -> None:
    from omastore.app import item_key_from_href

    assert item_key_from_href("omastore:plugin:omarchy-overview") == "plugin:omarchy-overview"
    assert item_key_from_href("omastore://theme/lumon") == "theme:lumon"
    assert item_key_from_href("https://github.com/a/b") == ""


def test_bulk_update_targets_only_when_outdated_filter() -> None:
    from omastore.app import bulk_update_targets

    behind = Item(
        kind="plugin",
        id="old",
        name="Old",
        installed=True,
        outdated=True,
        repo="https://github.com/a/old",
    )
    fresh = Item(kind="plugin", id="ok", name="Ok", installed=True, repo="https://github.com/a/ok")
    shown = [behind, fresh]
    assert bulk_update_targets(shown, "installed", Query(status="outdated")) == [behind]
    assert bulk_update_targets(shown, "plugins", Query(status="outdated")) == [behind]
    assert bulk_update_targets(shown, "installed", Query()) == []
    assert bulk_update_targets(shown, "themes", Query(status="outdated")) == []


def test_action_groups_bulk_outdated_hint() -> None:
    item = Item(
        kind="plugin",
        id="old",
        name="Old",
        installed=True,
        outdated=True,
        repo="https://github.com/a/old",
    )
    do, _look = action_groups(item, bulk_outdated=True)
    assert "[u] update listed" in do
    assert "[u] update" not in do


def test_more_by_author_keeps_current_tab() -> None:
    from omastore.app import OmaStoreApp

    app = OmaStoreApp()
    app.tab = "themes"
    app.selected = Item(kind="theme", id="x", name="X", author="OldJobobo")
    notes: list[str] = []
    box = _Box()
    app.notify = lambda message, **_k: notes.append(str(message))  # type: ignore[method-assign]
    app._rebuild_list = lambda: None  # type: ignore[method-assign]
    app.query_one = lambda *_a, **_k: box  # type: ignore[method-assign]
    app.prevent = lambda *_a, **_k: _Prevent()  # type: ignore[method-assign]
    app.action_more_by_author()
    assert app.tab == "themes"
    assert app.search == "by:oldjobobo"
    assert box.value == "by:oldjobobo"
    assert "1 / 2" in notes[0]


def test_g_on_pack_jumps_to_plugins() -> None:
    from omastore.app import OmaStoreApp
    from omastore.packs import get_pack

    app = OmaStoreApp()
    app.tab = "packs"
    app.selected_pack = get_pack("finance")
    app.items = [
        Item(
            kind="plugin",
            id="io.github.5d0tal1gat0r.stocks",
            name="Stocks",
            verification="verified",
        )
    ]
    notes: list[str] = []
    box = _Box()
    app.notify = lambda message, **_k: notes.append(str(message))  # type: ignore[method-assign]
    app._rebuild_list = lambda: None  # type: ignore[method-assign]
    app._paint_tabs = lambda: None  # type: ignore[method-assign]
    app.query_one = lambda *_a, **_k: box  # type: ignore[method-assign]
    app.prevent = lambda *_a, **_k: _Prevent()  # type: ignore[method-assign]
    app.action_more_by_author()
    assert app.tab == "plugins"
    assert app.search == "pack:finance"
    assert "Finance" in notes[0]


def test_u_on_installed_outdated_scans_listed() -> None:
    from omastore.app import OmaStoreApp, ScanScreen

    app = OmaStoreApp()
    app.tab = "installed"
    app.filters = Query(status="outdated")
    behind = Item(
        kind="plugin",
        id="old",
        name="Old",
        installed=True,
        outdated=True,
        repo="https://github.com/a/old",
    )
    app.shown = [behind]
    pushed: list[object] = []
    app.push_screen = lambda screen, callback=None: pushed.append(screen)  # type: ignore[method-assign]
    app._act = lambda name: pushed.append(name)  # type: ignore[method-assign]
    app.action_do_update()
    assert len(pushed) == 1
    assert isinstance(pushed[0], ScanScreen)


def test_maybe_pre_scan_skips_fresh_cache(monkeypatch) -> None:
    from omastore.app import OmaStoreApp

    app = OmaStoreApp()
    called: list[str] = []
    app._pre_scan = lambda key: called.append(key)  # type: ignore[method-assign]
    monkeypatch.setattr("omastore.scan.scan_cache_fresh", lambda _item, **_k: True)
    item = Item(kind="plugin", id="x", name="X", repo="https://github.com/a/x")
    app._maybe_pre_scan(item)
    assert called == []
    monkeypatch.setattr("omastore.scan.scan_cache_fresh", lambda _item, **_k: False)
    app._maybe_pre_scan(item)
    assert called == ["plugin:x"]
    app._maybe_pre_scan(Item(kind="theme", id="stock", name="Stock", builtin=True))
    assert called == ["plugin:x"]


def test_rows_are_drawn_a_page_at_a_time() -> None:
    from omastore.app import ROW_PAGE, more_prompt, next_row_limit, row_limit_for

    assert row_limit_for(ROW_PAGE, 0) == ROW_PAGE
    assert row_limit_for(ROW_PAGE, ROW_PAGE - 1) == ROW_PAGE
    # A selected row past the page is still drawn, in whole pages.
    assert row_limit_for(ROW_PAGE, ROW_PAGE) == 2 * ROW_PAGE
    assert row_limit_for(ROW_PAGE, 3200) == 7 * ROW_PAGE
    # The limit never shrinks under the user: a list that grows keeps its rows.
    assert row_limit_for(4 * ROW_PAGE, 3) == 4 * ROW_PAGE
    assert next_row_limit(ROW_PAGE) == 3 * ROW_PAGE
    assert next_row_limit(3 * ROW_PAGE) == 9 * ROW_PAGE
    assert "5465 more" in more_prompt(5465).plain


def test_more_row_draws_more_and_never_acts() -> None:
    from types import SimpleNamespace

    from omastore.app import MORE_ROW_ID, ROW_PAGE, OmaStoreApp

    app = OmaStoreApp()
    app.shown = [
        Item(kind="plugin", id=f"p{n}", name=f"P{n}", install_url=f"https://github.com/x/p{n}")
        for n in range(ROW_PAGE + 20)
    ]
    app.selected = app.shown[0]
    acts: list[str] = []
    rebuilt: list[int] = []
    app._act = lambda name: acts.append(name)  # type: ignore[method-assign]
    app._rebuild_list = lambda: rebuilt.append(app._row_limit)  # type: ignore[method-assign]

    app.on_option_selected(SimpleNamespace(option_id=MORE_ROW_ID))  # type: ignore[arg-type]
    assert acts == [], "enter on the more row installs nothing"
    assert rebuilt == [3 * ROW_PAGE]
    assert app.selected is app.shown[ROW_PAGE], "lands on the first new row"
    assert app._reveal_selected is True

    app._select_key(MORE_ROW_ID)  # everything is drawn now: nothing more to do
    app._row_limit = len(app.shown)
    app._select_key(MORE_ROW_ID)
    assert acts == []
