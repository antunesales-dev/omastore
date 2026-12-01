"""`omastore doctor`: what omastore found on this machine, and what is missing."""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from typing import Literal

Status = Literal["ok", "warn", "fail"]
_MARKS = {"ok": "✓", "warn": "!", "fail": "✗"}

# Catalog installs go through `omarchy theme install` and `omarchy plugin add`,
# which the shell plugin system brought in with Omarchy 4.
MIN_OMARCHY = (4, 0)
ICON_SETS_SINCE = (4, 6)


@dataclass
class Check:
    name: str
    status: Status
    detail: str
    hint: str = ""

    @property
    def mark(self) -> str:
        return _MARKS[self.status]


def _omarchy() -> list[Check]:
    from omastore.local import icon_sets_supported, omarchy_version, version_tuple

    if not shutil.which("omarchy"):
        return [Check("omarchy", "fail", "not found on PATH", "omastore installs with the official omarchy CLI.")]
    text = omarchy_version()
    version = version_tuple(text)
    if not version:
        return [Check("omarchy", "warn", "found, version unknown")]
    rows: list[Check] = []
    if version[:2] < MIN_OMARCHY:
        rows.append(
            Check(
                "omarchy",
                "fail",
                text,
                "needs Omarchy 4 or newer for `omarchy theme install` and `omarchy plugin add`.",
            )
        )
    else:
        rows.append(Check("omarchy", "ok", text))
    if icon_sets_supported():
        rows.append(Check("icon sets", "ok", "omarchy icons is available (omastore icons, Installed tab)"))
    elif version[:2] >= ICON_SETS_SINCE:
        rows.append(Check("icon sets", "warn", "omarchy icons not found in $OMARCHY_PATH/bin"))
    else:
        rows.append(Check("icon sets", "ok", "not in this Omarchy (they arrive with 4.6)"))
    return rows


def _themes() -> list[Check]:
    from omastore.local import load_local

    local = load_local()
    if not local.omarchy_ok:
        return []
    rows = [
        Check(
            "local state",
            "warn" if local.error else "ok",
            local.error
            or f"{len(local.theme_names)} themes, {len(local.plugins)} plugins, current theme {local.current_theme or '?'}",
        )
    ]
    if local.hidden_stock_slugs:
        hidden = ", ".join(sorted(local.hidden_stock_slugs))
        rows.append(Check("hardware themes", "ok", f"hidden here, made for other machines: {hidden}"))
    return rows


def _sandbox() -> Check:
    from omastore.scan import bwrap_available

    if bwrap_available():
        return Check("scan sandbox", "ok", "bubblewrap found: scans run with no network and no HOME")
    return Check(
        "scan sandbox",
        "warn",
        "bubblewrap not found: scans still run, but not isolated",
        "install it with: sudo pacman -S bubblewrap",
    )


def _git() -> Check:
    if shutil.which("git"):
        return Check("git", "ok", "found (update checks, clone fallback for big repos)")
    return Check("git", "warn", "not found: no update checks, and repos over 12 MiB cannot be scanned")


def _catalogs() -> list[Check]:
    from omastore.catalog import _CACHE_FILES, cache_dir, catalog_cache_age_label

    root = cache_dir()
    missing = [name for name in _CACHE_FILES if not (root / name).is_file()]
    if missing:
        return [Check("catalogs", "warn", "not downloaded yet", "run: omastore refresh")]
    return [Check("catalogs", "ok", f"cached in {root} ({catalog_cache_age_label() or 'age unknown'})")]


def _python() -> Check:
    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info < (3, 12):
        return Check("python", "fail", version, "needs Python 3.12 or newer")
    try:
        from importlib.metadata import version as dist_version

        textual = dist_version("textual")
    except Exception:
        textual = "?"
    return Check("python", "ok", f"{version}, textual {textual}")


def _mcp() -> Check:
    from omastore.mcp import mutate_allowed

    if mutate_allowed():
        return Check(
            "mcp",
            "warn",
            "OMASTORE_MCP_ALLOW_MUTATE is set: agents can install and remove",
            "unset it to make `omastore mcp` read-only again.",
        )
    return Check("mcp", "ok", "read-only (install/remove tools are not registered)")


def run_checks() -> list[Check]:
    rows: list[Check] = []
    rows.extend(_omarchy())
    rows.append(_python())
    rows.append(_sandbox())
    rows.append(_git())
    rows.extend(_catalogs())
    try:
        rows.extend(_themes())
    except Exception as exc:  # a broken local read is a finding, not a crash
        rows.append(Check("local state", "warn", f"could not read: {exc.__class__.__name__}"))
    rows.append(_mcp())
    if os.environ.get("OMARCHY_PATH") and not os.path.isdir(os.environ["OMARCHY_PATH"]):
        rows.append(Check("OMARCHY_PATH", "warn", f"{os.environ['OMARCHY_PATH']} does not exist"))
    return rows
