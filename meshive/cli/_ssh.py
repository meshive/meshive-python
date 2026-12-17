"""SSH with the account's own key: `meshive ssh` (runs ssh when key access is ready) and `meshive ssh-config` (writes
Host blocks for a pod into ~/.ssh/meshive_config). Standard library only.

Nothing the server sends goes into an ssh command line or an SSH config as it is. host, port, handle and alias are
checked against strict patterns first, and the command and blocks are built here from those four values: a value
with a space, a newline or a leading `-` could otherwise add ssh options, or a ProxyCommand that runs on this computer.

~/.ssh/meshive_config belongs to this tool: one section per pod, replaced when `ssh-config` runs again for that pod.
~/.ssh/config only gets one line, `Include meshive_config`, at the top (an Include further down could land inside a
Host or Match block and only apply there), and only when no such top-level Include is there yet. Its other bytes
are kept as they are.
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..models import SshConnection

_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\Z")
_HANDLE = re.compile(r"p-[0-9a-f]{16}\Z")
_ALIAS = re.compile(r"meshive-[A-Za-z0-9_-]{1,40}\Z")

CONFIG_NAME = "meshive_config"
INCLUDE_LINE = f"Include {CONFIG_NAME}"
_KEYWORD = re.compile(r"[ \t]*([A-Za-z]+)(?:[ \t]*=[ \t]*|[ \t]+)(.*)")
_INCLUDE_NAMES = (CONFIG_NAME, f"~/.ssh/{CONFIG_NAME}")
_HEADER = ("# Written by `meshive ssh-config`. Each pod has its own section, which the command replaces when it runs\n"
           "# again for that pod. Lines outside the sections are kept.\n")
_BEGIN = "# BEGIN meshive pod "
_END = "# END meshive pod "
_UTF8_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class Target:
    """The checked values of an SshConnection."""

    host: str
    port: int
    handle: str
    alias: str


def check(connection: SshConnection) -> Target:
    """The connection's host, port, handle and alias, or ValueError when one doesn't look like what the server
    sends (it is then used nowhere)."""
    host, port, handle, alias = connection.host, connection.port, connection.handle, connection.alias
    if not isinstance(host, str) or not _HOST.match(host) or ".." in host:
        raise ValueError("unexpected host")
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise ValueError("unexpected port")
    if not isinstance(handle, str) or not _HANDLE.match(handle):
        raise ValueError("unexpected user name")
    if not isinstance(alias, str) or not _ALIAS.match(alias):
        raise ValueError("unexpected alias")
    return Target(host=host, port=port, handle=handle, alias=alias)


# --- Finding and running ssh ---------------------------------------------------------------------------------------

def _runnable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def find_ssh(*, platform: str | None = None, environ: Mapping[str, str] | None = None,
             exists: Callable[[str], bool] = _runnable) -> str | None:
    """The OpenSSH client: `ssh` in a PATH directory, and on Windows the one that ships with Windows when PATH has
    none. Only absolute PATH directories are searched. The current directory is never one of them, though Windows
    would look there first, and neither is a relative PATH entry: a file called ssh in the folder you are working
    in (one you downloaded, say) is not run. On Windows only `ssh.exe` counts, not a script such as `ssh.cmd`."""
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    windows = platform == "win32"
    paths = ntpath if windows else posixpath
    name = "ssh.exe" if windows else "ssh"
    search = environ.get("PATH")
    if search is None and not windows:
        search = os.defpath             # as for shutil.which; Windows' default ('.;C:\\bin') starts with the cwd
    for folder in (search or "").split(";" if windows else ":"):
        if windows:
            folder = folder.strip().strip('"')
        if folder and paths.isabs(folder):
            candidate = paths.join(folder, name)
            if exists(candidate):
                return candidate
    if windows:
        root = environ.get("SystemRoot") or environ.get("SYSTEMROOT") or r"C:\Windows"
        candidate = root.rstrip("\\/") + r"\System32\OpenSSH\ssh.exe"
        if exists(candidate):
            return candidate
    return None


NO_SSH = ("No OpenSSH client (ssh) was found. On Windows, add it under Settings > System > Optional features > "
          "OpenSSH Client; on Linux, install the openssh-client package.")


def ssh_argv(ssh: str, target: Target, command: Sequence[str]) -> list[str]:
    """ssh -p PORT HANDLE@HOST [-- COMMAND...]. The `--` keeps a command word that starts with `-` from being read
    as an ssh option (ssh reads options after the destination too)."""
    argv = [ssh, "-p", str(target.port), f"{target.handle}@{target.host}"]
    if command:
        argv += ["--", *command]
    return argv


def run(argv: list[str], *, platform: str | None = None) -> int:
    """Runs ssh in place of this process and returns its exit code. On Windows, os.exec* starts a separate process and
    returns at once (the exit code is lost), so ssh runs as a child there and this process waits for it; Ctrl+C
    reaches ssh, and the wait goes on until ssh itself ends."""
    platform = sys.platform if platform is None else platform
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    if platform != "win32":
        os.execv(argv[0], argv)
    process = subprocess.Popen(argv)
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            continue


# --- ~/.ssh/meshive_config -----------------------------------------------------------------------------------------

def proxy_ssh(*, platform: str | None = None, found: str | None = None) -> str:
    """The ssh that the inner block's ProxyCommand runs. `ssh` from PATH, except on Windows, where the full path of the
    ssh found here is written (in double quotes; Windows OpenSSH and Git's ssh both run it that way) so that the block
    still works when an editor starts ssh with a different PATH. A path with a character that would need escaping in
    an SSH config falls back to `ssh`."""
    platform = sys.platform if platform is None else platform
    if platform != "win32" or not found:
        return "ssh"
    if any(ch in found for ch in '"%\r\n\t') or not found.lower().endswith(".exe") or not ntpath.isabs(found):
        return "ssh"
    return f'"{found}"'


def render_section(target: Target, alias: str, proxy: str) -> str:
    """One pod's section: the pod itself (`alias`) and the server inside it (`alias-vscode`, for VS Code Remote-SSH
    and port forwarding). The inner server makes a new host key for every connection, so it isn't checked or kept."""
    return (f"{_BEGIN}{target.handle}\n"
            f"Host {alias}\n"
            f"    HostName {target.host}\n"
            f"    Port {target.port}\n"
            f"    User {target.handle}\n"
            f"Host {alias}-vscode\n"
            f"    ProxyCommand {proxy} -T {alias} meshive-sshd\n"
            f"    StrictHostKeyChecking no\n"
            f"    UserKnownHostsFile /dev/null\n"
            f"    ServerAliveInterval 30\n"
            f"{_END}{target.handle}\n")


def _sections(text: str) -> tuple[list[str], dict[str, str], dict[str, str], dict[str, list[str]]]:
    """Splits meshive_config into the lines before the first section, each section's text by handle, each section's
    alias by handle, and the lines after each section up to the next one (they belong to that section's last Host
    block, so they stay right after it). ValueError when a section isn't closed: the file is then left alone."""
    leading: list[str] = []
    sections: dict[str, str] = {}
    aliases: dict[str, str] = {}
    after: dict[str, list[str]] = {}
    outside = leading
    current: str | None = None
    body: list[str] = []
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        if current is None:
            if stripped.startswith(_BEGIN):
                current = stripped[len(_BEGIN):].strip()
                body = [line]
            elif line not in _HEADER.splitlines(keepends=True):
                outside.append(line)
            continue
        body.append(line)
        if stripped == f"{_END}{current}":
            sections[current] = _joined(body)
            outside = after.setdefault(current, [])
            current = None
        elif stripped.startswith("Host ") and current not in aliases:
            aliases[current] = stripped[5:].strip()
    if current is not None:
        raise ValueError(f"{CONFIG_NAME} has a section that isn't closed ({_BEGIN}{current})")
    return leading, sections, aliases, after


def _joined(lines: list[str]) -> str:
    text = "".join(lines)
    return text + "\n" if text and not text.endswith("\n") else text


def update_config_text(existing: str, target: Target, proxy: str) -> tuple[str, str]:
    """The new meshive_config text with this pod's section added or replaced, and the alias it got: the server's
    alias, or `meshive-<16 hex>` when another pod's section uses that alias already."""
    leading, sections, aliases, after = _sections(existing)
    taken = {alias for handle, alias in aliases.items() if handle != target.handle}
    alias = target.alias
    if alias in taken or f"{alias}-vscode" in taken:
        alias = "meshive-" + target.handle[2:]
        if alias in taken:
            raise ValueError(f"{CONFIG_NAME} uses the Host name {alias} for another pod already")
    sections[target.handle] = render_section(target, alias, proxy)
    return (_HEADER + _joined(leading)
            + "".join(sections[h] + _joined(after.get(h, [])) for h in sections)), alias


def has_include(config: bytes) -> bool:
    """Whether ~/.ssh/config already includes ~/.ssh/meshive_config where it applies to every host: an Include before
    the first Host or Match line naming `meshive_config` or `~/.ssh/meshive_config`. An Include inside a Host or Match
    block only applies there, and another path is another file, so neither counts. When unsure this says no, and the
    line is added: a second Include of the same file changes nothing."""
    if config.startswith(_UTF8_BOM):
        config = config[len(_UTF8_BOM):]
    for raw in config.decode("utf-8", errors="replace").splitlines():
        match = _KEYWORD.match(raw)
        if not match:
            continue
        keyword = match.group(1).lower()
        if keyword in ("host", "match"):
            return False
        if keyword == "include":
            try:
                files = shlex.split(match.group(2))
            except ValueError:
                continue
            if any(name in _INCLUDE_NAMES for name in files):
                return True
    return False


def with_include(config: bytes) -> bytes:
    """~/.ssh/config with `Include meshive_config` as its first line, after a byte order mark if there is one. The
    line ending follows the file's own (CRLF when its first line ends so)."""
    bom = _UTF8_BOM if config.startswith(_UTF8_BOM) else b""
    rest = config[len(bom):]
    first_end = rest.find(b"\n")
    newline = b"\r\n" if first_end > 0 and rest[first_end - 1:first_end] == b"\r" else b"\n"
    return bom + INCLUDE_LINE.encode() + newline + rest


def atomic_write(path: Path, data: bytes, mode: int) -> None:
    """Writes `data` to a new file next to `path` and moves it over `path`, so a reader sees the old file or the new
    one, never half of one. `mode` is applied where file modes exist (not on Windows, where the file gets the folder's
    permissions, as one saved by an editor would)."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclass
class ConfigPlan:
    """What `meshive ssh-config` will change: the two files, and whether ~/.ssh/config needs the Include line."""

    ssh_dir: Path
    config_path: Path
    managed_path: Path
    needs_include: bool
    config_is_link: bool


def plan_config(home: Path) -> ConfigPlan:
    ssh_dir = home / ".ssh"
    config_path = ssh_dir / "config"
    is_link = config_path.is_symlink()
    needs = True
    if config_path.exists():
        needs = not has_include(config_path.read_bytes())
    return ConfigPlan(ssh_dir=ssh_dir, config_path=config_path, managed_path=ssh_dir / CONFIG_NAME,
                      needs_include=needs, config_is_link=is_link)


def write_config(plan: ConfigPlan, target: Target, proxy: str, *, add_include: bool) -> str:
    """Writes this pod's section into meshive_config and, when asked and needed, the Include line into ~/.ssh/config
    (never into a symbolic link: that file belongs to whatever manages the link). Returns the Host name used."""
    if not plan.ssh_dir.exists():
        plan.ssh_dir.mkdir(mode=0o700, parents=True)
    managed = plan.managed_path
    if managed.is_symlink():
        raise ValueError(f"{managed} is a symbolic link; remove it or point the link elsewhere first")
    existing = managed.read_text(encoding="utf-8") if managed.exists() else ""
    text, alias = update_config_text(existing, target, proxy)
    atomic_write(managed, text.encode("utf-8"), 0o600)
    if add_include and plan.needs_include and not plan.config_is_link:
        if plan.config_path.exists():
            current = plan.config_path.read_bytes()
            mode = plan.config_path.stat().st_mode & 0o777
        else:
            current, mode = b"", 0o600
        atomic_write(plan.config_path, with_include(current), mode)
    return alias
