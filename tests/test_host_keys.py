"""The host keys of a pod's SSH server: the SDK field, ~/.ssh/meshive_known_hosts, and the ssh options `meshive ssh`,
`meshive cp` and `meshive ssh-config` use so that nothing asks whether to trust the host."""
import importlib
import json
import os
import re
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from meshive._credentials import config_dir
from meshive.cli import _ssh as ssh_cli
from tests.test_cp import PERSONAL, copied, local_file, not_in_git_bash  # noqa: F401  (fixtures)
from tests.test_sdk import isolate_config_dir, sync_client  # noqa: F401  (autouse fixture)
from tests.test_ssh_keys import ACCESS, ACCESS_PATH, HANDLE, HOST, STATUS, Api, _tty, _use, home, posix_proxy, ran  # noqa: F401

cli = importlib.import_module("meshive.cli.main")

# Real public keys made with ssh-keygen (the gateway makes one ed25519 and one 4096-bit RSA key).
ED25519 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINwFJZ5S4rTuBxHo4yPKRtf0M/dAKUU/60EnV+C6umZO"
ED25519_NEW = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHpyzoyxJIuaKGX4qBvd1mBUpCWvPsK289oK8kDYLNuE"
RSA = "ssh-rsa " + (
    "AAAAB3NzaC1yc2EAAAADAQABAAACAQCxuXXL0FWeII9BQpcGOtE+nSq+r/GmZxbjtM2OlAT/vvobQTWZN5Q4vvVq9bOcOiGd52bW"
    "tMPUBnzNEAgXXtqNyI+Mr6NOlQHcta6eM8y3BqZ7A4SbYdu3P306WkfQ3y4r2QxEhgzYoD85di7TeIQDM06mMUV2sjnMv7TIlZ5n"
    "P4i5nJYHAmt14b7s9xINf/nQrjpb7PDuvAcbSQRMZ9HK3IV+MYmfyBLsvaMXAbL0BBOU3QNMNDrj/jhGb5EYFUB9zLlMF9Rqjow4"
    "hBAeR+MzY1V+fZTuSNmRjkxCaea92Ay2pWQHbCV5DDV1+CZHUU/bPmAawU2XFEIYCgw1Qfu/QQQj+vS70ydn+PqGfbUCohLdCRfs"
    "hVPa3ytaSgUCQmtabSILYRQNPAWsySSo9LuKf8PxXCVfqPlHIrh3jZ9th0St1dlC3PRu43Ynux63qDllbHP8kjHARonabNxK+PLV"
    "ojA+fpSW9pdL2hQpx+rPPLwWoBqnzeLEffx06TbWgaaxR5PYepcIbfu811/QeF9qF4TV32rBWINNFpoQyJrcRbANjqAuHasskGce"
    "o+IqYjKoKVSzCh2vUPv/2vvDs05znllLlVJPLJ/ZOwNNnsx2uuS+jNuEsuRg5q1YoW5M9IR+2zUIlGoVdDClCWtssqP68D/RjgnI"
    "imDDGHPQR4JfsQ==")
WITH_KEYS = {**ACCESS, "hostKeys": [ED25519, RSA]}
NAME = f"[{HOST}]:2222"
TARGET = ssh_cli.Target(host=HOST, port=2222, handle=HANDLE, alias="meshive-57e06965")


def _known_hosts(home):
    return home / ".ssh" / "meshive_known_hosts"


def _value(home):
    """The file as ssh options name it: with `/` (also on Windows)."""
    return _known_hosts(home).as_posix()


def _options(home):
    return ["-o", f"UserKnownHostsFile={_value(home)}", "-o", "StrictHostKeyChecking=yes", "-o", "CheckHostIP=no"]


def _entries(home):
    return [line for line in _known_hosts(home).read_text().splitlines() if line and not line.startswith("#")]


# --- SDK -----------------------------------------------------------------------------------------------------------

def test_the_connection_carries_the_host_keys():
    connection = sync_client(Api({("GET", ACCESS_PATH): (200, WITH_KEYS)})).get_ssh_connection("p-0", "ws")
    assert connection.host_keys == [ED25519, RSA]
    assert sync_client(Api()).get_ssh_connection("p-0", "ws").host_keys is None          # an older server
    odd = {**ACCESS, "hostKeys": "ssh-ed25519 AAAA"}
    assert sync_client(Api({("GET", ACCESS_PATH): (200, odd)})).get_ssh_connection("p-0", "ws").host_keys is None


# --- Checking what the server sent ---------------------------------------------------------------------------------

@pytest.mark.parametrize("keys", [
    pytest.param([], id="none"),
    pytest.param([ED25519 + " root@gateway"], id="comment"),
    pytest.param([ED25519 + "\n" + RSA], id="two-in-one"),
    pytest.param(["ssh-rsa " + ED25519.split()[1]], id="blob-of-another-type"),
    pytest.param(["ssh-dss AAAAB3NzaC1kc3MAAACBAP"], id="unsupported-type"),
    pytest.param(["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINwFJZ5S4rTuBxHo4yPKRtf0M/dAKUU/60EnV+C6umZ"], id="cut"),
    pytest.param([ED25519, "-oProxyCommand=sh"], id="option"),
    pytest.param([ED25519] * 9, id="too-many"),
])
def test_odd_host_keys_are_not_used(keys):
    connection = type("C", (), {"host_keys": keys})()
    assert ssh_cli.host_keys(connection) is None


def test_duplicate_keys_count_once():
    assert ssh_cli.host_keys(type("C", (), {"host_keys": [ED25519, ED25519, RSA]})()) == [ED25519, RSA]


# --- The known_hosts file ------------------------------------------------------------------------------------------

def test_known_hosts_name():
    assert ssh_cli.known_hosts_name(TARGET) == NAME
    assert ssh_cli.known_hosts_name(ssh_cli.Target(HOST, 22, HANDLE, "meshive-x")) == HOST


def test_a_new_file_gets_the_hosts_lines(tmp_path):
    path = tmp_path / ".ssh" / "meshive_known_hosts"
    assert ssh_cli.write_known_hosts(path, TARGET, [ED25519, RSA]) is True
    text = path.read_text()
    assert text.startswith("# Written by meshive")
    assert [line for line in text.splitlines() if not line.startswith("#")] == [f"{NAME} {ED25519}", f"{NAME} {RSA}"]
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert ssh_cli.write_known_hosts(path, TARGET, [RSA, ED25519]) is False          # same keys: left alone


def test_new_keys_replace_the_hosts_lines_and_other_lines_stay(tmp_path):
    path = tmp_path / "meshive_known_hosts"
    other = "[m-9.machine.gpu-dev.meshive.ai]:2222 " + ED25519
    path.write_text(f"# mine\n{other}\n{NAME} {ED25519} root@old\n@revoked * {RSA}\n{NAME} {RSA}\n")
    assert ssh_cli.write_known_hosts(path, TARGET, [ED25519_NEW]) is True
    assert path.read_text().splitlines() == ["# mine", other, f"@revoked * {RSA}", f"{NAME} {ED25519_NEW}"]


def test_a_linked_known_hosts_file_is_left_alone(tmp_path):
    if os.name == "nt":
        pytest.skip("symbolic links need extra rights on Windows")
    real = tmp_path / "elsewhere"
    real.write_text("")
    (tmp_path / "meshive_known_hosts").symlink_to(real)
    with pytest.raises(ValueError, match="symbolic link"):
        ssh_cli.write_known_hosts(tmp_path / "meshive_known_hosts", TARGET, [ED25519])
    assert real.read_text() == ""


def test_copies_running_at_once_keep_every_hosts_lines(tmp_path):
    path = tmp_path / "meshive_known_hosts"
    targets = [ssh_cli.Target(f"m-{i}.machine.gpu-dev.meshive.ai", 2222, HANDLE, "meshive-x") for i in range(12)]
    threads = [threading.Thread(target=ssh_cli.write_known_hosts, args=(path, t, [ED25519])) for t in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    names = {line.split()[0] for line in path.read_text().splitlines() if line and not line.startswith("#")}
    assert names == {ssh_cli.known_hosts_name(t) for t in targets}
    assert sorted(p.name for p in tmp_path.iterdir()) == [".meshive_known_hosts.lock", "meshive_known_hosts"]


@pytest.mark.parametrize("platform, path, value", [
    ("linux", "/home/me/.ssh/meshive_known_hosts", "/home/me/.ssh/meshive_known_hosts"),
    ("linux", "/home/Jane Doe/.ssh/meshive_known_hosts", '"/home/Jane Doe/.ssh/meshive_known_hosts"'),
    ("win32", "C:\\Users\\me\\.ssh\\meshive_known_hosts", "C:/Users/me/.ssh/meshive_known_hosts"),
    ("win32", "C:\\Users\\Jane Doe\\.ssh\\meshive_known_hosts", '"C:/Users/Jane Doe/.ssh/meshive_known_hosts"'),
    ("linux", "/home/100%/.ssh/meshive_known_hosts", None),
    ("linux", '/home/a"b/.ssh/meshive_known_hosts', None),
    ("linux", "/home/${USER}/.ssh/meshive_known_hosts", None),
    ("linux", "/home/a\\b/.ssh/meshive_known_hosts", None),
    ("linux", "/home/a\nb/.ssh/meshive_known_hosts", None),
    # Without quotes, ssh reads a lone ' as an open quote, and one before 8.7 ends the value at a =.
    ("linux", "/home/o'neil/.ssh/meshive_known_hosts", '"/home/o\'neil/.ssh/meshive_known_hosts"'),
    ("win32", "C:\\Users\\o'neil\\.ssh\\meshive_known_hosts", '"C:/Users/o\'neil/.ssh/meshive_known_hosts"'),
    ("linux", "/srv/team=ml/me/.ssh/meshive_known_hosts", '"/srv/team=ml/me/.ssh/meshive_known_hosts"'),
    ("win32", "C:\\Users\\R&D\\.ssh\\meshive_known_hosts", '"C:/Users/R&D/.ssh/meshive_known_hosts"'),
    ("win32", "C:\\Users\\홍길동\\.ssh\\meshive_known_hosts", "C:/Users/홍길동/.ssh/meshive_known_hosts"),
])
def test_the_file_as_an_ssh_value(platform, path, value):
    assert ssh_cli.ssh_file_value(path, platform=platform) == value


def test_a_value_in_quotes_goes_after_a_space():
    """Git for Windows' ssh refuses `Name="..."` on a Windows command line."""
    assert ssh_cli.host_key_options("/home/me/k")[1] == "UserKnownHostsFile=/home/me/k"
    assert ssh_cli.host_key_options('"/home/Jane Doe/k"')[1] == 'UserKnownHostsFile "/home/Jane Doe/k"'


def test_a_pasted_command_has_no_quotes_inside_an_argument_on_windows():
    home = Path("C:/Users/Jane Doe")
    spaced = ssh_cli.HostKeyTrust(ssh_cli.host_key_options('"C:/Users/Jane Doe/.ssh/k"'), '"C:/Users/Jane Doe/.ssh/k"',
                                  home / ".ssh" / "k")
    plain = ssh_cli.HostKeyTrust(ssh_cli.host_key_options("C:/Users/me/k"), "C:/Users/me/k", Path("C:/Users/me/k"))
    assert ssh_cli.typed_options(spaced, home, platform="win32")[1] == "UserKnownHostsFile=~/.ssh/k"
    assert ssh_cli.typed_options(spaced, Path("D:/x"), platform="win32") == spaced.options      # not in the home folder
    assert ssh_cli.typed_options(plain, home, platform="win32") == plain.options
    assert ssh_cli.typed_options(spaced, home, platform="linux") == spaced.options   # a POSIX shell keeps them
    assert ssh_cli.typed_options(ssh_cli.HostKeyTrust(), home, platform="win32") == []


def _program(name):
    from shutil import which
    return which(name)


def _ssh_programs():
    """Every OpenSSH client on this computer the CLI could pick: the one on PATH, and on Windows also the one that
    ships with Windows and Git for Windows' (which reads a Windows command line differently)."""
    found = {_program("ssh")}
    if os.name == "nt":
        found |= {p for p in (r"C:\Windows\System32\OpenSSH\ssh.exe", r"C:\Program Files\Git\usr\bin\ssh.exe")
                  if os.path.isfile(p)}
    return sorted(p for p in found if p)


# Two spaces: `ssh -G` prints two files with one space between them, so one space would hide a path read as two.
FOLDERS = ["home", "Jane  Doe", "홍  길동", "o'neil", "Pat O'Neil", "team=ml", "R&D", "a{b}c", "me(work)", "x #y",
           "a\u3000b", "a,b;c"]


@pytest.mark.skipif(not _ssh_programs(), reason="needs an OpenSSH client")
@pytest.mark.parametrize("folder", FOLDERS)
def test_openssh_reads_the_options_as_one_file(tmp_path, folder):
    """`ssh -G` prints the options ssh would use, without connecting."""
    path = tmp_path / folder / "meshive_known_hosts"
    value = ssh_cli.ssh_file_value(path)
    for ssh in _ssh_programs():
        argv = [ssh, "-G", *ssh_cli.host_key_options(value), "-p", "2222", f"{HANDLE}@{HOST}"]
        result = subprocess.run(ssh_cli._command_line(argv) if os.name == "nt" else argv,
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert result.returncode == 0, (ssh, result.stderr)
        lines = dict(line.split(" ", 1) for line in result.stdout.lower().split("\n") if " " in line)
        assert lines["userknownhostsfile"].replace("\\", "/") == path.as_posix().lower(), ssh
        assert lines["stricthostkeychecking"] in ("true", "yes") and lines["checkhostip"] in ("no", "false"), ssh


@pytest.mark.skipif(not _ssh_programs(), reason="needs an OpenSSH client")
@pytest.mark.parametrize("folder", [*FOLDERS, "100%"])
def test_a_written_section_names_the_file_and_never_breaks_other_hosts(tmp_path, folder):
    """One line ssh can't read makes it refuse the whole config file, for every host in it."""
    home = tmp_path / folder
    connection = type("C", (), {"host_keys": [ED25519, RSA]})()
    trust = ssh_cli.trust_host_keys(connection, TARGET, home, tmp_path / "own%")     # ssh can't take that folder
    config = tmp_path / "config"
    config.write_text(ssh_cli.render_section(TARGET, "meshive-57e06965", "ssh", trust.file_value)
                      + "Host other\n    HostName other.example\n", encoding="utf-8")
    for ssh in _ssh_programs():
        for name, address in (("other", "other.example"), ("meshive-57e06965", HOST)):
            result = subprocess.run([ssh, "-G", "-F", config.as_posix(), name], capture_output=True, text=True,
                                    encoding="utf-8", timeout=30)
            assert result.returncode == 0, (ssh, result.stderr)
            assert f"hostname {address}" in result.stdout.lower().splitlines(), ssh
            if name != "other" and trust.file_value is not None:
                assert f"userknownhostsfile {_known_hosts(home).as_posix()}" in result.stdout.split("\n"), ssh
    assert (trust.file_value is None) == ("%" in folder)


# --- meshive ssh ---------------------------------------------------------------------------------------------------

def test_ssh_trusts_only_the_reported_keys(monkeypatch, home, ran):
    _tty(monkeypatch)
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS)}))
    assert cli.main(["ssh", "ws", "p-0"]) == 0
    assert ran.argv == ["/usr/bin/ssh", *_options(home), "-p", "2222", f"{HANDLE}@{HOST}"]
    assert _entries(home) == [f"{NAME} {ED25519}", f"{NAME} {RSA}"]


def test_ssh_with_a_command_and_no_terminal_trusts_them_too(monkeypatch, home, ran):
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS)}))
    assert cli.main(["ssh", "ws", "p-0", "--", "nvidia-smi"]) == 0
    assert ran.argv == ["/usr/bin/ssh", *_options(home), "-p", "2222", f"{HANDLE}@{HOST}", "--", "nvidia-smi"]


def test_ssh_follows_changed_keys(monkeypatch, home, ran):
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS)}))
    cli.main(["ssh", "ws", "p-0", "--", "true"])
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, {**ACCESS, "hostKeys": [ED25519_NEW]})}))
    cli.main(["ssh", "ws", "p-0", "--", "true"])
    assert _entries(home) == [f"{NAME} {ED25519_NEW}"]


def test_ssh_without_host_keys_is_as_before(monkeypatch, home, ran):
    _use(monkeypatch, Api())
    assert cli.main(["ssh", "ws", "p-0", "--", "true"]) == 0
    assert ran.argv == ["/usr/bin/ssh", "-p", "2222", f"{HANDLE}@{HOST}", "--", "true"]
    assert not _known_hosts(home).exists()


def _own_file():
    """The same file in the CLI's own folder (~/.meshive; a folder of the test here)."""
    return config_dir() / "meshive_known_hosts"


def test_ssh_keeps_the_keys_in_its_own_folder_when_the_ssh_folder_cant_be_written(monkeypatch, capsys, home, ran):
    """A container often gets ~/.ssh mounted read-only, with just the private key in it."""
    (home / ".ssh").mkdir()
    _known_hosts(home).mkdir()                 # a folder where the file should be
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS)}))
    assert cli.main(["ssh", "ws", "p-0", "--", "true"]) == 0
    value = ssh_cli.ssh_file_value(_own_file())
    assert ran.argv == ["/usr/bin/ssh", *ssh_cli.host_key_options(value), "-p", "2222", f"{HANDLE}@{HOST}", "--", "true"]
    assert f"{NAME} {ED25519}" in _own_file().read_text() and capsys.readouterr().err == ""


def test_ssh_that_cant_write_the_file_anywhere_says_so_and_lets_ssh_ask(monkeypatch, capsys, home, ran):
    (home / ".ssh").mkdir()
    _known_hosts(home).mkdir()
    _own_file().mkdir(parents=True)
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS)}))
    assert cli.main(["ssh", "ws", "p-0", "--", "true"]) == 0
    assert ran.argv == ["/usr/bin/ssh", "-p", "2222", f"{HANDLE}@{HOST}", "--", "true"]
    assert "ssh asks whether to trust the host" in capsys.readouterr().err


@pytest.mark.parametrize("keys", [None, [], [ED25519, "broken"]])
def test_saved_keys_are_used_while_the_server_reports_none(monkeypatch, capsys, home, ran, keys):
    """The server reads a machine's keys now and then, and reports none when that failed for a while."""
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS)}))
    cli.main(["ssh", "ws", "p-0", "--", "true"])
    first = ran.argv
    assert capsys.readouterr().err == ""
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, {**ACCESS, "hostKeys": keys})}))
    cli.main(["ssh", "ws", "p-0", "--", "true"])
    assert ran.argv == first and _entries(home) == [f"{NAME} {ED25519}", f"{NAME} {RSA}"]
    assert "saved from an earlier connection" in capsys.readouterr().err


def test_ssh_says_why_it_asks_when_the_server_reports_no_keys(monkeypatch, capsys, home, ran):
    """A script then ends with ssh's bare "Host key verification failed"."""
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, {**ACCESS, "hostKeys": None})}))
    cli.main(["ssh", "ws", "p-0", "--", "true"])
    assert "-o" not in ran.argv and "Try again in a few minutes" in capsys.readouterr().err
    _use(monkeypatch, Api())                    # a server that doesn't know host keys at all: nothing to say
    cli.main(["ssh", "ws", "p-0", "--", "true"])
    assert capsys.readouterr().err == ""


def test_ssh_says_when_the_machine_has_a_new_host_key(monkeypatch, capsys, home, ran):
    for keys, says in (([ED25519], False), ([ED25519, RSA], False), ([ED25519_NEW], True), ([ED25519_NEW], False)):
        _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, {**ACCESS, "hostKeys": keys})}))
        cli.main(["ssh", "ws", "p-0", "--", "true"])
        assert ("new host key" in capsys.readouterr().err) is says


# --- meshive cp ----------------------------------------------------------------------------------------------------

def _cp_api(access=WITH_KEYS):
    return Api({("GET", "/v1/sdk/workspaces"): (200, [PERSONAL]),
                ("GET", "/v1/sdk/pods/train-1"): (200, {"podName": "train-1", "status": "running"}),
                ("GET", "/v1/sdk/pods/train-1/ssh-access"): (200, access)})


def test_cp_with_scp_trusts_only_the_reported_keys(monkeypatch, home, local_file, copied):
    _use(monkeypatch, _cp_api())
    assert cli.main(["cp", "data.tar", "train-1:/workspace/"]) == 0
    assert copied.argv == ["/usr/bin/scp", *_options(home), "-P", "2222", "--", "data.tar",
                           f"{HANDLE}@{HOST}:/workspace/"]
    assert _entries(home) == [f"{NAME} {ED25519}", f"{NAME} {RSA}"]


def test_cp_with_sftp_trusts_them_and_keeps_batch_mode_off(monkeypatch, home, local_file, copied):
    copied.version = "OpenSSH_for_Windows_8.1p1, LibreSSL 3.0.2"
    _use(monkeypatch, _cp_api())
    assert cli.main(["cp", "data.tar", "train-1:/workspace/"]) == 0
    assert copied.argv == ["/usr/bin/sftp", "-o", "BatchMode=no", *_options(home), "-P", "2222", "-b", "-", "--",
                           f"{HANDLE}@{HOST}"]


def test_cp_dry_run_prints_a_command_that_works_as_printed(monkeypatch, capsys, home, local_file, copied):
    _use(monkeypatch, _cp_api())
    assert cli.main(["cp", "--dry-run", "data.tar", "train-1:/workspace/"]) == 0
    assert "StrictHostKeyChecking=yes" in capsys.readouterr().out and copied.argv is None
    assert _entries(home) == [f"{NAME} {ED25519}", f"{NAME} {RSA}"]


@pytest.mark.skipif(os.name != "nt", reason="a Windows home folder")
def test_cp_dry_run_on_windows_can_be_pasted(monkeypatch, capsys, tmp_path, local_file, copied):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "Jane Doe"))
    monkeypatch.setattr(ssh_cli, "find_program", lambda name, **kw: rf"C:\Program Files\Git\usr\bin\{name}.exe")
    _use(monkeypatch, _cp_api())
    assert cli.main(["cp", "--dry-run", "data.tar", "train-1:/workspace/my results/"]) == 0
    assert capsys.readouterr().out.strip() == (
        r'C:\"Program Files"\Git\usr\bin\scp.exe -o UserKnownHostsFile=~/.ssh/meshive_known_hosts '
        f'-o StrictHostKeyChecking=yes -o CheckHostIP=no -P 2222 -- data.tar "{HANDLE}@{HOST}:/workspace/my results/"')
    assert copied.argv is None


@pytest.fixture(scope="module")
def program_in_an_odd_folder(tmp_path_factory):
    """A real program (Python) whose path has a space and characters that both shells give a meaning."""
    import _winapi
    folder = tmp_path_factory.mktemp("bin") / "R&D (my) tools"
    _winapi.CreateJunction(sys.base_prefix, str(folder))       # a link to the folder, which needs no extra rights
    yield str(folder / "python.exe")
    os.rmdir(folder)            # the link only


@pytest.mark.skipif(os.name != "nt", reason="PowerShell and Command Prompt")
@pytest.mark.parametrize("shell", ["powershell", "pwsh", "cmd", r"C:\Program Files\Git\bin\bash.exe"])
def test_a_shown_command_works_when_pasted_into_a_windows_shell(monkeypatch, tmp_path, shell, program_in_an_odd_folder):
    if not _program(shell):
        pytest.skip(f"no {shell} on this computer")
    bash = shell.endswith("bash.exe")
    if bash:
        monkeypatch.setenv("MSYSTEM", "MINGW64")
    (tmp_path / "print_args.py").write_text("import json, sys; print(json.dumps(sys.argv[1:]))")
    args = ["-o", "UserKnownHostsFile=~/.ssh/meshive_known_hosts", "-P", "2222", "--", "data.tar", "my file", "R(1).txt",
            "-odd.txt", "*.log", "a?.txt", "‘최종’.pdf", "R&D;x", "a|b^c", "{x}", "it's", "@list", "a,b", "#1", "100%",
            "한글 파일", "my dir\\", "C:\\x y\\", r"C:\Users\me\out.txt", f"{HANDLE}@{HOST}:/workspace/my results/"]
    odd = [f"{HANDLE}@{HOST}:/w/$HOME/`x", "“draft”.md", "Jane’s $5.txt", "C:\\US$ reports\\", "end"]

    def pasted(*argv):
        line = ssh_cli.shown([program_in_an_odd_folder, "print_args.py", *argv], platform="win32")
        command = (f'cmd /d /s /c "{line}"' if shell == "cmd"      # a string: cmd reads the line as it is
                   else [shell, "-c", line] if bash else [shell, "-NoProfile", "-NonInteractive", "-Command", line])
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=tmp_path)
        assert result.returncode == 0, (line, result.stderr)
        # PowerShell 7 hands on both `\\` at the end of a folder's name, which changes nothing.
        return [re.sub(r"\\+\Z", r"\\", word) for word in json.loads(result.stdout)]

    assert pasted(*args) == args
    # Names that PowerShell would change: right there, and in Command Prompt ones that don't exist, never another file.
    if shell == "cmd":
        assert " ".join(pasted(*odd)) == " ".join(map(ssh_cli._windows_arg, odd))
    else:
        assert pasted(*odd) == odd


def test_cp_without_host_keys_is_as_before(monkeypatch, home, local_file, copied):
    _use(monkeypatch, _cp_api(ACCESS))
    assert cli.main(["cp", "data.tar", "train-1:/workspace/"]) == 0
    assert copied.argv == ["/usr/bin/scp", "-P", "2222", "--", "data.tar", f"{HANDLE}@{HOST}:/workspace/"]
    assert not _known_hosts(home).exists()


# --- meshive ssh-config --------------------------------------------------------------------------------------------

def test_ssh_config_block_trusts_only_the_reported_keys(monkeypatch, capsys, home, posix_proxy):
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS)}))
    assert cli.main(["ssh-config", "ws", "p-0"]) == 0
    managed = (home / ".ssh" / "meshive_config").read_text()
    assert (f"Host meshive-57e06965\n"
            f"    HostName {HOST}\n"
            f"    Port 2222\n"
            f"    User {HANDLE}\n"
            f"    UserKnownHostsFile {_value(home)}\n"
            f"    StrictHostKeyChecking yes\n"
            f"    CheckHostIP no\n"
            f"Host meshive-57e06965-vscode\n") in managed
    assert _entries(home) == [f"{NAME} {ED25519}", f"{NAME} {RSA}"]
    assert "meshive_known_hosts" in capsys.readouterr().out


def test_ssh_config_keeps_the_strict_lines_while_the_server_reports_no_keys(monkeypatch, home, posix_proxy):
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS)}))
    cli.main(["ssh-config", "ws", "p-0"])
    first = (home / ".ssh" / "meshive_config").read_text()
    _use(monkeypatch, Api())
    assert cli.main(["ssh-config", "ws", "p-0"]) == 0
    assert (home / ".ssh" / "meshive_config").read_text() == first and "StrictHostKeyChecking yes" in first


def test_ssh_config_says_that_the_pod_is_stopped(monkeypatch, capsys, home, posix_proxy):
    """It may start on another machine, and the address written now is then the old one."""
    stopped = (200, {"podName": "p-0", "status": "stopped"})
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS), STATUS: stopped}))
    assert cli.main(["ssh-config", "ws", "p-0"]) == 0
    out = capsys.readouterr().out
    assert "The pod is stopped" in out and "meshive pod-start ws p-0" in out
    assert (home / ".ssh" / "meshive_config").exists()


def test_ssh_config_that_cant_write_says_so_without_a_traceback(monkeypatch, capsys, home, posix_proxy):
    (home / ".ssh").write_text("")              # a file where the folder should be
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, WITH_KEYS)}))
    assert cli.main(["ssh-config", "ws", "p-0"]) == 1
    assert "Error: couldn't write" in capsys.readouterr().err


def test_ssh_config_without_host_keys_writes_the_old_block(monkeypatch, home, posix_proxy):
    _use(monkeypatch, Api())
    assert cli.main(["ssh-config", "ws", "p-0"]) == 0
    assert "UserKnownHostsFile \"" not in (home / ".ssh" / "meshive_config").read_text()
    assert not _known_hosts(home).exists()


def test_a_home_that_cant_lock_doesnt_wait(tmp_path, monkeypatch):
    """Locking that isn't supported at all (some network homes) goes ahead at once instead of retrying for seconds."""
    import errno
    import time

    def unsupported(*_a, **_k):
        raise OSError(errno.ENOLCK, "No locks available")

    if os.name == "nt":
        import msvcrt
        monkeypatch.setattr(msvcrt, "locking", unsupported)
    else:
        import fcntl
        monkeypatch.setattr(fcntl, "flock", unsupported)
    started = time.monotonic()
    assert ssh_cli.write_known_hosts(tmp_path / "meshive_known_hosts", TARGET, [ED25519]) is True
    assert time.monotonic() - started < 2
