from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from omastore.models import Item, slugify
from omastore.safety import contained_child, safe_cli_arg, theme_aliases, theme_repo_aliases


def _home() -> Path:
    return Path.home()


def user_themes_dir() -> Path:
    return _home() / ".config" / "omarchy" / "themes"


def user_plugins_dir() -> Path:
    return _home() / ".config" / "omarchy" / "plugins"


def user_icons_dir() -> Path:
    return _home() / ".config" / "omarchy" / "icons"


def stock_icons_dir() -> Path:
    return Path(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy")) / "icons"


def icon_sets_supported() -> bool:
    """Icon sets arrived with Omarchy 4.6. Older releases have no `omarchy icons`."""
    root = Path(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy"))
    return (root / "bin" / "omarchy-icons-list").is_file()


ICON_SET_ABOUT = (
    "Icon sets are new in Omarchy 4.6. A set says what each app icon looks like; "
    "the theme says which colors it is drawn in.\n\n"
    "Press `a` or `enter` to switch. omastore runs `omarchy icons set`.\n\n"
    "There is no community catalog for icon sets yet. To add one from git, run "
    "`omarchy icons install <git url>`; it then shows up here."
)


def icon_set_id(name: str) -> str:
    """Folder name of a set, from the name `omarchy icons list` shows."""
    return str(name or "").strip().lower().replace(" ", "-")


def icon_set_preview_file(set_id: str) -> Path | None:
    """The set's own preview image: the user's copy first, then the built-in one."""
    for root in (user_icons_dir(), stock_icons_dir()):
        found = _preview_in(_existing_child(root, set_id))
        if found:
            return found
    return None


def shell_json_path() -> Path:
    root = os.environ.get("XDG_CONFIG_HOME")
    if root:
        return Path(root) / "omarchy" / "shell.json"
    return _home() / ".config" / "omarchy" / "shell.json"


def _layout_entry_id(entry: object) -> str:
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        return str(entry.get("id") or "").strip()
    return ""


def _hidden_ids(entry: object) -> list[str]:
    if not isinstance(entry, dict):
        return []
    hidden = entry.get("hiddenEntries")
    if not isinstance(hidden, list):
        return []
    ids: list[str] = []
    seen: set[str] = set()
    for row in hidden:
        ident = _layout_entry_id(row)
        if not ident or ident in seen:
            continue
        seen.add(ident)
        ids.append(ident)
    return ids


def _read_shell_json(path: Path | None = None) -> dict | None:
    target = path or shell_json_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None
    return raw if isinstance(raw, dict) else None


def _walk_hidden(raw: dict, plugin_id: str | None = None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    def add(owner: str, hid: str) -> None:
        if not owner or not hid:
            return
        rows = out.setdefault(owner, [])
        if hid not in rows:
            rows.append(hid)

    layout = raw.get("bar")
    sections = layout.get("layout") if isinstance(layout, dict) else None
    bags: list[object] = []
    if isinstance(sections, dict):
        bags.extend(sections.values())
    plugins = raw.get("plugins")
    if isinstance(plugins, list):
        bags.append(plugins)
    for rows in bags:
        if not isinstance(rows, list):
            continue
        for entry in rows:
            owner = _layout_entry_id(entry)
            if plugin_id is not None and owner != plugin_id:
                continue
            for hid in _hidden_ids(entry):
                add(owner, hid)
    return out


def hidden_bar_widgets(plugin_id: str, *, path: Path | None = None, data: dict | None = None) -> list[str]:
    """Read-only: widget ids stashed in this plugin's hiddenEntries. Never writes."""
    ident = (plugin_id or "").strip()
    if not ident:
        return []
    raw = data if isinstance(data, dict) else _read_shell_json(path)
    if not raw:
        return []
    return _walk_hidden(raw, ident).get(ident, [])


def hidden_entries_by_plugin(*, path: Path | None = None, data: dict | None = None) -> dict[str, list[str]]:
    """Read-only map of plugin id -> hiddenEntries widget ids. Never writes."""
    raw = data if isinstance(data, dict) else _read_shell_json(path)
    if not raw:
        return {}
    return _walk_hidden(raw)


HIDDEN_WIDGET_WARN = (
    "These widgets are hidden inside this plugin. "
    "They will be put back on the bar first"
)
_HIDDEN_LIST_CAP = 12


def layout_remove_warnings(plugin_id: str, *, path: Path | None = None) -> list[str]:
    hidden = hidden_bar_widgets(plugin_id, path=path)
    if not hidden:
        return []
    shown = hidden[:_HIDDEN_LIST_CAP]
    listing = ", ".join(shown)
    extra = len(hidden) - len(shown)
    if extra:
        listing += f", and {extra} more"
    return [f"{HIDDEN_WIDGET_WARN}: {listing}"]


def _as_layout_entry(row: object) -> dict | None:
    ident = _layout_entry_id(row)
    if not ident:
        return None
    if isinstance(row, dict):
        return dict(row)
    return {"id": ident}


def _ids_in_layout(sections: dict) -> set[str]:
    ids: set[str] = set()
    for rows in sections.values():
        if not isinstance(rows, list):
            continue
        for entry in rows:
            ident = _layout_entry_id(entry)
            if ident:
                ids.add(ident)
    return ids


def _write_shell_json(path: Path, data: dict) -> bool:
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _take_hidden_rows(entry: dict, plugin_id: str, present: set[str]) -> list[dict]:
    hidden = entry.get("hiddenEntries")
    if not isinstance(hidden, list) or not hidden:
        return []
    rows: list[dict] = []
    for row in hidden:
        obj = _as_layout_entry(row)
        if obj is None:
            continue
        hid = _layout_entry_id(obj)
        if hid == plugin_id or hid in present:
            continue
        present.add(hid)
        rows.append(obj)
    return rows


def restore_hidden_bar_widgets(plugin_id: str, *, path: Path | None = None) -> list[str]:
    """Move hiddenEntries back onto the bar section, then clear them. Returns restored ids."""
    ident = (plugin_id or "").strip()
    if not ident:
        return []
    target = path or shell_json_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return []
    if not isinstance(raw, dict):
        return []
    bar = raw.get("bar")
    if not isinstance(bar, dict):
        return []
    sections = bar.get("layout")
    if not isinstance(sections, dict):
        return []
    present = _ids_in_layout(sections)
    restored: list[str] = []
    changed = False
    for section_name, rows in list(sections.items()):
        if not isinstance(rows, list):
            continue
        new_rows: list[object] = []
        section_changed = False
        for entry in rows:
            if _layout_entry_id(entry) != ident or not isinstance(entry, dict):
                new_rows.append(entry)
                continue
            taken = _take_hidden_rows(entry, ident, present)
            entry = dict(entry)
            if "hiddenEntries" in entry:
                entry.pop("hiddenEntries", None)
                section_changed = True
            new_rows.append(entry)
            if taken:
                new_rows.extend(taken)
                restored.extend(_layout_entry_id(row) for row in taken)
                section_changed = True
        if section_changed:
            sections[section_name] = new_rows
            changed = True
    plugins = raw.get("plugins")
    if isinstance(plugins, list):
        right = sections.get("right")
        if not isinstance(right, list):
            right = []
        plugin_changed = False
        new_plugins: list[object] = []
        extra_right: list[dict] = []
        for entry in plugins:
            if _layout_entry_id(entry) != ident or not isinstance(entry, dict):
                new_plugins.append(entry)
                continue
            taken = _take_hidden_rows(entry, ident, present)
            entry = dict(entry)
            if "hiddenEntries" in entry:
                entry.pop("hiddenEntries", None)
                plugin_changed = True
            new_plugins.append(entry)
            extra_right.extend(taken)
            restored.extend(_layout_entry_id(row) for row in taken)
        if plugin_changed or extra_right:
            raw["plugins"] = new_plugins
            sections["right"] = [*right, *extra_right]
            changed = True
    if not changed:
        return []
    if not _write_shell_json(target, raw):
        return []
    return restored


def stock_themes_dir() -> Path:
    omarchy = os.environ.get("OMARCHY_PATH", "/usr/share/omarchy")
    return Path(omarchy) / "themes"


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def git_head(path: Path) -> str:
    try:
        if not path.exists():
            return ""
        completed = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            check=False,
            text=True,
            capture_output=True,
            timeout=10,
            env=_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _existing_child(root: Path, name: str) -> Path | None:
    if not name:
        return None
    direct = contained_child(root, name)
    if direct is not None and (direct.is_dir() or direct.is_symlink()):
        return direct
    if not root.is_dir():
        return None
    needle = name.lower()
    for entry in root.iterdir():
        child = contained_child(root, entry.name)
        if child is None:
            continue
        if entry.name.lower() == needle and (entry.is_dir() or entry.is_symlink()):
            return child
    return None


def installed_theme_path(slug: str) -> Path | None:
    return _existing_child(user_themes_dir(), slug)


def installed_plugin_path(plugin_id: str) -> Path | None:
    return _existing_child(user_plugins_dir(), plugin_id)


_PREVIEW_NAMES = ("preview.png", "preview.webp", "preview.jpg", "preview.jpeg")


def _preview_in(folder: Path | None) -> Path | None:
    if folder is None or not folder.is_dir():
        return None
    for name in _PREVIEW_NAMES:
        path = folder / name
        if path.is_file():
            return path
    return None


def theme_preview_file(slug: str) -> Path | None:
    """User theme preview first, then the stock Omarchy copy."""
    found = _preview_in(installed_theme_path(slug))
    if found:
        return found
    return _preview_in(_existing_child(stock_themes_dir(), slug))


def plugin_preview_file(plugin_id: str) -> Path | None:
    return _preview_in(installed_plugin_path(plugin_id))


def run_omarchy(*args: str, check: bool = False, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["omarchy", *args],
            check=check,
            text=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        raise
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(["omarchy", *args], 1, "", "omarchy timed out")


ThemeDirs = tuple[dict[str, str], dict[str, str]]  # (user, stock): lowercased name -> name on disk


@dataclass
class LocalState:
    current_theme: str = ""
    current_slug: str = ""
    theme_names: dict[str, str] = field(default_factory=dict)  # slug -> display
    extra_slugs: set[str] = field(default_factory=set)
    stock_slugs: set[str] = field(default_factory=set)
    plugins: dict[str, dict] = field(default_factory=dict)
    omarchy_ok: bool = True
    error: str = ""
    # Stock themes made for other hardware (Omarchy 4.6 `hardware` file) that
    # `omarchy theme list` leaves out on this machine.
    hidden_stock_slugs: set[str] = field(default_factory=set)
    theme_dirs: ThemeDirs | None = None
    icon_sets: dict[str, str] = field(default_factory=dict)  # set id -> display name
    current_icons: str = ""  # set id in use
    extra_icon_ids: set[str] = field(default_factory=set)  # sets in ~/.config/omarchy/icons

    def theme_display(self, slug: str) -> str:
        return self.theme_names.get(slug, slug)


def omarchy_version() -> str:
    """Version of the installed Omarchy, e.g. '4.6.0'. '' when it cannot be read.

    `omarchy version` is the packaged version; $OMARCHY_PATH/version can be a
    development placeholder, so it is only the fallback.
    """
    try:
        completed = run_omarchy("version", timeout=10)
    except FileNotFoundError:
        completed = None
    if completed is not None and completed.returncode == 0:
        first = (completed.stdout or "").strip().splitlines()
        if first and first[0].strip():
            return first[0].strip()
    root = Path(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy"))
    try:
        return (root / "version").read_text(encoding="utf-8").strip().splitlines()[0].strip()
    except (OSError, IndexError, UnicodeError):
        return ""


def version_tuple(text: str) -> tuple[int, ...]:
    """Leading numeric parts of a version: '4.6.0-rc2' -> (4, 6, 0)."""
    parts: list[int] = []
    for piece in str(text or "").strip().split("."):
        digits = ""
        for ch in piece:
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        parts.append(int(digits))
        if digits != piece:
            break
    return tuple(parts)


def _dir_names(root: Path) -> dict[str, str]:
    """Lowercased directory name -> name on disk, read in one pass over root."""
    names: dict[str, str] = {}
    try:
        entries = sorted(root.iterdir()) if root.is_dir() else []
    except OSError:
        return names
    for entry in entries:
        try:
            if not (entry.is_dir() or entry.is_symlink()):
                continue
        except OSError:
            continue
        child = contained_child(root, entry.name)
        if child is None:
            continue
        names.setdefault(entry.name.lower(), child.name)
    return names


def theme_dir_index() -> ThemeDirs:
    """Installed theme directories, user first. One listing per directory."""
    return _dir_names(user_themes_dir()), _dir_names(stock_themes_dir())


def hardware_limited_themes(root: Path | None = None) -> set[str]:
    """Stock theme folders that carry a `hardware` file (made for one machine)."""
    base = stock_themes_dir() if root is None else root
    found: set[str] = set()
    try:
        entries = list(base.iterdir()) if base.is_dir() else []
    except OSError:
        return found
    for entry in entries:
        try:
            if entry.is_dir() and (entry / "hardware").is_file():
                found.add(entry.name)
        except OSError:
            continue
    return found


def _dir_slugs(path: Path) -> set[str]:
    if not path.is_dir():
        return set()
    slugs: set[str] = set()
    for entry in path.iterdir():
        if not (entry.is_dir() or entry.is_symlink()):
            continue
        if contained_child(path, entry.name) is None:
            continue
        slugs.add(entry.name.lower())
        slugs.add(slugify(entry.name))
    return slugs


_LOCAL_QUERIES = (("theme", "list"), ("theme", "current"), ("plugin", "list", "--json"))
_ICON_QUERIES = (("icons", "list"), ("icons", "current", "--id"))


def _run_local_queries(*, icons: bool = False) -> list[subprocess.CompletedProcess[str]]:
    """The read-only `omarchy` queries, side by side. Icon queries only on 4.6+."""
    from concurrent.futures import ThreadPoolExecutor

    calls = (*_LOCAL_QUERIES, *(_ICON_QUERIES if icons else ()))
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        futures = [pool.submit(run_omarchy, *call) for call in calls]
        return [future.result() for future in futures]


def _load_icon_sets(
    state: LocalState,
    listed: subprocess.CompletedProcess[str],
    current: subprocess.CompletedProcess[str],
) -> None:
    if listed.returncode != 0:
        return
    for line in listed.stdout.splitlines():
        name = line.strip()
        ident = icon_set_id(name)
        if ident and safe_cli_arg(ident):
            state.icon_sets[ident] = name
    if current.returncode == 0:
        state.current_icons = icon_set_id(current.stdout.strip().splitlines()[0] if current.stdout.strip() else "")
    state.extra_icon_ids = {name for name in _dir_names(user_icons_dir())}


def _hide_hardware_limited(state: LocalState, listed_ok: bool) -> None:
    """Drop stock themes made for other hardware that `omarchy theme list` left out.

    Omarchy 4.6 hides them from its own pickers; `omarchy theme set` still
    applies one, so the theme in use stays listed.
    """
    if not listed_ok or not state.theme_names:
        return
    for name in hardware_limited_themes():
        lowered, slug = name.lower(), slugify(name)
        if slug in state.theme_names or lowered in state.theme_names:
            continue
        if slug and slug == state.current_slug:
            continue
        if {lowered, slug} & state.extra_slugs:
            continue
        state.stock_slugs.discard(lowered)
        state.stock_slugs.discard(slug)
        state.hidden_stock_slugs.update(x for x in (lowered, slug) if x)
        if state.theme_dirs is not None:
            state.theme_dirs[1].pop(lowered, None)


def load_local() -> LocalState:
    state = LocalState()
    state.extra_slugs = _dir_slugs(user_themes_dir())
    state.stock_slugs = _dir_slugs(stock_themes_dir())
    state.theme_dirs = theme_dir_index()

    with_icons = icon_sets_supported()
    try:
        listed, current, plugins, *icon_rows = _run_local_queries(icons=with_icons)
    except FileNotFoundError:
        state.omarchy_ok = False
        state.error = "omarchy CLI not found on PATH"
        return state

    if listed.returncode == 0:
        for line in listed.stdout.splitlines():
            name = line.strip()
            if name:
                state.theme_names[slugify(name)] = name
    if current.returncode == 0:
        state.current_theme = current.stdout.strip()
        state.current_slug = slugify(state.current_theme)
    _hide_hardware_limited(state, listed.returncode == 0)
    if len(icon_rows) == 2:
        _load_icon_sets(state, icon_rows[0], icon_rows[1])
    if plugins.returncode == 0 and plugins.stdout.strip():
        try:
            rows = json.loads(plugins.stdout)
        except json.JSONDecodeError:
            rows = []
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and row.get("id"):
                    state.plugins[str(row["id"])] = row
    elif plugins.returncode != 0:
        state.error = plugins.stderr.strip() or "could not list plugins"
    return state


def theme_list_name(aliases: set[str], local: LocalState, dirs: ThemeDirs | None = None) -> str:
    """Display name from `omarchy theme list`, else an installed directory basename.

    `dirs` is the directory index for this pass. Probing the disk once per alias
    cost over a second on a full catalog, so callers that loop pass one in.
    """
    needles = {alias for alias in aliases if alias} | {slugify(alias) for alias in aliases if alias}
    needles.discard("")
    for alias in needles:
        name = local.theme_names.get(alias)
        if name:
            return name
    if dirs is None:
        dirs = local.theme_dirs if local.theme_dirs is not None else theme_dir_index()
    user, stock = dirs
    for alias in sorted(needles):
        found = user.get(alias.lower()) or stock.get(alias.lower())
        if found:
            return found
    extra = needles & (local.extra_slugs | local.stock_slugs)
    if extra:
        return max(extra, key=len)
    return ""


def omarchy_theme_name(item: Item, local: LocalState | None = None) -> str:
    """Operand for `omarchy theme set`. Catalog titles like Retro '82 are not always valid."""
    stored = str(getattr(item, "local_name", "") or "").strip()
    if stored:
        return stored
    aliases = theme_aliases(item)
    ident = str(getattr(item, "id", "") or "")
    if ident:
        aliases.add(ident)
        aliases.add(slugify(ident))
    name = str(getattr(item, "name", "") or "")
    if name:
        aliases.add(slugify(name))
    state = local if local is not None else load_local()
    found = theme_list_name(aliases, state)
    if found:
        return found
    return ident or name


def local_fingerprint() -> tuple:
    """Cheap disk snapshot: current theme link, extra themes, plugins, shell.json."""
    paths = (
        Path.home() / ".local/state/omarchy/current/theme",
        user_themes_dir(),
        user_plugins_dir(),
        shell_json_path(),
        Path.home() / ".local/state/omarchy/current/icons.name",
        user_icons_dir(),
    )
    rows: list[tuple[str, int, str]] = []
    for path in paths:
        try:
            st = path.lstat()
            target = ""
            if path.is_symlink():
                try:
                    target = str(path.resolve(strict=False))
                except OSError:
                    target = os.readlink(path)
            rows.append((str(path), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), target))
        except OSError:
            rows.append((str(path), 0, ""))
    return tuple(rows)


def overlay(items: list[Item], local: LocalState) -> list[Item]:
    incoming = [item for item in items if not item.local_only]
    known_theme_slugs: set[str] = set()
    known_plugin_ids = {item.id for item in incoming if item.kind == "plugin"}
    local_slugs = set(local.theme_names) | local.extra_slugs | local.stock_slugs
    theme_dirs = local.theme_dirs if local.theme_dirs is not None else theme_dir_index()
    result: list[Item] = []

    for item in incoming:
        if item.kind == "theme":
            aliases = theme_aliases(item)
            repo_al = theme_repo_aliases(item)
            id_al = {a for a in (item.id.lower(), slugify(item.id)) if a}
            title_al = {a for a in (slugify(item.name),) if a} - id_al
            title_stock_collision = bool(title_al & local.stock_slugs) and not bool(
                id_al & local.stock_slugs
            ) and not bool(repo_al & local.stock_slugs)
            if repo_al and title_stock_collision and not (repo_al & local.extra_slugs):
                item.installed = False
                item.current = False
                item.extra = False
                item.builtin = False
            else:
                item.installed = bool(aliases & local_slugs)
                item.current = local.current_slug in aliases
                item.extra = bool(aliases & local.extra_slugs)
                item.builtin = bool(item.builtin) or (
                    bool(aliases & local.stock_slugs) and not item.extra
                )
            item.local_name = theme_list_name(aliases, local, theme_dirs)
            # The catalog can call a theme built-in that this Omarchy does not
            # ship: one dropped by a later release, or made for other hardware.
            item.unshipped = bool(
                item.builtin
                and not item.installed
                and local.stock_slugs
                and not (aliases & local.stock_slugs)
            )
            known_theme_slugs.update(id_al)
            if item.installed:
                known_theme_slugs.update(aliases & local_slugs)
        else:
            row = local.plugins.get(item.id)
            if row:
                item.installed = True
                item.enabled = bool(row.get("enabled"))
                item.first_party = bool(row.get("firstParty")) or item.first_party
            else:
                item.installed = False
                item.enabled = False
        result.append(item)

    for slug, name in local.theme_names.items():
        if slug in known_theme_slugs or slugify(slug) in known_theme_slugs:
            continue
        known_theme_slugs.add(slug)
        if slugify(slug):
            known_theme_slugs.add(slugify(slug))
        result.append(
            Item(
                kind="theme",
                id=slug,
                name=name,
                installed=True,
                current=slug == local.current_slug,
                extra=slug in local.extra_slugs,
                builtin=slug in local.stock_slugs and slug not in local.extra_slugs,
                local_only=True,
                local_name=name,
                description="Installed locally. Not listed in the community catalog.",
            )
        )
    for slug in local.extra_slugs | local.stock_slugs:
        if slug in known_theme_slugs or slugify(slug) in known_theme_slugs or slug in local.theme_names:
            continue
        known_theme_slugs.add(slug)
        if slugify(slug):
            known_theme_slugs.add(slugify(slug))
        result.append(
            Item(
                kind="theme",
                id=slug,
                name=slug,
                installed=True,
                current=slug == local.current_slug,
                extra=slug in local.extra_slugs,
                builtin=slug in local.stock_slugs and slug not in local.extra_slugs,
                local_only=True,
                local_name=slug,
                description="Installed locally. Not listed in the community catalog.",
            )
        )
    for set_id, name in sorted(local.icon_sets.items()):
        extra = set_id in local.extra_icon_ids
        result.append(
            Item(
                kind="icons",
                id=set_id,
                name=name,
                installed=True,
                current=set_id == local.current_icons,
                extra=extra,
                builtin=not extra,
                local_only=True,
                local_name=name,
                description=(
                    "Every app shows the icon its package installed."
                    if set_id == "original"
                    else "Icon set for the launcher and dock, drawn in the current theme's colors."
                ),
                readme=ICON_SET_ABOUT,
            )
        )
    for plugin_id, row in local.plugins.items():
        if plugin_id in known_plugin_ids:
            continue
        result.append(
            Item(
                kind="plugin",
                id=plugin_id,
                name=str(row.get("name") or plugin_id),
                installed=True,
                enabled=bool(row.get("enabled")),
                first_party=bool(row.get("firstParty")),
                builtin=bool(row.get("firstParty")),
                local_only=True,
                tags=list(row.get("kinds") or []),
                description="Installed locally. Not listed in the community catalog.",
            )
        )
    return result
