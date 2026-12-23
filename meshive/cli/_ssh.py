"""SSH with the account's own key: `meshive ssh` (runs ssh when key access is ready), `meshive cp` (copies files with
scp, or sftp when scp is too old) and `meshive ssh-config` (writes Host blocks for a pod into ~/.ssh/meshive_config).
Standard library only.

Nothing the server sends goes into an ssh command line or an SSH config as it is. host, port, handle and alias are
checked against strict patterns first, and the command and blocks are built here from those four values: a value
with a space, a newline or a leading `-` could otherwise add ssh options, or a ProxyCommand that runs on this computer.

~/.ssh/meshive_config belongs to this tool: one section per pod, replaced when `ssh-config` runs again for that pod.
~/.ssh/config only gets one line, `Include meshive_config`, at the top (an Include further down could land inside a
Host or Match block and only apply there), and only when no such top-level Include is there yet. Its other bytes
are kept as they are.

Host keys: the server reports the public host keys of the SSH server a pod is reached through. They go into
~/.ssh/meshive_known_hosts (one `[host]:port <type> <base64>` line per key, replaced when the server reports other
keys for that host), and ssh, scp and sftp get `UserKnownHostsFile=<that file>`, `StrictHostKeyChecking=yes` and
`CheckHostIP=no`: they trust exactly those keys, so there is no "authenticity of host can't be established" question
(which an agent without a terminal can't answer), and the first connection is checked as well. ~/.ssh/known_hosts is
not read or changed for these hosts. When the server reports no host keys (an older server), nothing of this is
used and ssh asks as before.
"""
from __future__ import annotations

import base64
import binascii
import errno
import ntpath
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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


def find_program(name: str, *, platform: str | None = None, environ: Mapping[str, str] | None = None,
                 exists: Callable[[str], bool] = _runnable) -> str | None:
    """An OpenSSH program (`ssh`, `scp`, `sftp`): `name` in a PATH directory, and on Windows the one that ships with
    Windows when PATH has none. Only absolute PATH directories are searched. The current directory is never one of
    them, though Windows would look there first, and neither is a relative PATH entry: a file called ssh in the folder
    you are working in (one you downloaded, say) is not run. On Windows only `<name>.exe` counts, not a script such as
    `ssh.cmd`."""
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    windows = platform == "win32"
    paths = ntpath if windows else posixpath
    program = f"{name}.exe" if windows else name
    search = environ.get("PATH")
    if search is None and not windows:
        search = os.defpath             # as for shutil.which; Windows' default ('.;C:\\bin') starts with the cwd
    for folder in (search or "").split(";" if windows else ":"):
        if windows:
            folder = folder.strip().strip('"')
        if folder and paths.isabs(folder):
            candidate = paths.join(folder, program)
            if exists(candidate):
                return candidate
    if windows:
        root = environ.get("SystemRoot") or environ.get("SYSTEMROOT") or r"C:\Windows"
        candidate = root.rstrip("\\/") + "\\System32\\OpenSSH\\" + program
        if exists(candidate):
            return candidate
    return None


def find_ssh(*, platform: str | None = None, environ: Mapping[str, str] | None = None,
             exists: Callable[[str], bool] = _runnable) -> str | None:
    """The OpenSSH client `ssh` (see find_program)."""
    return find_program("ssh", platform=platform, environ=environ, exists=exists)


NO_SSH = ("No OpenSSH client (ssh) was found. On Windows, add it under Settings > System > Optional features > "
          "OpenSSH Client; on Linux, install the openssh-client package.")


def ssh_argv(ssh: str, target: Target, command: Sequence[str], options: Sequence[str] = ()) -> list[str]:
    """ssh [OPTIONS] -p PORT HANDLE@HOST [-- COMMAND...]. The `--` keeps a command word that starts with `-` from being
    read as an ssh option (ssh reads options after the destination too). `options` are the host key options of
    trust_host_keys."""
    argv = [ssh, *options, "-p", str(target.port), f"{target.handle}@{target.host}"]
    if command:
        if any(len(word) > _LONGEST_WORD for word in command):
            command = " ".join(command).split(" ")          # ssh puts the words together with spaces again
        argv += ["--", *command]
    return argv


# Git for Windows' programs cut a longer word (at 8,186 characters) without a message.
_LONGEST_WORD = 8000


def _on_posix_layer(program: str) -> bool:
    """Whether a Windows program is one of Git for Windows', MSYS2's or Cygwin's, which read a command line their way."""
    folder = os.path.dirname(program)
    return any(os.path.isfile(os.path.join(folder, layer)) for layer in ("msys-2.0.dll", "cygwin1.dll"))


def _command_line(argv: Sequence[str], sources: Sequence[str] = ()) -> str:
    """argv as a Windows command line that hands every word to the program as it is. Git for Windows' ssh and scp expand
    `*.log`, `a{1,2}`, `~` and `@file` in a word without quotes with what is on this computer, also in a command meant
    for the pod; in quotes, a `\\` escapes the next `\\` or `"`. A `*` or `?` in one of `sources`, the local files to
    copy, is left to the program: Windows' shells don't expand it."""
    def quoted(text: str) -> str:
        return '"' + re.sub(r'(["\\])', r"\\\1", text) + '"'

    program, *words = argv
    line = [subprocess.list2cmdline([program])]
    posix_layer = _on_posix_layer(program)
    for word in words:
        if not posix_layer:
            line.append(subprocess.list2cmdline([word]))
        elif word in sources and re.search("[*?]", word):
            line.append(re.sub(r"[^*?]+", lambda part: quoted(part[0]), word.replace("\\", "/")))
        elif len(word) <= _LONGEST_WORD:
            line.append(quoted(word))
        else:
            raise ValueError(_TOO_LONG)
    text = " ".join(line)
    if len(text) > 32_000:                  # Windows takes 32,767 characters
        raise ValueError(_TOO_LONG)
    return text


_TOO_LONG = ("this is longer than a Windows command line can be. Give a long script on standard input "
             "(`meshive ssh ... -- bash -s < script.sh`), and copy many files as their folder (`meshive cp -r`)")


def _start(argv: Sequence[str], sources: Sequence[str] = (), **options: Any) -> subprocess.Popen:
    """The program as a child of this process."""
    return subprocess.Popen(_command_line(argv, sources) if sys.platform == "win32" else argv, **options)


def run(argv: list[str], *, sources: Sequence[str] = (), platform: str | None = None) -> int:
    """Runs ssh in place of this process and returns its exit code. On Windows, os.exec* starts a separate process and
    returns at once (the exit code is lost), so ssh runs as a child there and this process waits for it; Ctrl+C
    reaches ssh, and the wait goes on until ssh itself ends. `sources` are the local files in a copy command."""
    platform = sys.platform if platform is None else platform
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    if platform != "win32":
        os.execv(argv[0], argv)
    process = _start(argv, sources)
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            continue


# --- Copying files: `meshive cp` ---------------------------------------------------------------------------------

NO_SCP = ("No OpenSSH scp was found. On Windows, add it under Settings > System > Optional features > OpenSSH Client; "
          "on Linux, install the openssh-client package.")


@dataclass(frozen=True)
class PodPath:
    """A `[WORKSPACE/]POD:PATH` argument of `meshive cp`. workspace is None for the Personal space; path "" is the
    login folder of the pod's user."""

    workspace: str | None
    pod: str
    path: str


_DRIVE = re.compile(r"[A-Za-z]:")


def parse_location(arg: str, *, platform: str | None = None) -> PodPath | None:
    r"""The pod side of a `meshive cp` argument, or None for a path on this computer.

    `[WORKSPACE/]POD:PATH` is a pod: the part before the first `:` holds at most one `/`. A path that starts with `/`,
    `.`, `~` or `\`, one with a `\` or a second `/` before its first `:`, and on Windows a drive (`C:...`), are local.
    A local file whose name has a `:` is written `./name:with:colons`. ValueError for an empty WORKSPACE or POD."""
    platform = sys.platform if platform is None else platform
    colon = arg.find(":")
    if colon < 0 or arg[:1] in ("/", ".", "~", "\\"):
        return None
    if platform == "win32" and _DRIVE.match(arg):
        return None
    before, path = arg[:colon], arg[colon + 1:]
    if "\\" in before or before.count("/") > 1:
        return None
    workspace, slash, pod = before.rpartition("/")
    if not pod or (slash and not workspace):
        raise ValueError(f"{arg!r}: write the pod side as POD:PATH or WORKSPACE/POD:PATH")
    return PodPath(workspace=workspace or None, pod=pod, path=path)


_OPENSSH_VERSION = re.compile(r"OpenSSH_(?:for_Windows_)?(\d+)\.(\d+)")


def sibling(program: str, name: str) -> str:
    """The OpenSSH program `name` in the same folder as `program` (scp and ssh come from the same package)."""
    paths = ntpath if "\\" in program else posixpath
    folder, base = paths.split(program)
    return paths.join(folder, name + (".exe" if base.lower().endswith(".exe") else ""))


def openssh_version(ssh: str, *, run_: Callable[..., subprocess.CompletedProcess] = subprocess.run
                    ) -> tuple[int, int] | None:
    """(major, minor) from `ssh -V`, or None when it can't be read."""
    try:
        result = run_([ssh, "-V"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    match = _OPENSSH_VERSION.search(f"{result.stderr or ''}{result.stdout or ''}")
    return (int(match.group(1)), int(match.group(2))) if match else None


def copy_method(version: tuple[int, int] | None) -> str:
    """How to copy with this OpenSSH. "scp": scp 9.0 and newer copies over the SFTP protocol, which needs nothing in
    the pod's image. "scp-s": 8.7 to 8.9 do that with -s. "sftp": older scp runs an `scp` program inside the pod,
    which many images don't have, so sftp is used instead (Windows 10 ships OpenSSH 8.1). An unreadable version is
    taken as a current one."""
    if version is None or version >= (9, 0):
        return "scp"
    if version >= (8, 7):
        return "scp-s"
    return "sftp"


def local_path(text: str, *, platform: str | None = None) -> str:
    """`~` and `~/...` as the home folder, which a POSIX shell does before the program sees it. Command Prompt and
    PowerShell don't, and scp takes the `~` for a name. Any other name that starts with a `~` stays as it is."""
    platform = sys.platform if platform is None else platform
    starts = ("~/", "~\\") if platform == "win32" else ("~/",)
    return os.path.expanduser(text) if text == "~" or text.startswith(starts) else text


def in_git_bash(*, platform: str | None = None) -> bool:
    """Whether Git Bash (or another MSYS2 shell) on Windows started this program."""
    return (sys.platform if platform is None else platform) == "win32" and bool(os.environ.get("MSYSTEM"))


_CHANGED_PATH = re.compile(r"(?:\A|[=:;,])[A-Za-z]:[/\\]")


def changed_by_git_bash(words: Sequence[str], *, platform: str | None = None) -> str | None:
    """The first of the words for the pod in which Git Bash replaced a path: it hands `/workspace` to a Windows program
    as `C:/Program Files/Git/workspace`, unless MSYS_NO_PATHCONV is set."""
    if not in_git_bash(platform=platform) or os.environ.get("MSYS_NO_PATHCONV"):
        return None
    return next((word for word in words if _CHANGED_PATH.search(word)), None)


def _local_arg(path: str, platform: str) -> str:
    """A local path for scp, which reads `name:rest` as a remote path unless a `/` comes before the `:` (or, on
    Windows, it is a drive)."""
    drive = platform == "win32" and _DRIVE.match(path)
    if ":" in path and not path.startswith(("/", ".", "~", "\\")) and not drive:
        return "./" + path
    return path


def scp_argv(scp: str, target: Target, local: Sequence[str], remote: Sequence[str], *, upload: bool,
             recursive: bool, method: str, platform: str | None = None, options: Sequence[str] = ()) -> list[str]:
    """scp [-s] [-r] [OPTIONS] -P PORT -- SOURCES... DESTINATION, with each pod path written HANDLE@HOST:PATH.
    Uploading, `local` are the sources and `remote` holds the one destination; downloading, the other way round. The
    `--` keeps a path that starts with `-` from being read as an option. `options` are the host key options of
    trust_host_keys (scp passes them to ssh)."""
    platform = sys.platform if platform is None else platform
    argv = [scp]
    if method == "scp-s":
        argv.append("-s")
    if recursive:
        argv.append("-r")
    argv += [*options, "-P", str(target.port), "--"]
    pod = [f"{target.handle}@{target.host}:{path}" for path in remote]
    locals_ = [_local_arg(path, platform) for path in local]
    if platform == "win32" and not _on_posix_layer(scp):        # Windows' own scp reads `photo[1].png` as `photo1.png`
        locals_ = [path.replace("[", "[[]") if os.path.lexists(path) else path for path in locals_]
    return argv + (locals_ + pod if upload else pod + locals_)


def sftp_argv(sftp: str, target: Target, options: Sequence[str] = ()) -> list[str]:
    """sftp reading its commands from standard input. -b turns off ssh's questions, including the one that trusts a
    host the first time and the one for a key's passphrase; ssh keeps the first value it gets for an option, and sftp
    adds its own after the options it was given, so BatchMode=no in front keeps them. `options` are the host key
    options of trust_host_keys; with them there is no question about the host."""
    return [sftp, "-o", "BatchMode=no", *options, "-P", str(target.port), "-b", "-", "--",
            f"{target.handle}@{target.host}"]


def _sftp_word(path: str, *, local: bool, platform: str) -> str:
    r"""One path in an sftp command, in double quotes. Glob characters in quotes are taken literally, so a pod path
    (or, on Windows, whose shell doesn't expand them, a local path) with `*`, `?` or `[` is refused here rather than
    failing as "not found". sftp reads a
    `\` in quotes as an escape, so Windows paths get `/`, and a path with `"`, `\` or a control character on the
    pod side is refused. A path that starts with `-` gets `./` so that it isn't read as an option."""
    if local and platform == "win32":
        path = path.replace("\\", "/")
    if not local and (path == "~" or path.startswith("~/")):
        path = path[2:].lstrip("/")         # sftp starts in the home folder and takes the `~` for a name
    if any(ch in path for ch in '"\\') or any(ord(ch) < 32 for ch in path):
        raise ValueError(f"{path!r} can't be passed to sftp; update OpenSSH to 9.0 or newer to copy it with scp")
    # The shell has already expanded local wildcards except on Windows, so a local `*` elsewhere is a real name.
    if any(ch in path for ch in "*?[") and (not local or platform == "win32"):
        raise ValueError(f"{path!r} has a wildcard, which this OpenSSH can't expand over sftp; name the files, "
                         "or update OpenSSH to 9.0 or newer to copy with scp")
    if path.startswith("-"):
        path = "./" + path
    return f'"{path or "."}"'


def sftp_batch(local: Sequence[str], remote: Sequence[str], *, upload: bool, recursive: bool, progress: bool,
               platform: str | None = None) -> str:
    """The sftp commands for the copy: one `put` per local source, or one `get` per pod source. sftp stops at the
    first command that fails. Several sources need a folder to go into: sftp would take the name of a missing one for
    each file's, and the last file would replace the others."""
    platform = sys.platform if platform is None else platform
    flag = " -r" if recursive else ""
    lines = ["progress"] if progress else []     # -b turns the progress meter off; this turns it back on
    if upload:
        dest = _sftp_word(remote[0], local=False, platform=platform)
        if len(local) > 1:
            lines.append(f"cd {dest}")
            dest = '"."'
        lines += [f"put{flag} {_sftp_word(src, local=True, platform=platform)} {dest}" for src in local]
    else:
        if len(remote) > 1 and not os.path.isdir(local[0]):
            raise ValueError(f"{local[0]} isn't a folder on this computer; several files need one")
        dest = _sftp_word(local[0], local=True, platform=platform)
        lines += [f"get{flag} {_sftp_word(src, local=False, platform=platform)} {dest}" for src in remote]
    return "\n".join(lines) + "\n"


def run_with_input(argv: list[str], text: str) -> int:
    """Runs a program as a child with `text` on its standard input and returns its exit code. Ctrl+C reaches the
    child, and the wait goes on until it ends."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    process = _start(argv, stdin=subprocess.PIPE)
    try:
        process.stdin.write(text.encode("utf-8"))
        process.stdin.close()
    except OSError:
        pass                        # it ended before reading everything; its exit code says why
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            continue


# What PowerShell and Command Prompt both hand to a program as it is, without quotes. PowerShell cuts a word that starts
# with a `-` at its first dot (`-odd.txt`), so only options are left plain there. Wildcards are for the program.
_WINDOWS_PLAIN = re.compile(r"(?:--?[A-Za-z]*|[A-Za-z0-9_+=:./\\*?][A-Za-z0-9_@+=:./\\~*?-]*)\Z")
_WINDOWS_PLAIN_FOLDER = re.compile(r"[A-Za-z0-9_.:~+-]*\Z")


def _windows_arg(arg: str, plain: re.Pattern[str] = _WINDOWS_PLAIN) -> str:
    """One argument as typed in PowerShell or Command Prompt. Double quotes work in both, except around a `$`, a backtick
    or a curly double quote, which PowerShell still reads there. Those get its single quotes (a quote inside is written
    twice, a curly one too), and Command Prompt then finds no such file instead of copying another one."""
    if plain.match(arg):
        return arg
    arg = re.sub(r'(\\+)(?="|\Z)', r"\1\1", arg)            # a `\` counts double before a quote
    if re.search("[$`\u201c-\u201e]", arg):
        return "'" + re.sub("(['\u2018-\u201b])", r"\1\1", arg) + "'"
    return '"' + arg.replace('"', '\\"') + '"'


def shown(argv: Sequence[str], *, platform: str | None = None) -> str:
    """A command line as it would be typed in this computer's shell. On Windows it works in PowerShell and in Command
    Prompt alike. PowerShell runs a program path in quotes only after a `&`, which Command Prompt refuses, so only the
    folders that need quotes get them: `C:\\"Program Files"\\Git\\usr\\bin\\scp.exe`. Git Bash gets a line for a POSIX
    shell. Two things can't be written for both: Command Prompt replaces the `%NAME%` of a variable even in quotes, and
    PowerShell drops the quotes of a word without a space, so Git for Windows' scp then expands a `{a,b}` in it."""
    platform = sys.platform if platform is None else platform
    program, *rest = argv
    if in_git_bash(platform=platform):
        return shlex.join([program.replace("\\", "/"), *rest])
    if platform != "win32":
        return shlex.join(argv)
    folders = program.replace("/", "\\").split("\\")
    return " ".join(["\\".join(_windows_arg(folder, _WINDOWS_PLAIN_FOLDER) for folder in folders),
                     *map(_windows_arg, rest)])


def shown_with_input(argv: Sequence[str], text: str, *, platform: str | None = None) -> str:
    """A command line that also gives the program `text` on its standard input. On Windows, where no pipe works in both
    shells, the lines follow the command as comments."""
    platform = sys.platform if platform is None else platform
    lines = text.rstrip("\n").split("\n")
    if platform != "win32" or in_git_bash(platform=platform):
        return f"printf '%s\\n' {shlex.join(lines)} | {shown(argv, platform=platform)}"
    return "\n".join([shown(argv, platform=platform), "# It then waits for these lines; type them:",
                      *(f"# {line}" for line in [*lines, "bye"])])


# --- Host keys: ~/.ssh/meshive_known_hosts ------------------------------------------------------------------------

KNOWN_HOSTS_NAME = "meshive_known_hosts"
_HOST_KEY = re.compile(r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)) ([A-Za-z0-9+/]+={0,2})\Z")
_MAX_HOST_KEYS = 8
_KNOWN_HOSTS_HEADER = ("# Written by meshive: the host keys of the servers your pods are reached through, as the\n"
                       "# Meshive API reports them. `meshive ssh`, `meshive cp` and `meshive ssh-config` keep each host's\n"
                       "# lines up to date; lines for other hosts are kept.\n")
_LOCK_SECONDS = 10.0
_LOCK_BUSY = frozenset(code for code in (getattr(errno, name, None) for name in
                                         ("EAGAIN", "EWOULDBLOCK", "EACCES", "EDEADLK", "EDEADLOCK")) if code)


def _host_key_ok(entry: object) -> bool:
    """`<type> <base64>` of an OpenSSH public key whose blob names the same type, with nothing else on the line."""
    if not isinstance(entry, str) or len(entry) > 4096:
        return False
    match = _HOST_KEY.match(entry)
    if match is None:
        return False
    try:
        blob = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError):
        return False
    if base64.b64encode(blob).decode("ascii") != match.group(2) or len(blob) < 32:
        return False
    return blob[4:4 + int.from_bytes(blob[:4], "big")] == match.group(1).encode("ascii")


def host_keys(connection: SshConnection) -> list[str] | None:
    """The host keys the server reported for the pod's SSH server, or None when it reported none or one of them
    doesn't look like an OpenSSH public key (then none is used: a known_hosts line is built from them)."""
    keys = getattr(connection, "host_keys", None)
    if not isinstance(keys, list) or not 0 < len(keys) <= _MAX_HOST_KEYS or not all(map(_host_key_ok, keys)):
        return None
    return list(dict.fromkeys(keys))


def known_hosts_name(target: Target) -> str:
    """How known_hosts names the host: `[host]:port`, or the bare host on port 22 (as ssh itself writes it)."""
    return target.host if target.port == 22 else f"[{target.host}]:{target.port}"


def update_known_hosts_text(existing: str, target: Target, keys: Sequence[str]) -> str | None:
    """The known_hosts text with exactly `keys` for this host, or None when it has them already. Lines whose first
    field is this host's name are this tool's; every other line (other hosts, comments, markers) stays as it is."""
    name = known_hosts_name(target)
    wanted = [f"{name} {key}" for key in keys]
    lines = existing.splitlines()
    mine = [line.strip() for line in lines if line.split()[:1] == [name]]
    if sorted(" ".join(line.split()[:3]) for line in mine) == sorted(wanted) and len(mine) == len(wanted):
        return None
    kept = [line for line in lines if line.split()[:1] != [name]]
    if not existing:
        kept = _KNOWN_HOSTS_HEADER.splitlines()
    return "\n".join(kept + wanted) + "\n"


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Holds an exclusive lock on `.<name>.lock` next to `path` while the file is read and replaced, so two copies
    running at once don't drop each other's lines. When the lock can't be taken within a few seconds (or at all), the
    update goes ahead without it."""
    try:
        fd = os.open(str(path.with_name(f".{path.name}.lock")), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        yield
        return
    locked = False
    try:
        deadline = time.monotonic() + _LOCK_SECONDS
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as err:
                # Only "someone else holds it" is worth waiting for; a folder that can't lock at all (some network
                # homes) goes ahead at once.
                if err.errno not in _LOCK_BUSY or time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def saved_host_keys(path: Path, target: Target) -> list[str]:
    """The keys the file at `path` holds for the target's host; none when it can't be read."""
    try:
        words = [line.split() for line in path.read_text(encoding="utf-8").splitlines()]
    except (OSError, ValueError):
        return []
    return [" ".join(line[1:3]) for line in words if line[:1] == [known_hosts_name(target)]]


def write_known_hosts(path: Path, target: Target, keys: Sequence[str]) -> bool:
    """Puts exactly `keys` for the target's host into the known_hosts file at `path` (made with mode 0600, in a 0700
    folder when that is new). Returns whether the file changed. ValueError for a symbolic link: that file belongs to
    whatever manages the link."""
    if not path.parent.exists():
        path.parent.mkdir(mode=0o700, parents=True)
    if path.is_symlink():
        raise ValueError(f"{path} is a symbolic link")
    with _locked(path):
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        text = update_known_hosts_text(existing, target, keys)
        if text is None:
            return False
        atomic_write(path, text.encode("utf-8"), 0o600)
        return True


# A path that every OpenSSH reads as one value without quotes. Elsewhere a space starts a second file, a `'` opens a
# quote (in a config file ssh then refuses the whole file, for every host in it), a `=` ends the value before OpenSSH
# 8.7, and Git for Windows' ssh expands `{}`.
_PLAIN_VALUE = re.compile(r"[A-Za-z0-9._/:@+,~\u0080-\U0010ffff-]+\Z")


def ssh_file_value(path: Path, *, platform: str | None = None) -> str | None:
    """`path` as one value of an SSH option or config line, with `/` on Windows and in double quotes when it needs them.
    None for a path with a character that ssh reads another way even in quotes (`"`, a `\\`, `%` and `${`, which newer
    OpenSSH expands) or a control character."""
    platform = sys.platform if platform is None else platform
    text = str(path)
    if platform == "win32":
        text = text.replace("\\", "/")
    if any(ch in text for ch in '"%$\\') or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    return text if _PLAIN_VALUE.match(text) else f'"{text}"'


def host_key_options(file_value: str) -> list[str]:
    """ssh options that trust only the keys in the file: no question for a host that has them, a refusal for one that
    doesn't. CheckHostIP=no keeps ssh from adding the host's IP address to the file (it is on by default before
    OpenSSH 8.5, which Windows 10 ships). A value in quotes goes after a space, as in a config file: on a Windows
    command line the quotes of `Name="..."` reach Git for Windows' ssh escaped, and it refuses them."""
    separator = " " if file_value.startswith('"') else "="
    return ["-o", f"UserKnownHostsFile{separator}{file_value}",
            "-o", "StrictHostKeyChecking=yes", "-o", "CheckHostIP=no"]


@dataclass
class HostKeyTrust:
    """What trust_host_keys did: the ssh options to pass (empty: ssh decides as usual), the file with the keys as a
    value for an SSH config and as a path, and a note for the user."""

    options: list[str] = field(default_factory=list)
    file_value: str | None = None
    path: Path | None = None
    note: str | None = None


def typed_options(trust: HostKeyTrust, home: Path, *, platform: str | None = None) -> list[str]:
    """The options of `trust` for a command line that someone pastes. PowerShell doesn't hand on quotes inside an
    argument, so on Windows a file value in quotes is written with `~` instead. No Windows shell expands it in the
    middle of a word; ssh does, to the user's home folder, which is where the file is unless HOME points elsewhere."""
    platform = sys.platform if platform is None else platform
    if (platform == "win32" and not in_git_bash(platform=platform) and (trust.file_value or "").startswith('"')
            and trust.path.is_relative_to(home)):
        return host_key_options(f"~/{trust.path.relative_to(home).as_posix()}")
    return trust.options


def trust_host_keys(connection: SshConnection, target: Target, home: Path, own_folder: Path, *,
                    platform: str | None = None) -> HostKeyTrust:
    """Writes the server's host keys for the target into ~/.ssh/meshive_known_hosts and returns the ssh options that
    trust only those. Where that can't be written (a container with ~/.ssh mounted read-only), the file goes into
    `own_folder`, the CLI's. While the server reports no keys, the ones saved for the host stay in use; without any,
    ssh decides as usual."""
    keys = host_keys(connection)
    problem = ""
    for folder in (home / ".ssh", own_folder):
        path = folder / KNOWN_HOSTS_NAME
        value = ssh_file_value(path, platform=platform)
        if value is None:
            problem = problem or f"{path} can't be passed to ssh"
            continue
        saved = saved_host_keys(path, target)
        if keys is not None:
            try:
                write_known_hosts(path, target, keys)
            except (OSError, ValueError) as err:
                reason = err.strerror if isinstance(err, OSError) and err.strerror else str(err)
                problem = problem or f"Couldn't write {path} ({reason})"
                continue
        elif not saved:
            continue
        note = None
        if keys is None:
            note = ("Meshive can't tell this machine's host keys right now, so the ones saved from an earlier connection "
                    "are used.")
        elif saved and not set(saved) & set(keys):
            note = "This machine has a new host key since your last connection. Meshive reports it, so it was saved."
        return HostKeyTrust(host_key_options(value), value, path, note)
    if keys is not None:
        return HostKeyTrust(note=f"{problem}, so ssh asks whether to trust the host instead.")
    if "hostKeys" in connection.raw:            # an older server doesn't know the field: ssh asks as it always did
        return HostKeyTrust(note="Meshive can't tell this machine's host keys right now, so ssh asks whether to trust "
                                 "it. Try again in a few minutes.")
    return HostKeyTrust()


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


def render_section(target: Target, alias: str, proxy: str, known_hosts: str | None = None) -> str:
    """One pod's section: the pod itself (`alias`) and the server inside it (`alias-vscode`, for VS Code Remote-SSH
    and port forwarding). With `known_hosts` (a file value from trust_host_keys), the first block trusts only the host
    keys in that file. The inner server makes a new host key for every connection, so it isn't checked or kept."""
    trust = ""
    if known_hosts is not None:
        trust = (f"    UserKnownHostsFile {known_hosts}\n"
                 f"    StrictHostKeyChecking yes\n"
                 f"    CheckHostIP no\n")
    return (f"{_BEGIN}{target.handle}\n"
            f"Host {alias}\n"
            f"    HostName {target.host}\n"
            f"    Port {target.port}\n"
            f"    User {target.handle}\n"
            f"{trust}"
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


def update_config_text(existing: str, target: Target, proxy: str, known_hosts: str | None = None) -> tuple[str, str]:
    """The new meshive_config text with this pod's section added or replaced, and the alias it got: the server's
    alias, or `meshive-<16 hex>` when another pod's section uses that alias already."""
    leading, sections, aliases, after = _sections(existing)
    taken = {alias for handle, alias in aliases.items() if handle != target.handle}
    alias = target.alias
    if alias in taken or f"{alias}-vscode" in taken:
        alias = "meshive-" + target.handle[2:]
        if alias in taken:
            raise ValueError(f"{CONFIG_NAME} uses the Host name {alias} for another pod already")
    sections[target.handle] = render_section(target, alias, proxy, known_hosts)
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


def write_config(plan: ConfigPlan, target: Target, proxy: str, *, add_include: bool,
                 known_hosts: str | None = None) -> str:
    """Writes this pod's section into meshive_config and, when asked and needed, the Include line into ~/.ssh/config
    (never into a symbolic link: that file belongs to whatever manages the link). Returns the Host name used."""
    if not plan.ssh_dir.exists():
        plan.ssh_dir.mkdir(mode=0o700, parents=True)
    managed = plan.managed_path
    if managed.is_symlink():
        raise ValueError(f"{managed} is a symbolic link; remove it or point the link elsewhere first")
    existing = managed.read_text(encoding="utf-8") if managed.exists() else ""
    text, alias = update_config_text(existing, target, proxy, known_hosts)
    atomic_write(managed, text.encode("utf-8"), 0o600)
    if add_include and plan.needs_include and not plan.config_is_link:
        if plan.config_path.exists():
            current = plan.config_path.read_bytes()
            mode = plan.config_path.stat().st_mode & 0o777
        else:
            current, mode = b"", 0o600
        atomic_write(plan.config_path, with_include(current), mode)
    return alias
