"""Pre-install static scan. Fetch a tree, never execute it, fail closed."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Literal
from urllib.parse import quote, urlparse

from omastore import __version__
from omastore.credits import PLUGIN_STORE_REPO, THEME_STORE_REPO
from omastore.models import Item
from omastore.safety import (
    FETCH_TIMEOUT,
    MAX_FETCH_BYTES,
    allowed_install_url,
    fetch_bytes,
)

Verdict = Literal["clean", "warn", "block"]
Severity = Literal["block", "warn"]

MAX_ARCHIVE_BYTES = MAX_FETCH_BYTES
MAX_EXTRACTED_FILES = 800
# A 12 MiB gzip can unpack to gigabytes, and the scan unpacks into /tmp (RAM).
MAX_EXTRACTED_BYTES = 96 * 1024 * 1024
# Files pulled in by reference from a skipped directory (tests/, dist/, vendor/).
MAX_REFERENCED_FILES = 200
# A clone is the fallback for repos too big to fetch as an archive (themes with
# wallpapers), so it gets more room, checked before anything is checked out.
MAX_CLONE_BYTES = 768 * 1024 * 1024
MAX_CLONE_FILES = 6000
MAX_SCAN_FILE_BYTES = 256 * 1024
MAX_FINDINGS = 40
MAX_FINDINGS_PER_FILE = 8
CLONE_TIMEOUT = 60
SANDBOX_TIMEOUT = 45
BASE64_MIN = 400
SCAN_CACHE_TTL = 6 * 60 * 60

SKIP_DIRS = {
    ".git",
    ".github",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".tox",
    "dist",
    "build",
    "vendor",
    ".idea",
    ".vscode",
    "tests",
    "test",
    "__tests__",
    "spec",
    "e2e",
}

def _is_test_file(name: str) -> bool:
    lower = (name or "").lower()
    return (
        ".test." in lower
        or ".spec." in lower
        or lower.endswith("_test.py")
        or lower.endswith("_test.js")
        or lower.endswith("_test.ts")
        or lower.startswith("test_")
    )


SKIP_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
    ".mp3",
    ".mp4",
    ".webm",
    ".wav",
    ".so",
    ".dll",
    ".dylib",
    ".wasm",
    ".zip",
    ".gz",
    ".bz2",
    ".xz",
    ".7z",
    ".pdf",
    ".bin",
    ".qmlc",
    ".pyc",
    ".pyo",
    ".svg",
}

CODE_SUFFIXES = {
    ".qml",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".py",
    ".sh",
    ".bash",
    ".zsh",
    ".fish",
    ".desktop",
    ".xml",
    ".html",
    ".htm",
    ".css",
    ".conf",
    ".toml",
    ".yaml",
    ".yml",
    ".qmlinc",
    ".lua",
    ".pl",
    ".rb",
    ".php",
    ".awk",
    ".ps1",
    ".service",
    ".timer",
    ".socket",
    ".path",
    ".rules",
}

DOC_SUFFIXES = {".md", ".txt", ".rst"}

# Compiled code the scan cannot read. Native code is a block; bytecode is a warn.
NATIVE_SUFFIXES = {".so", ".dll", ".dylib"}
COMPILED_SUFFIXES = {".wasm", ".qmlc", ".jsc", ".pyc", ".pyo", ".bin"}
_ELF_MAGIC = b"\x7fELF"

# Text where a bidirectional control character is expected to be data, not code.
_BIDI_DATA_SUFFIXES = {".json", ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".desktop"}

MANIFEST_NAMES = ("plugin.json", "manifest.json", "omarchy-plugin.json")

MANIFEST_FILE_KEYS = ("main", "qml", "entry", "source", "file", "module")
MANIFEST_FILE_LIST_KEYS = ("files", "qmlFiles", "components", "modules")
# Omarchy's own manifest names its QML under entryPoints: {"barWidget": "Widget.qml"}.
MANIFEST_FILE_MAP_KEYS = ("entryPoints",)

# Hosts a plugin may mention without counting as a mystery endpoint.
OK_HOSTS = {
    "github.com",
    "www.github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "codeload.github.com",
    "user-attachments.githubusercontent.com",
    "camo.githubusercontent.com",
    "api.github.com",
    "omarchytheme.com",
    "www.omarchytheme.com",
    "omarchyplugins.com",
    "www.omarchyplugins.com",
    "omarchy.org",
    "www.omarchy.org",
    "w3.org",
    "www.w3.org",
}

HANCORE_ISSUES_NEW = f"{PLUGIN_STORE_REPO}/issues/new"
HANCORE_ADVISORY_NEW = f"{PLUGIN_STORE_REPO}/security/advisories/new"
LIMEHAWK_ISSUES_NEW = f"{THEME_STORE_REPO}/issues/new"

_NETWORK_APIS = [
    (re.compile(r"\bfetch\s*\("), "fetch(", "network", "warn"),
    (re.compile(r"\bXMLHttpRequest\b"), "XMLHttpRequest", "network", "warn"),
    (re.compile(r"\bQNetworkAccessManager\b"), "QNetworkAccessManager", "network", "warn"),
    (re.compile(r"\bWebSocket\b"), "WebSocket", "network", "warn"),
    (re.compile(r"\bwget\b"), "wget", "network", "warn"),
    (re.compile(r"\bcurl\b"), "curl", "network", "warn"),
    (re.compile(r"\burllib\.request\b"), "urllib.request", "network", "warn"),
    (re.compile(r"\brequests\.(get|post|put|delete|request)\s*\("), "requests", "network", "warn"),
    (re.compile(r"\bhttpx\."), "httpx", "network", "warn"),
    (re.compile(r"\burlopen\s*\("), "urlopen", "network", "warn"),
]

_PROCESS_APIS = [
    (re.compile(r"\bProcess\s*\{"), "QML Process", "process", "warn"),
    (re.compile(r"\bQProcess\b"), "QProcess", "process", "warn"),
    # Starting a program is a warn in every language, as QML Process is.
    (re.compile(r"\bsubprocess\b"), "subprocess", "process", "warn"),
    (re.compile(r"\bos\.system\s*\("), "os.system", "process", "warn"),
    (re.compile(r"\bos\.popen\s*\("), "os.popen", "process", "warn"),
    (re.compile(r"\bpopen\s*\("), "popen", "process", "warn"),
    (re.compile(r"\bexec\s*\("), "exec(", "process", "warn"),
    (re.compile(r"\bhyprctl\b"), "hyprctl", "process", "warn"),
    (re.compile(r"\bbash\s+-c\b"), "bash -c", "process", "warn"),
    (re.compile(r"""['\"]bash['\"]\s*,\s*['\"]-c['\"]"""), "bash -c", "process", "warn"),
    (re.compile(r"/bin/sh\b"), "/bin/sh", "process", "warn"),
    (re.compile(r"/bin/bash\b"), "/bin/bash", "process", "warn"),
    (re.compile(r"\bchild_process\b"), "child_process", "process", "warn"),
    (re.compile(r"\bspawnSync\s*\("), "spawnSync", "process", "warn"),
    (re.compile(r"\bctypes\b"), "ctypes", "process", "warn"),
    (re.compile(r"\bexecDetached\b"), "execDetached", "process", "warn"),
    (re.compile(r"\bos\.execute\s*\("), "os.execute", "process", "warn"),
    (re.compile(r"\bio\.popen\s*\("), "io.popen", "process", "warn"),
    (re.compile(r"\b(sudo|pkexec|doas)\s+[\w./-]"), "asks for root", "process", "warn"),
    # Piping a download or a decoded blob into a shell is a block in code too,
    # not only in a README.
    (re.compile(r"curl[^\n]{0,120}\|\s*(sudo\s+)?(ba|z|da)?sh\b"), "curl | bash", "process"),
    (re.compile(r"wget[^\n]{0,120}\|\s*(sudo\s+)?(ba|z|da)?sh\b"), "wget | sh", "process"),
    (re.compile(r"base64\s+(-d|--decode)[^\n]{0,80}\|\s*(sudo\s+)?(ba|z|da)?sh\b"), "base64 -d | sh", "obfuscation"),
    (re.compile(r"\b(ba|z|da)?sh\s+-i\b[^\n]{0,80}/dev/tcp/"), "interactive shell over /dev/tcp", "process"),
    (re.compile(r"/dev/tcp/"), "raw /dev/tcp socket", "network", "warn"),
    (re.compile(r"\b(nc|ncat|netcat)\b[^\n]{0,60}\s-[A-Za-z]*e\b"), "netcat -e (reverse shell)", "process"),
]

# Starting at login without the user asking for it.
_PERSISTENCE = [
    (re.compile(r"\.config/autostart\b"), "autostart entry", "persistence", "warn"),
    (re.compile(r"\.config/systemd/user\b"), "systemd user unit", "persistence", "warn"),
    (re.compile(r"\bsystemctl\s+(--user\s+)?enable\b"), "systemctl enable", "persistence", "warn"),
    (re.compile(r"(^|[^\w])\.(bashrc|zshrc|bash_profile|zprofile|profile)\b"), "shell startup file", "persistence", "warn"),
    (re.compile(r"\bcrontab\b"), "crontab", "persistence", "warn"),
]

_SECRET_APIS = [
    (re.compile(r"~/\.ssh\b"), "~/.ssh", "secrets"),
    (re.compile(r"(^|[^\w.])\.ssh/"), ".ssh/", "secrets"),
    (re.compile(r"\bid_rsa\b"), "id_rsa", "secrets"),
    (re.compile(r"\bid_ed25519\b"), "id_ed25519", "secrets"),
    (re.compile(r"BEGIN OPENSSH PRIVATE KEY"), "OpenSSH private key", "secrets"),
    (re.compile(r"/etc/shadow\b"), "/etc/shadow", "secrets"),
    (re.compile(r"\b\.gnupg\b"), ".gnupg", "secrets"),
    (re.compile(r"\b\.netrc\b"), ".netrc", "secrets"),
    (re.compile(r"\bGH_TOKEN\b"), "GH_TOKEN", "secrets"),
    (re.compile(r"\bAWS_SECRET"), "AWS_SECRET", "secrets"),
    (re.compile(r"\.aws/credentials\b"), "~/.aws/credentials", "secrets"),
    (re.compile(r"\.config/gh/hosts\.yml\b"), "GitHub CLI token", "secrets"),
    (re.compile(r"\.git-credentials\b"), ".git-credentials", "secrets"),
    (re.compile(r"\.kube/config\b"), "~/.kube/config", "secrets"),
    (re.compile(r"\.docker/config\.json\b"), "Docker registry login", "secrets"),
    (re.compile(r"\.local/share/keyrings\b"), "login keyring", "secrets"),
    # Where a plugin is supposed to keep its own token, so a warn.
    (re.compile(r"\bsecret-tool\b"), "secret-tool (keyring)", "secrets", "warn"),
    # Browser profiles: saved logins and session cookies.
    (re.compile(r"\.mozilla/firefox\b"), "Firefox profile", "secrets", "warn"),
    (re.compile(r"\.config/(google-chrome|chromium|BraveSoftware|vivaldi|microsoft-edge)\b"), "browser profile", "secrets", "warn"),
    (re.compile(r"\b(cookies\.sqlite|key4\.db|Login Data)\b"), "browser credential store", "secrets"),
    # Coding-agent logins. Omarchy 4.6 keeps several accounts on one machine.
    # Usage widgets read these on purpose, so it is a warn the confirm shows.
    (re.compile(r"\.claude/\.credentials\.json\b"), "Claude login file", "secrets", "warn"),
    (re.compile(r"\.codex/auth\.json\b"), "Codex login file", "secrets", "warn"),
    (re.compile(r"\.config/op/"), "1Password CLI config", "secrets"),
    (re.compile(r"\b(ANTHROPIC|OPENAI|GEMINI|XAI|OPENROUTER)_API_KEY\b"), "model API key", "secrets", "warn"),
    (re.compile(r"\bGITHUB_TOKEN\b"), "GITHUB_TOKEN", "secrets", "warn"),
]

# Trojan Source: characters that make code read differently from how it runs.
_BIDI_CONTROL = re.compile("[\u202a-\u202e\u2066-\u2069]")

# A quoted path to another code file, as an import or a command argument has it.
_REF_RE = re.compile(
    r"""["'`]((?:file://)?[^"'`\s]{1,200}\.(?:qml|js|mjs|cjs|py|sh|bash|zsh|fish|lua|pl|rb))["'`]"""
)

_SHELL_JSON_WRITE = re.compile(
    r"shell\.json.*(write|save|FileIO|setSource)|"
    r"(write|save|FileIO|setSource).*shell\.json",
    re.IGNORECASE,
)
_SHELL_JSON = re.compile(r"shell\.json")

_OBFUSCATION = [
    (re.compile(r"\beval\s*\("), "eval(", "obfuscation"),
    (re.compile(r"\bFunction\s*\("), "Function(", "obfuscation"),
    (re.compile(r"\batob\s*\("), "atob(", "obfuscation"),
    (re.compile(r"eval\s*\(\s*function\s*\(\s*p\s*,\s*a\s*,\s*c\s*,\s*k"), "packed JS", "obfuscation"),
    # Common in key handling; on its own it is a hint, not a block.
    (re.compile(r"String\.fromCharCode\s*\("), "String.fromCharCode", "obfuscation", "warn"),
    (re.compile(rf"[A-Za-z0-9+/]{{{BASE64_MIN},}}={{0,2}}"), "huge base64 blob", "obfuscation"),
]

_DOC_EXEC = [
    (re.compile(r"curl[^\n]{0,80}\|\s*(bash|sh)\b"), "curl | bash", "process"),
    (re.compile(r"wget[^\n]{0,80}\|\s*(bash|sh)\b"), "wget | sh", "process"),
    (re.compile(r"\bbash\s+-c\b"), "bash -c", "process", "warn"),
    (re.compile(r"\bhyprctl\b"), "hyprctl", "process", "warn"),
    (re.compile(r"\bProcess\s*\{"), "QML Process", "process", "warn"),
]

_HOST_RE = re.compile(r"https?://([A-Za-z0-9.-]+)")


_QUANTIFIERS = "?*+{"


def required_text(regex: re.Pattern[str]) -> str:
    """Plain text every match of `regex` must contain, or '' when none is sure.

    A line that lacks it cannot match, and `text in line` costs a fraction of a
    regex search. Most lines match nothing, so this is where the scan's time goes.

    Only text outside any group or class counts, with no quantifier on it, in a
    pattern with no top-level `|` and no case folding. Anything else gives ''.
    """
    if regex.flags & re.IGNORECASE:
        return ""
    source = regex.pattern
    runs: list[str] = []
    run = ""
    depth = 0
    in_class = False
    index = 0
    while index < len(source):
        char = source[index]
        step = 1
        literal = ""
        if char == "\\" and index + 1 < len(source):
            step = 2
            escaped = source[index + 1]
            # \. is a dot; \b, \s, \w and the like are not text.
            literal = "" if escaped.isalnum() else escaped
        elif in_class:
            in_class = char != "]"
        elif char == "[":
            in_class = True
        elif char == "{":
            # A repeat count, {0,120}: skip it whole. A literal brace is \{.
            close = source.find("}", index)
            step = (close - index + 1) if close != -1 else len(source) - index
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "|" and depth == 0:
            return ""
        elif char not in ".^$" + _QUANTIFIERS + "}":
            literal = char
        if literal and depth == 0 and not in_class:
            following = source[index + step : index + step + 1]
            if following and following in _QUANTIFIERS:
                literal = ""  # optional or repeated: not sure to be there once
        if literal and depth == 0 and not in_class:
            run += literal
        else:
            if run:
                runs.append(run)
            run = ""
        index += step
    if run:
        runs.append(run)
    best = max(runs, key=len, default="")
    return best if len(best) >= 3 else ""


def _rows(specs: list[tuple]) -> list[tuple]:
    """(regex, label, category, severity, required text) rows; block when severity is left out."""
    return [
        (spec[0], spec[1], spec[2], spec[3] if len(spec) > 3 else "block", required_text(spec[0]))
        for spec in specs
    ]


_CODE_PATTERNS = _rows(_NETWORK_APIS + _PROCESS_APIS + _PERSISTENCE + _SECRET_APIS + _OBFUSCATION)
_CODE_BLOCK_PATTERNS = [row for row in _CODE_PATTERNS if row[3] == "block"]
_DOC_PATTERNS = _rows(_DOC_EXEC)

_GITHUB_REPO_RE = re.compile(
    r"^https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)


@dataclass
class Finding:
    severity: Severity
    category: str
    path: str
    line: int | None
    why: str
    snippet: str = ""


@dataclass
class ScanResult:
    item_key: str
    item_id: str
    item_name: str
    kind: str
    repo: str
    verdict: Verdict
    findings: list[Finding] = field(default_factory=list)
    scanned_files: int = 0
    source: str = "catalog"
    error: str = ""
    commit: str = ""  # commit the scanned copy was at, when the fetch told us

    def allows_install(self, accept_scan_risks: bool = False) -> bool:
        """Fetch/parse failure cannot be overridden. Block hits need the flag. Warn does not refuse."""
        if self.source == "failed" or self.error:
            return False
        if self.verdict in {"clean", "warn"}:
            return True
        return bool(accept_scan_risks)

    def format_findings(self, *, limit: int = 20) -> str:
        if not self.findings:
            return "no findings"
        lines: list[str] = []
        for finding in self.findings[:limit]:
            loc = finding.path or "catalog"
            if finding.line:
                loc = f"{loc}:{finding.line}"
            lines.append(f"{finding.severity:5}  {finding.category:12}  {loc}")
            lines.append(f"       {finding.why}")
        extra = len(self.findings) - limit
        if extra > 0:
            lines.append(f"       … {extra} more")
        return "\n".join(lines)

    def format_full(self) -> str:
        bits = [
            f"scan  {self.item_key}  {self.verdict}",
        ]
        if self.repo:
            bits.append(self.repo)
        source = f"source: {self.source}"
        if self.commit:
            source += f"  commit: {self.commit[:12]}"
        if self.error:
            source += f"  error: {self.error}"
        bits.append(source)
        bits.append("")
        bits.append(self.format_findings())
        bits.append("")
        bits.append(
            "Not a sandbox. Not proof of safety. "
            "HANCORE verified is a signal, not a skip."
        )
        return "\n".join(bits)

    def cli_block_message(self) -> str:
        if self.error:
            return f"scan failed (refused): {self.error}"
        return "scan found issues:\n" + self.format_findings()


def github_owner_repo(url: str) -> tuple[str, str] | None:
    cleaned = str(url or "").strip().split("#", 1)[0].split("?", 1)[0]
    cleaned = cleaned.rstrip("/").removesuffix(".git")
    match = _GITHUB_REPO_RE.match(cleaned)
    if match:
        return match.group(1), match.group(2)
    parsed = urlparse(cleaned)
    if (parsed.hostname or "").lower() != "github.com":
        return None
    parts = [p for p in (parsed.path or "").split("/") if p]
    if len(parts) < 2:
        return None
    return parts[0], parts[1].removesuffix(".git")


def github_archive_urls(url: str) -> list[str]:
    pair = github_owner_repo(url)
    if pair is None:
        return []
    owner, name = pair
    return [
        f"https://github.com/{owner}/{name}/archive/HEAD.tar.gz",
        f"https://github.com/{owner}/{name}/archive/refs/heads/main.tar.gz",
        f"https://github.com/{owner}/{name}/archive/refs/heads/master.tar.gz",
    ]


def plugin_issues_url(repo: str) -> str:
    pair = github_owner_repo(repo)
    if pair is None:
        return ""
    owner, name = pair
    return f"https://github.com/{owner}/{name}/issues/new"


def catalog_findings(item: Item) -> list[Finding]:
    """Odd install URL is a block. Verification/warnings stay on the confirm screen."""
    findings: list[Finding] = []
    url = (item.install_url or item.repo or "").strip()
    if not url:
        findings.append(
            Finding("block", "catalog", "catalog", None, "no install URL")
        )
        return findings
    if not allowed_install_url(url):
        findings.append(
            Finding(
                "block",
                "catalog",
                "catalog",
                None,
                f"odd install URL (not a https GitHub repo): {url}",
            )
        )
        return findings
    repo = (item.repo or "").strip().rstrip("/").removesuffix(".git")
    install = url.rstrip("/").removesuffix(".git")
    if repo and install and repo.lower() != install.lower():
        findings.append(
            Finding(
                "warn",
                "catalog",
                "catalog",
                None,
                f"install URL differs from repo ({install} vs {repo})",
            )
        )
    return findings


def _looks_like_archive(data: bytes) -> bool:
    if data.startswith(b"\x1f\x8b"):
        return True
    if data[:8] == b"ustar" or b"ustar" in data[:512]:
        return True
    if data[:2] == b"PK":
        return False
    if data.lstrip().startswith(b"<") or data.startswith(b"Not Found") or data.startswith(b"404"):
        return False
    return False


class TreeTooLarge(ValueError):
    """The repo unpacks past the scan's limits. Never retried another way."""


_COMMIT_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def _clean_commit(value: object) -> str:
    text = str(value or "").strip().lower()
    return text if _COMMIT_RE.match(text) else ""


def unpack_archive(data: bytes, dest: Path) -> tuple[Path, str]:
    """Unpack a gzip tar under dest. Returns (root, commit).

    Members are counted and sized as they are read, so an archive built to
    unpack into gigabytes is refused before anything is written. GitHub records
    the commit an archive was cut from in its pax header; it is '' elsewhere.
    """
    dest.mkdir(parents=True, exist_ok=True)
    if not _looks_like_archive(data):
        raise ValueError("response is not a gzip tar archive")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        members: list[tarfile.TarInfo] = []
        total = 0
        for member in tar:
            members.append(member)
            if len(members) > MAX_EXTRACTED_FILES:
                raise ValueError(f"archive has too many files (more than {MAX_EXTRACTED_FILES})")
            if member.isfile():
                total += max(0, int(member.size))
            if total > MAX_EXTRACTED_BYTES:
                raise ValueError(
                    f"archive unpacks past {MAX_EXTRACTED_BYTES // (1024 * 1024)} MiB"
                )
        commit = _clean_commit((tar.pax_headers or {}).get("comment"))
        tar.extractall(dest, members=members, filter="data")
    entries = [p for p in dest.iterdir() if p.name not in {".", ".."}]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0], commit
    return dest, commit


def extract_archive(data: bytes, dest: Path) -> Path:
    return unpack_archive(data, dest)[0]


def shallow_clone(url: str, dest: Path) -> None:
    if not allowed_install_url(url):
        raise PermissionError(f"blocked url: {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = ""
    env["GCM_INTERACTIVE"] = "never"
    # The copy is only read. An LFS filter would download more from the repo.
    env["GIT_LFS_SKIP_SMUDGE"] = "1"
    cmd = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.symlinks=false",
        "-c",
        "protocol.file.allow=never",
        "-c",
        "protocol.ext.allow=never",
        "-c",
        "clone.recurseSubmodules=false",
        "clone",
        "--depth",
        "1",
        "--single-branch",
        "--no-tags",
        "--no-recurse-submodules",
        "--no-checkout",
        "--",
        url,
        str(dest),
    ]
    _git(cmd, env, "git clone")
    # Nothing is on disk but the compressed pack. Size the tree before the
    # checkout writes it out, so a repo built to unpack into gigabytes is refused.
    safe = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.symlinks=false"]
    listing = _git([*safe, "-C", str(dest), "ls-tree", "-r", "-l", "HEAD"], env, "git ls-tree")
    files, total = _tree_size(listing)
    if files > MAX_CLONE_FILES:
        raise TreeTooLarge(f"repository has too many files ({files})")
    if total > MAX_CLONE_BYTES:
        raise TreeTooLarge(
            f"repository unpacks to {total // (1024 * 1024)} MiB (limit {MAX_CLONE_BYTES // (1024 * 1024)})"
        )
    _git([*safe, "-C", str(dest), "checkout", "--quiet", "HEAD", "--", "."], env, "git checkout")


def _git(cmd: list[str], env: dict[str, str], what: str) -> str:
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=CLONE_TIMEOUT,
            env=env,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git is not available") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{what} timed out") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or f"{what} failed").strip()
        raise RuntimeError(detail)
    return completed.stdout or ""


def _tree_size(listing: str) -> tuple[int, int]:
    """(files, bytes) from `git ls-tree -r -l`. Submodule rows carry no size."""
    files = 0
    total = 0
    for line in listing.splitlines():
        head = line.split("\t", 1)[0].split()
        if len(head) < 4 or head[1] != "blob":
            continue
        files += 1
        try:
            total += int(head[3])
        except ValueError:
            continue
    return files, total


def _clone_commit(path: Path) -> str:
    """HEAD of a clone this module just made (hooks off, never a user's repo)."""
    try:
        completed = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return _clean_commit(completed.stdout) if completed.returncode == 0 else ""


@dataclass
class FetchedTree:
    root: Path
    source: str  # "archive" or "clone"
    commit: str = ""


@contextmanager
def fetched_tree(url: str) -> Iterator[tuple[Path, str]]:
    """Yield (root, source) for a GitHub archive or a hookless shallow clone."""
    with fetched_copy(url) as tree:
        yield tree.root, tree.source


@contextmanager
def fetched_copy(url: str) -> Iterator[FetchedTree]:
    """Like fetched_tree, and also says which commit the copy is at."""
    if not allowed_install_url(url):
        raise PermissionError(f"blocked url: {url}")
    with tempfile.TemporaryDirectory(prefix="omastore-scan-") as tmp:
        dest = Path(tmp)
        # The copy is fetched first and handed over after, so an error raised
        # while it is being read is never mistaken for a failed download.
        fetched = _fetch_archive(url, dest / "archive")
        if isinstance(fetched, FetchedTree):
            yield fetched
            return
        clone_dir = dest / "git"
        try:
            shallow_clone(url, clone_dir)
        except (PermissionError, RuntimeError, OSError, ValueError) as exc:
            detail = str(exc) or str(fetched) or "could not fetch repository"
            raise RuntimeError(detail) from exc
        yield FetchedTree(clone_dir, "clone", _clone_commit(clone_dir))


def _fetch_archive(url: str, dest: Path) -> FetchedTree | Exception | None:
    """The first GitHub archive that unpacks, else the last error (None if none tried)."""
    last_error: Exception | None = None
    for archive_url in github_archive_urls(url):
        try:
            data = fetch_bytes(archive_url, timeout=FETCH_TIMEOUT, limit=MAX_ARCHIVE_BYTES)
            root, commit = unpack_archive(data, dest)
            return FetchedTree(root, "archive", commit)
        except (
            PermissionError,
            ValueError,
            OSError,
            tarfile.TarError,
            urllib.error.URLError,
            TimeoutError,
        ) as exc:
            last_error = exc
            shutil.rmtree(dest, ignore_errors=True)
            continue
    return last_error


def _rel(root: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve())).replace("\\", "/")
    except (ValueError, OSError):
        return path.name


def _is_under(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def _text_lines(path: Path) -> list[str] | None:
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size > MAX_SCAN_FILE_BYTES:
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:2048]:
        return None
    text = raw.decode("utf-8", errors="replace")
    return text.splitlines()


def _snippet(line: str) -> str:
    text = line.strip().replace("\t", " ")
    if len(text) > 80:
        return text[:77] + "..."
    return text


def _add(
    findings: list[Finding],
    severity: Severity,
    category: str,
    path: str,
    line: int | None,
    why: str,
    snippet: str = "",
) -> None:
    _keep(findings, Finding(severity, category, path, line, why, snippet))


def _keep(findings: list[Finding], finding: Finding) -> bool:
    """Record a finding. True when it was kept.

    Each severity has its own room. With one shared cap, a file padded with
    warnings filled the report before a block further down was ever read.
    """
    if sum(1 for row in findings if row.severity == finding.severity) >= MAX_FINDINGS:
        return False
    findings.append(finding)
    return True


def _manifest_refs(payload: dict) -> list[str]:
    """Files a manifest names: Omarchy's entryPoints map, plus older key spellings."""
    refs: list[str] = []
    for key in MANIFEST_FILE_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            refs.append(value.strip())
    for key in MANIFEST_FILE_LIST_KEYS:
        value = payload.get(key)
        if isinstance(value, list):
            refs.extend(str(item).strip() for item in value if str(item).strip())
    for key in MANIFEST_FILE_MAP_KEYS:
        value = payload.get(key)
        if isinstance(value, dict):
            refs.extend(item.strip() for item in value.values() if isinstance(item, str) and item.strip())
    return refs


def manifest_files(root: Path) -> list[Path]:
    """Files under root that a manifest names. Unreadable manifests name none."""
    root = root.resolve()
    found: list[Path] = []
    for name in MANIFEST_NAMES:
        try:
            payload = json.loads((root / name).read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        for ref in _manifest_refs(payload):
            if ref.startswith(("http://", "https://", "-")) or "\x00" in ref:
                continue
            candidate = (root / ref).resolve()
            if _is_under(root, candidate) and candidate.is_file():
                found.append(candidate)
    return found


def audit_manifest(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    root = root.resolve()
    found = [root / name for name in MANIFEST_NAMES if (root / name).is_file()]
    if not found:
        return findings
    for manifest_path in found:
        rel = _rel(root, manifest_path)
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError) as exc:
            _add(
                findings,
                "block",
                "manifest",
                rel,
                None,
                f"could not parse manifest: {exc}",
            )
            continue
        if not isinstance(payload, dict):
            _add(findings, "block", "manifest", rel, None, "manifest is not an object")
            continue
        refs = _manifest_refs(payload)
        command = payload.get("installCommand") or payload.get("install")
        if isinstance(command, str) and command.strip():
            _add(
                findings,
                "block",
                "process",
                rel,
                None,
                f"manifest lists an install command: {command.strip()[:80]}",
            )
        for ref in refs:
            if ref.startswith(("http://", "https://")):
                _add(
                    findings,
                    "block",
                    "network",
                    rel,
                    None,
                    f"manifest points at a URL instead of a local file: {ref}",
                )
                continue
            if ref.startswith("-") or "\x00" in ref:
                _add(findings, "block", "manifest", rel, None, f"unsafe path in manifest: {ref}")
                continue
            candidate = (root / ref).resolve()
            if not _is_under(root, candidate):
                _add(
                    findings,
                    "block",
                    "manifest",
                    rel,
                    None,
                    f"manifest path escapes the tree: {ref}",
                )
                continue
            if not candidate.is_file():
                _add(
                    findings,
                    "warn",
                    "manifest",
                    rel,
                    None,
                    f"manifest lists missing file: {ref}",
                )
    return findings


def _host_ok(host: str) -> bool:
    host = (host or "").strip().lower().rstrip(".")
    return host in OK_HOSTS


def _scan_line(
    findings: list[Finding],
    rel: str,
    lineno: int,
    line: str,
    *,
    code: bool,
    per_file: list[int],
) -> None:
    """Match one line. per_file is [warns kept, blocks kept] for this file.

    The two counts are capped apart, and a full warn count never ends the read:
    block patterns are tried on every line of every file.
    """
    while len(per_file) < 2:
        per_file.append(0)

    def note(severity: Severity, category: str, why: str) -> None:
        slot = 1 if severity == "block" else 0
        if per_file[slot] >= MAX_FINDINGS_PER_FILE:
            return
        if _keep(findings, Finding(severity, category, rel, lineno, why, _snippet(line))):
            per_file[slot] += 1

    warns_full = per_file[0] >= MAX_FINDINGS_PER_FILE
    if warns_full and per_file[1] >= MAX_FINDINGS_PER_FILE:
        return
    if not code:
        rows = _DOC_PATTERNS
    elif warns_full:
        rows = _CODE_BLOCK_PATTERNS
    else:
        rows = _CODE_PATTERNS
    for regex, label, category, severity, needed in rows:
        if needed and needed not in line:
            continue
        if severity == "warn" and warns_full:
            continue
        if regex.search(line):
            note(severity, category, label)
    if not code:
        return
    if "json" in line or "JSON" in line or "Json" in line:
        if _SHELL_JSON_WRITE.search(line):
            note("block", "secrets", "writes shell.json")
        elif not warns_full and _SHELL_JSON.search(line):
            note("warn", "secrets", "touches shell.json")
    if warns_full or "://" not in line:
        return
    for match in _HOST_RE.finditer(line):
        host = match.group(1)
        if not _host_ok(host):
            note("warn", "network", f"raw host {host}")


def _head(path: Path, size: int = 4) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(size)
    except OSError:
        return b""


def _referenced_paths(root: Path, source: Path, line: str) -> list[Path]:
    """Code files a line names by a quoted relative path, resolved under root."""
    found: list[Path] = []
    if "." not in line or not ('"' in line or "'" in line or "`" in line):
        return found
    for match in _REF_RE.finditer(line):
        ref = match.group(1).removeprefix("file://")
        if "://" in ref or ref.startswith(("/", "-")):
            continue
        for base in (source.parent, root):
            try:
                candidate = (base / ref).resolve()
            except OSError:
                continue
            if _is_under(root, candidate) and candidate.is_file():
                found.append(candidate)
                break
    return found


class _Audit:
    """One walk of a tree. Never executes anything in it."""

    def __init__(self, root: Path, findings: list[Finding]) -> None:
        self.root = root
        self.findings = findings
        self.scanned = 0
        self.seen: set[Path] = set()
        self.refs: list[Path] = []

    def file(self, path: Path, *, referenced: bool = False) -> None:
        """Read one file. `referenced` files come from a skipped directory."""
        try:
            resolved = path.resolve()
        except OSError:
            return
        if resolved in self.seen or not _is_under(self.root, resolved):
            return
        self.seen.add(resolved)
        name = path.name
        suffix = path.suffix.lower()
        rel = _rel(self.root, path)
        magic = _head(path)
        if magic.startswith(_ELF_MAGIC) or suffix in NATIVE_SUFFIXES:
            _add(self.findings, "block", "binary", rel, None, "ships a native binary (cannot be scanned)")
            return
        if suffix in COMPILED_SUFFIXES:
            _add(self.findings, "warn", "binary", rel, None, "ships compiled code (cannot be scanned)")
            return
        if not referenced and _is_test_file(name):
            return
        if suffix in SKIP_SUFFIXES:
            return
        code = suffix in CODE_SUFFIXES or suffix == "" or magic.startswith(b"#!")
        doc = suffix in DOC_SUFFIXES
        if not code and not doc:
            return
        try:
            size = path.stat().st_size
        except OSError:
            return
        if size > MAX_SCAN_FILE_BYTES:
            if code:
                _add(
                    self.findings,
                    "warn",
                    "catalog",
                    rel,
                    None,
                    f"too large to scan ({size // 1024} KiB of code, not read)",
                )
            return
        lines = _text_lines(path)
        if lines is None:
            return
        self.scanned += 1
        per_file = [0, 0]
        as_code = code or not doc
        check_bidi = as_code and suffix not in _BIDI_DATA_SUFFIXES
        bidi_flagged = False
        for lineno, line in enumerate(lines, 1):
            if as_code:
                self.refs.extend(_referenced_paths(self.root, path, line))
            if check_bidi and not bidi_flagged and _BIDI_CONTROL.search(line):
                bidi_flagged = True
                _add(
                    self.findings,
                    "warn",
                    "obfuscation",
                    rel,
                    lineno,
                    "hidden text-direction character (code may not read as it looks)",
                )
            _scan_line(self.findings, rel, lineno, line, code=as_code, per_file=per_file)


def audit_tree(root: Path) -> tuple[list[Finding], int]:
    findings = audit_manifest(root)
    skipped_vendor = False
    root = root.resolve()
    audit = _Audit(root, findings)
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        kept: list[str] = []
        for name in dirnames:
            if name in SKIP_DIRS:
                if name in {".git", "node_modules", "vendor", ".venv", "venv"}:
                    skipped_vendor = True
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            audit.file(current / name)
    # tests/, dist/ and vendor/ are skipped as noise, but not when the plugin
    # loads from them: a file the manifest names, or that scanned code names by
    # a quoted path, is read wherever it sits.
    pending = [*manifest_files(root), *audit.refs]
    audit.refs = []
    pulled = 0
    while pending and pulled < MAX_REFERENCED_FILES:
        path = pending.pop()
        try:
            if path.resolve() in audit.seen:
                continue
            if ".git" in path.resolve().relative_to(root).parts:
                continue
        except (OSError, ValueError):
            continue
        pulled += 1
        audit.file(path, referenced=True)
        pending.extend(audit.refs)
        audit.refs = []
    if skipped_vendor:
        _add(
            findings,
            "warn",
            "catalog",
            "",
            None,
            "skipped vendor/node_modules/.git (not fully scanned)",
        )
    return findings, audit.scanned


def _verdict(findings: list[Finding], *, error: str = "", source: str = "catalog") -> Verdict:
    if error or source == "failed":
        return "block"
    if any(finding.severity == "block" for finding in findings):
        return "block"
    if findings:
        return "warn"
    return "clean"


def _result(
    item: Item,
    findings: list[Finding],
    *,
    scanned_files: int = 0,
    source: str = "catalog",
    error: str = "",
    commit: str = "",
) -> ScanResult:
    # Blocks lead, so the lines a short list shows are the ones that decide.
    findings = sorted(findings, key=lambda finding: finding.severity != "block")
    return ScanResult(
        item_key=item.key,
        item_id=item.id,
        item_name=item.name,
        kind=item.kind,
        repo=(item.repo or item.install_url or ""),
        verdict=_verdict(findings, error=error, source=source),
        findings=findings,
        scanned_files=scanned_files,
        source=source if not error else "failed",
        error=error,
        commit=commit,
    )


def scan_tree(item: Item, root: Path) -> ScanResult:
    """Audit an already-fetched tree. Used by tests and by scan_item."""
    findings = catalog_findings(item)
    extra, scanned = audit_tree(root)
    findings.extend(extra)
    source = "tree"
    if any(finding.category == "catalog" and finding.severity == "block" for finding in findings):
        source = "catalog"
    return _result(item, findings, scanned_files=scanned, source=source)


def _scan_cache_path(item: Item) -> Path:
    from omastore.catalog import cache_dir
    from omastore.models import slugify

    ident = slugify(item.key or item.id or "item") or "item"
    return cache_dir() / "scans" / f"{ident}.json"


def save_scan_cache(item: Item, result: ScanResult) -> None:
    path = _scan_cache_path(item)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = scan_payload(result)
        payload["saved_at"] = time.time()
        path.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        return


def load_scan_cache(item: Item) -> dict | None:
    path = _scan_cache_path(item)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def scan_cache_fresh(
    item: Item,
    *,
    ttl: int = SCAN_CACHE_TTL,
    now: float | None = None,
) -> bool:
    """True when a cache row exists, is within ttl, and still matches this repo."""
    data = load_scan_cache(item)
    if not data:
        return False
    try:
        saved = float(data.get("saved_at") or 0)
    except (TypeError, ValueError):
        return False
    stamp = time.time() if now is None else now
    if saved <= 0 or stamp - saved >= ttl:
        return False
    repo = (item.repo or item.install_url or "").strip().rstrip("/")
    cached = str(data.get("repo") or "").strip().rstrip("/")
    if repo and cached and repo != cached:
        return False
    return True


def cached_scan_summary(item: Item) -> str:
    data = load_scan_cache(item)
    if not data:
        return "scan: not scanned"
    verdict = str(data.get("verdict") or "unknown")
    if not scan_cache_fresh(item):
        return f"scan: stale ({verdict})"
    return f"scan: {verdict}"


def bwrap_available() -> bool:
    return bool(shutil.which("bwrap"))


def sandboxed_audit_tree(root: Path) -> tuple[list[Finding], int]:
    """Static audit with no network and no access to HOME. Never executes the tree.

    Uses bubblewrap when present. Falls back to in-process audit with a warn.
    This is not a runtime sandbox for installed plugins.
    """
    if bwrap_available():
        try:
            return _bwrap_audit(root)
        except (OSError, subprocess.TimeoutExpired, RuntimeError, json.JSONDecodeError, ValueError) as exc:
            raise RuntimeError(f"sandbox scan failed: {exc}") from exc
    findings, scanned = audit_tree(root)
    findings.append(
        Finding(
            "warn",
            "catalog",
            "",
            None,
            "scan ran without bubblewrap (not isolated)",
        )
    )
    return findings, scanned


def _host_root_links() -> list[str]:
    """bwrap arguments that lay out /bin, /lib and /lib64 the way this system has them.

    Arch points /lib64 at usr/lib and Debian at usr/lib64, and the program
    loader is looked up through that link, so a fixed layout only starts
    Python on one of them.
    """
    args: list[str] = []
    for name in ("bin", "sbin", "lib", "lib32", "lib64", "libx32"):
        path = Path("/") / name
        try:
            if path.is_symlink():
                args += ["--symlink", os.readlink(path), str(path)]
            elif path.is_dir():
                args += ["--ro-bind", str(path), str(path)]
        except OSError:
            continue
    return args


def _interpreter_args(python: str) -> list[str]:
    """bwrap arguments for a Python that does not live under /usr (mise, pyenv, uv).

    Only the interpreter's own install directory is shown, read-only. One that
    would take HOME with it is left out, and the scan then fails closed.
    """
    prefix = Path(python).parent.parent
    try:
        prefix.relative_to("/usr")
        return []
    except ValueError:
        pass
    home = Path.home().resolve()
    if prefix == Path("/") or prefix == home or prefix in home.parents:
        return []
    if not (prefix / "lib").is_dir():
        return []
    return ["--ro-bind", str(prefix), str(prefix), "--setenv", "LD_LIBRARY_PATH", str(prefix / "lib")]


def _bwrap_audit(root: Path) -> tuple[list[Finding], int]:
    root = root.resolve()
    pkg_parent = Path(__file__).resolve().parent.parent
    python = str(Path(sys.base_prefix) / "bin" / "python3")
    if not Path(python).is_file():
        python = sys.executable
    python = str(Path(python).resolve())
    cmd = [
        "bwrap",
        "--ro-bind",
        "/usr",
        "/usr",
        *_host_root_links(),
        "--ro-bind-try",
        "/etc/ld.so.cache",
        "/etc/ld.so.cache",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        # -try: a kernel that refuses a new user namespace still gets the rest.
        "--unshare-user-try",
        "--unshare-net",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup-try",
        "--cap-drop",
        "ALL",
        # No controlling terminal to type into, and gone if omastore goes.
        "--new-session",
        "--die-with-parent",
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/bin:/bin",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "PYTHONPATH",
        str(pkg_parent),
        "--setenv",
        "PYTHONNOUSERSITE",
        "1",
        "--setenv",
        "PYTHONDONTWRITEBYTECODE",
        "1",
        *_interpreter_args(python),
        "--ro-bind",
        str(pkg_parent),
        str(pkg_parent),
        "--ro-bind",
        str(root),
        str(root),
        "--chdir",
        "/tmp",
        "--",
        python,
        "-m",
        "omastore.scan",
        "--worker",
        str(root),
    ]
    completed = subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=SANDBOX_TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "bwrap failed").strip()
        raise RuntimeError(detail[:500])
    payload = json.loads(completed.stdout or "{}")
    if not isinstance(payload, dict):
        raise ValueError("sandbox returned a non-object")
    findings = _findings_from_payload(payload)
    try:
        scanned = int(payload.get("scanned_files") or 0)
    except (TypeError, ValueError):
        scanned = 0
    return findings, scanned


def _findings_from_payload(payload: dict) -> list[Finding]:
    rows = payload.get("findings") or []
    findings: list[Finding] = []
    if not isinstance(rows, list):
        return findings
    for row in rows:
        if not isinstance(row, dict):
            continue
        severity = row.get("severity")
        if severity not in {"block", "warn"}:
            continue
        line = row.get("line")
        findings.append(
            Finding(
                severity,
                str(row.get("category") or "catalog"),
                str(row.get("path") or ""),
                int(line) if isinstance(line, int) else None,
                str(row.get("why") or ""),
                str(row.get("snippet") or ""),
            )
        )
    return findings


def worker_audit(root: str) -> dict:
    """Called inside bubblewrap. Only walks the given tree."""
    findings, scanned = audit_tree(Path(root))
    return {
        "scanned_files": scanned,
        "findings": [
            {
                "severity": finding.severity,
                "category": finding.category,
                "path": finding.path,
                "line": finding.line,
                "why": finding.why,
                "snippet": finding.snippet,
            }
            for finding in findings
        ],
        "note": "static audit in bubblewrap; plugin code was not executed",
    }


def scan_item(item: Item, *, tree: Path | None = None) -> ScanResult:
    """Catalog checks, then fetch-without-running, then static audit. Fail closed."""
    findings = catalog_findings(item)
    blocked_url = any(
        finding.category == "catalog" and finding.severity == "block" for finding in findings
    )
    if tree is not None:
        extra, scanned = audit_tree(tree)
        findings.extend(extra)
        return _result(item, findings, scanned_files=scanned, source="tree")
    if blocked_url:
        result = _result(item, findings, source="catalog")
        save_scan_cache(item, result)
        return result
    url = (item.install_url or item.repo or "").strip()
    try:
        with fetched_copy(url) as tree:
            extra, scanned = sandboxed_audit_tree(tree.root)
            findings.extend(extra)
            result = _result(
                item,
                findings,
                scanned_files=scanned,
                source=tree.source,
                commit=tree.commit,
            )
            save_scan_cache(item, result)
            return result
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as exc:
        why = str(exc).strip() or exc.__class__.__name__
        findings.append(
            Finding("block", "fetch", "", None, f"scan failed: {why}")
        )
        result = _result(item, findings, source="failed", error=why)
        save_scan_cache(item, result)
        return result


def scan_items(items: list[Item]) -> list[ScanResult]:
    """Scan each item. Always scans all members so a pack cannot skip a later one."""
    return [scan_item(item) for item in items]


def first_issue(results: list[ScanResult], *, accept_scan_risks: bool = False) -> ScanResult | None:
    """First scan that refuses install. Warn is not a refuse."""
    failed = next((row for row in results if row.source == "failed" or row.error), None)
    if failed is not None:
        return failed
    return next((row for row in results if not row.allows_install(accept_scan_risks)), None)


def anyway_prompt(result: ScanResult, item: Item, *, extra: str = "") -> str:
    lines = [
        "Install anyway despite scan findings?",
        f"{item.key}",
    ]
    if item.repo or item.install_url:
        lines.append(str(item.repo or item.install_url))
    lines.append("")
    lines.append("This is not a sandbox. The scan is not proof of safety.")
    if extra:
        lines.append(extra)
    lines.append("")
    lines.append(result.format_findings())
    return "\n".join(lines)


def findings_prompt(result: ScanResult, item: Item, *, extra: str = "", allow_anyway: bool = True) -> str:
    lines = [
        f"scan {result.verdict}  {item.key}",
    ]
    if item.repo or item.install_url:
        lines.append(str(item.repo or item.install_url))
    if extra:
        lines.append(extra)
    if result.error:
        lines.append(f"error: {result.error}")
    lines.append("")
    lines.append(result.format_findings())
    lines.append("")
    lines.append("Not a sandbox. Not proof of safety. HANCORE verified is a signal, not a skip.")
    lines.append("")
    if allow_anyway:
        lines.append("[n] abort (default)   [r] report   [i] install anyway")
    else:
        lines.append("[n] abort (default)   [r] report")
        lines.append("Scan failed; install is refused (fail closed).")
    return "\n".join(lines)


def report_title(item: Item, result: ScanResult) -> str:
    name = (item.id or item.name or "plugin").strip()
    return f"omastore scan: {name} ({result.verdict})"


def report_body(item: Item, result: ScanResult) -> str:
    lines = [
        f"**Plugin:** `{item.key}` — {item.name}",
        f"**Repo:** {item.repo or item.install_url or '(none)'}",
        f"**Catalog verification:** {item.verification_label or item.verification or '(none)'}",
        f"**omastore:** {__version__}",
        "",
        "Pre-install static scan (no execute). This is **not** proof of malice; "
        "patterns false-positive. I am not auto-filing this.",
        "",
        f"**Verdict:** `{result.verdict}`  **Source:** `{result.source}`",
    ]
    if result.error:
        lines.append(f"**Error:** {result.error}")
    lines.append("")
    lines.append("### Findings")
    lines.append("")
    if not result.findings:
        lines.append("(none)")
    for finding in result.findings[:MAX_FINDINGS]:
        loc = finding.path or "catalog"
        if finding.line:
            loc = f"{loc}:{finding.line}"
        lines.append(f"- **{finding.severity}** `{finding.category}` `{loc}` — {finding.why}")
        if finding.snippet:
            lines.append(f"  `{finding.snippet}`")
    lines.append("")
    lines.append("Filed from omastore. Do not treat this as a sandbox report.")
    text = "\n".join(lines)
    # Never leak local temp paths.
    text = re.sub(r"/tmp/omastore-scan-[^\s]+", "<scan-tmp>", text)
    text = re.sub(r"/home/[^/\s]+", "~", text)
    return text


def _issue_url(base: str, title: str, body: str) -> str:
    # GitHub caps query strings; keep the draft usable.
    max_body = 5500
    if len(body) > max_body:
        body = body[: max_body - 20] + "\n\n…truncated"
    return (
        f"{base}?title={quote(title, safe='')}&body={quote(body, safe='')}"
    )


def report_urls(item: Item, result: ScanResult) -> dict[str, str]:
    """Prefill GitHub issue drafts. Never POST."""
    title = report_title(item, result)
    body = report_body(item, result)
    if item.kind == "theme":
        catalog = _issue_url(LIMEHAWK_ISSUES_NEW, title, body)
        advisory = ""
    else:
        catalog = _issue_url(HANCORE_ISSUES_NEW, title, body)
        advisory = HANCORE_ADVISORY_NEW
    plugin = ""
    issues = plugin_issues_url(item.repo or item.install_url or "")
    if issues:
        plugin = _issue_url(issues, title, body)
    return {
        "catalog_issue": catalog,
        "plugin_issue": plugin,
        "advisory": advisory,
        "title": title,
        "body": body,
    }


def copy_text(text: str) -> bool:
    payload = text.encode("utf-8")
    commands = (
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
    )
    for cmd in commands:
        try:
            completed = subprocess.run(
                cmd,
                input=payload,
                check=False,
                capture_output=True,
                timeout=5,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            continue
        if completed.returncode == 0:
            return True
    return False


def open_report(item: Item, result: ScanResult, *, opener=None) -> dict:
    """Open a prefilled GitHub issue draft. Clipboard fallback. Never POST."""
    from omastore.links import open_url

    urls = report_urls(item, result)
    primary = urls["catalog_issue"]
    opened = open_url(primary, opener=opener)
    copied = False
    if not opened["ok"]:
        copied = copy_text(urls["body"])
    message = opened["message"]
    if copied and not opened["ok"]:
        message = f"copied report draft; open {primary}"
    elif urls.get("plugin_issue"):
        message = f"{opened['message']}; plugin issues: {urls['plugin_issue']}"
    return {
        "ok": bool(opened["ok"] or copied),
        "url": primary,
        "plugin_issue": urls.get("plugin_issue") or "",
        "advisory": urls.get("advisory") or "",
        "copied": copied,
        "message": message,
    }


def scan_payload(result: ScanResult) -> dict:
    return {
        "verdict": result.verdict,
        "allows_install": result.allows_install(False),
        "source": result.source,
        "error": result.error,
        "item": result.item_key,
        "repo": result.repo,
        "commit": result.commit,
        "scanned_files": result.scanned_files,
        "findings": [
            {
                "severity": finding.severity,
                "category": finding.category,
                "path": finding.path,
                "line": finding.line,
                "why": finding.why,
            }
            for finding in result.findings
        ],
        "note": (
            "Static scan is not proof of safety. Plugins run unsandboxed after install. "
            "HANCORE verified is a signal, not a skip. Fetch/parse failure cannot be overridden."
        ),
    }


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--worker":
        sys.stdout.write(json.dumps(worker_audit(sys.argv[2])))
    else:
        raise SystemExit("usage: python -m omastore.scan --worker ROOT")
