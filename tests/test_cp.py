"""`meshive cp`: copying files between this computer and a pod with scp (or sftp) over the account's SSH key."""
import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from meshive.cli import _ssh as ssh_cli
from tests.test_sdk import isolate_config_dir  # noqa: F401  (autouse fixture)
from tests.test_ssh_keys import ACCESS, ACCESS_PATH, HANDLE, HOST, POD, POD_PATH, STATUS, Api, _use

cli = importlib.import_module("meshive.cli.main")

TARGET = ssh_cli.Target(host=HOST, port=2222, handle=HANDLE, alias="meshive-57e06965")
PERSONAL = {"namespaceName": "aaaaaaaaaaaaaaaa", "workspaceName": "Personal", "isPersonal": True}


@pytest.fixture(autouse=True)
def not_in_git_bash(monkeypatch):
    """The tests may be started from Git Bash, which changes what is printed."""
    monkeypatch.delenv("MSYSTEM", raising=False)


@pytest.fixture
def copied(monkeypatch):
    """Records what would run instead of running it. OpenSSH is found at /usr/bin and reports `version`."""
    class Copied:
        code = 0
        argv: list[str] | None = None
        batch: str | None = None
        sources: list[str] | None = None
        version = "OpenSSH_9.6p1 Ubuntu-3ubuntu13.5, OpenSSL 3.0.13 30 Jan 2024"
        versions_read: list[list[str]] = []

    def fake_run(argv, *, sources=()):
        Copied.argv, Copied.sources = argv, list(sources)
        return Copied.code

    def fake_run_with_input(argv, text):
        Copied.argv, Copied.batch = argv, text
        return Copied.code

    real_version = ssh_cli.openssh_version

    def fake_version(ssh, **kw):
        def run_(argv, **kwargs):
            Copied.versions_read.append(argv)
            return subprocess.CompletedProcess(argv, 255, stdout="", stderr=Copied.version + "\n")
        return real_version(ssh, run_=run_)

    Copied.versions_read = []
    monkeypatch.setattr(ssh_cli, "run", fake_run)
    monkeypatch.setattr(ssh_cli, "run_with_input", fake_run_with_input)
    monkeypatch.setattr(ssh_cli, "find_program", lambda name, **kw: f"/usr/bin/{name}")
    monkeypatch.setattr(ssh_cli, "openssh_version", fake_version)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    return Copied


@pytest.fixture
def local_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data.tar").write_bytes(b"x")
    (tmp_path / "dataset").mkdir()
    (tmp_path / "dataset" / "a.txt").write_text("a")
    return tmp_path


# --- Reading the arguments ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("arg, expected", [
    ("ws/p-0:/workspace/", ssh_cli.PodPath("ws", "p-0", "/workspace/")),
    ("p-0:/workspace/a b.txt", ssh_cli.PodPath(None, "p-0", "/workspace/a b.txt")),
    ("my lab/train-1:out", ssh_cli.PodPath("my lab", "train-1", "out")),
    ("ws/p-0:", ssh_cli.PodPath("ws", "p-0", "")),
    ("ws/p-0:/a:b", ssh_cli.PodPath("ws", "p-0", "/a:b")),
    ("c:/x", ssh_cli.PodPath(None, "c", "/x")),             # not Windows: a pod called c
])
def test_pod_paths(arg, expected):
    assert ssh_cli.parse_location(arg, platform="linux") == expected


@pytest.mark.parametrize("arg", ["data.tar", "./a:b", "../a:b", "/tmp/a:b", "~/a:b", "a/b/c:d", "a\\b:c", ".\\x:y"])
def test_local_paths(arg):
    assert ssh_cli.parse_location(arg, platform="linux") is None


@pytest.mark.parametrize("arg", ["C:\\Users\\me\\data.tar", "C:/data.tar", "d:data.tar"])
def test_windows_drives_are_local(arg):
    assert ssh_cli.parse_location(arg, platform="win32") is None


@pytest.mark.parametrize("arg", [":/x", "ws/:/x"])
def test_an_empty_pod_or_workspace_is_refused(arg):
    with pytest.raises(ValueError, match="POD:PATH"):
        ssh_cli.parse_location(arg, platform="linux")


@pytest.mark.parametrize("version, method", [
    ("OpenSSH_9.6p1 Ubuntu-3ubuntu13.5, OpenSSL 3.0.13 30 Jan 2024", "scp"),
    ("OpenSSH_10.0p2, LibreSSL 3.3.6", "scp"),
    ("OpenSSH_for_Windows_9.5p2, LibreSSL 3.8.2", "scp"),
    ("OpenSSH_8.9p1 Ubuntu-3ubuntu0.10, OpenSSL 3.0.2 15 Mar 2022", "scp-s"),
    ("OpenSSH_8.7p1, OpenSSL 3.0.7 1 Nov 2022", "scp-s"),
    ("OpenSSH_for_Windows_8.1p1, LibreSSL 3.0.2", "sftp"),
    ("OpenSSH_7.4p1, OpenSSL 1.0.2k-fips  26 Jan 2017", "sftp"),
    ("something else", "scp"),
])
def test_copy_method_from_the_version(version, method):
    def run_(argv, **kw):
        assert argv == ["/usr/bin/ssh", "-V"]
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr=version + "\n")
    assert ssh_cli.copy_method(ssh_cli.openssh_version("/usr/bin/ssh", run_=run_)) == method


def test_an_ssh_that_cant_run_has_no_version():
    def run_(argv, **kw):
        raise FileNotFoundError(argv[0])
    assert ssh_cli.openssh_version("/nowhere/ssh", run_=run_) is None


def test_sibling():
    assert ssh_cli.sibling("/usr/bin/scp", "ssh") == "/usr/bin/ssh"


def test_sibling_on_windows():
    assert ssh_cli.sibling(r"C:\Windows\System32\OpenSSH\scp.exe", "ssh") == r"C:\Windows\System32\OpenSSH\ssh.exe"


def test_scp_argv():
    win = ssh_cli.scp_argv("scp", TARGET, [r"C:\data.tar", "ab:y"], ["/w/"], upload=True, recursive=False,
                           method="scp", platform="win32")
    assert win[-3:] == [r"C:\data.tar", "./ab:y", f"{HANDLE}@{HOST}:/w/"]
    up = ssh_cli.scp_argv("scp", TARGET, ["a", "-b", "x:y"], ["/workspace/"], upload=True, recursive=True,
                          method="scp", platform="linux")
    assert up == ["scp", "-r", "-P", "2222", "--", "a", "-b", "./x:y", f"{HANDLE}@{HOST}:/workspace/"]
    down = ssh_cli.scp_argv("scp", TARGET, ["."], ["/a", "/b c"], upload=False, recursive=False, method="scp-s")
    assert down == ["scp", "-s", "-P", "2222", "--", f"{HANDLE}@{HOST}:/a", f"{HANDLE}@{HOST}:/b c", "."]


def test_sftp_argv_keeps_the_host_key_question():
    assert ssh_cli.sftp_argv("sftp", TARGET) == ["sftp", "-o", "BatchMode=no", "-P", "2222", "-b", "-", "--",
                                                 f"{HANDLE}@{HOST}"]


def test_sftp_batch(monkeypatch):
    assert ssh_cli.sftp_batch(["data.tar", "-odd", "a*b"], ["/workspace/"], upload=True, recursive=False,
                              progress=True, platform="linux") \
        == 'progress\ncd "/workspace/"\nput "data.tar" "."\nput "./-odd" "."\nput "a*b" "."\n'
    monkeypatch.setattr("os.path.isdir", lambda path: True)
    assert ssh_cli.sftp_batch([r"C:\Users\me\out"], ["/a", ""], upload=False, recursive=True, progress=False,
                              platform="win32") == 'get -r "/a" "C:/Users/me/out"\nget -r "." "C:/Users/me/out"\n'


def test_sftp_copies_several_sources_only_into_a_folder(tmp_path):
    """Each `put` would take the name of a missing folder for the file's, so only the last file would be left."""
    assert ssh_cli.sftp_batch(["a.txt", "runs"], ["/workspace/new"], upload=True, recursive=True, progress=False,
                              platform="linux") == 'cd "/workspace/new"\nput -r "a.txt" "."\nput -r "runs" "."\n'
    into = dict(upload=False, recursive=False, progress=False)
    assert ssh_cli.sftp_batch([str(tmp_path)], ["/a", "/b"], **into).count("get ") == 2
    with pytest.raises(ValueError, match="isn't a folder"):
        ssh_cli.sftp_batch([str(tmp_path / "typo")], ["/a", "/b"], **into)
    assert ssh_cli.sftp_batch([str(tmp_path / "one")], ["/a"], **into).count("get ") == 1


def test_sftp_reads_the_pods_home_folder():
    """sftp starts in the home folder and takes a `~` for a name; scp understands it."""
    into = dict(upload=True, recursive=False, progress=False, platform="linux")
    assert ssh_cli.sftp_batch(["a"], ["~/out/"], **into) == 'put "a" "out/"\n'
    assert ssh_cli.sftp_batch(["a"], ["~"], **into) == ssh_cli.sftp_batch(["a"], ["~/"], **into) == 'put "a" "."\n'


@pytest.mark.parametrize("path", ['a"b', "a\nb", "a\\b"])
def test_sftp_batch_refuses_what_it_cant_quote(path):
    with pytest.raises(ValueError, match="9.0 or newer"):
        ssh_cli.sftp_batch(["x"], [path], upload=True, recursive=False, progress=False, platform="linux")


def test_shown():
    argv = ["scp", "-P", "2222", "--", "my file", f"{HANDLE}@{HOST}:/workspace/"]
    assert ssh_cli.shown(argv, platform="linux") == f"scp -P 2222 -- 'my file' {HANDLE}@{HOST}:/workspace/"
    assert ssh_cli.shown(argv, platform="win32") == f'scp -P 2222 -- "my file" {HANDLE}@{HOST}:/workspace/'
    for program, typed in ((r"C:\Windows\System32\OpenSSH\scp.exe", r"C:\Windows\System32\OpenSSH\scp.exe"),
                           (r"C:\Program Files\Git\usr\bin\scp.exe", r'C:\"Program Files"\Git\usr\bin\scp.exe'),
                           (r"C:/Program Files/Git/usr/bin\scp.exe", r'C:\"Program Files"\Git\usr\bin\scp.exe'),
                           (r"C:\a=b\scp.exe", r'C:\"a=b"\scp.exe'),       # Command Prompt ends a program's name at a =
                           (r"\\server\tools\scp.exe", r"\\server\tools\scp.exe")):
        assert ssh_cli.shown([program, "-P", "2222"], platform="win32") == f"{typed} -P 2222"


# --- The command ---------------------------------------------------------------------------------------------------

def test_upload_runs_scp_with_the_key(monkeypatch, copied, local_file):
    api = Api()
    _use(monkeypatch, api)
    copied.code = 0
    assert cli.main(["cp", "data.tar", "ws/p-0:/workspace/"]) == 0
    assert copied.argv == ["/usr/bin/scp", "-P", "2222", "--", "data.tar", f"{HANDLE}@{HOST}:/workspace/"]
    assert copied.batch is None
    assert api.paths() == [STATUS, ("GET", ACCESS_PATH)]          # nothing is issued: no password
    assert copied.versions_read == [["/usr/bin/ssh", "-V"]]


def test_download_a_folder_and_scps_exit_code(monkeypatch, copied, local_file):
    _use(monkeypatch, Api())
    copied.code = 1
    assert cli.main(["cp", "-r", "ws/p-0:/workspace/out", "ws/p-0:/workspace/log.txt", "."]) == 1
    assert copied.argv == ["/usr/bin/scp", "-r", "-P", "2222", "--", f"{HANDLE}@{HOST}:/workspace/out",
                           f"{HANDLE}@{HOST}:/workspace/log.txt", "."]


def test_the_personal_space_when_the_workspace_is_left_out(monkeypatch, copied, local_file):
    api = Api({("GET", "/v1/sdk/workspaces"): (200, [PERSONAL])})
    _use(monkeypatch, api)
    assert cli.main(["cp", "data.tar", "p-0:"]) == 0
    assert copied.argv[-1] == f"{HANDLE}@{HOST}:"
    assert [r.url.params.get("workspace") for r in api.requests if r.url.path.startswith("/v1/sdk/pods")] \
        == ["aaaaaaaaaaaaaaaa", "aaaaaaaaaaaaaaaa"]


def test_an_old_scp_copies_with_sftp(monkeypatch, copied, local_file):
    copied.version = "OpenSSH_for_Windows_8.1p1, LibreSSL 3.0.2"
    _use(monkeypatch, Api())
    assert cli.main(["cp", "-r", "dataset", "ws/p-0:/workspace/"]) == 0
    assert copied.argv == ["/usr/bin/sftp", "-o", "BatchMode=no", "-P", "2222", "-b", "-", "--", f"{HANDLE}@{HOST}"]
    assert copied.batch == 'put -r "dataset" "/workspace/"\n'


def test_scp_8_7_to_8_9_gets_s(monkeypatch, copied, local_file):
    copied.version = "OpenSSH_8.9p1 Ubuntu-3ubuntu0.10, OpenSSL 3.0.2 15 Mar 2022"
    _use(monkeypatch, Api())
    assert cli.main(["cp", "data.tar", "ws/p-0:/workspace/"]) == 0
    assert copied.argv[:3] == ["/usr/bin/scp", "-s", "-P"]


def test_dry_run_prints_the_command_and_runs_nothing(monkeypatch, capsys, copied, local_file):
    _use(monkeypatch, Api())
    assert cli.main(["cp", "--dry-run", "data.tar", "ws/p-0:/workspace/"]) == 0
    assert copied.argv is None
    assert capsys.readouterr().out.strip() == ssh_cli.shown(
        ["/usr/bin/scp", "-P", "2222", "--", "data.tar", f"{HANDLE}@{HOST}:/workspace/"])


def test_dry_run_with_sftp_prints_its_commands_too(monkeypatch, capsys, copied, local_file):
    copied.version = "OpenSSH_7.4p1, OpenSSL 1.0.2k-fips  26 Jan 2017"
    _use(monkeypatch, Api())
    assert cli.main(["cp", "--dry-run", "ws/p-0:/workspace/out.png", "."]) == 0
    out = capsys.readouterr().out
    assert copied.argv is None and out.strip() == ssh_cli.shown_with_input(
        ["/usr/bin/sftp", "-o", "BatchMode=no", "-P", "2222", "-b", "-", "--", f"{HANDLE}@{HOST}"],
        'get "/workspace/out.png" "."\n')


def test_shown_with_input():
    argv, batch = ["/usr/bin/sftp", "-b", "-", "--", "p@h"], 'put "my file" "/workspace/"\nput "it\'s" "/workspace/"\n'
    windows = ssh_cli.shown_with_input([r"C:\Windows\System32\OpenSSH\sftp.exe", *argv[1:]], batch,
                                       platform="win32").splitlines()
    assert windows[0] == r"C:\Windows\System32\OpenSSH\sftp.exe -b - -- p@h"
    assert windows[1].startswith("# ") and windows[2:] == [f"# {line}" for line in [*batch.splitlines(), "bye"]]
    line = ssh_cli.shown_with_input(argv, batch, platform="linux")
    assert "\n" not in line and line.endswith(" | /usr/bin/sftp -b - -- p@h")
    if os.name != "nt":             # the pasted line gives the program exactly those lines
        line = line.replace("/usr/bin/sftp -b - -- p@h", "cat")
        assert subprocess.run(["sh", "-c", line], capture_output=True, text=True).stdout == batch


@pytest.mark.parametrize("access, says", [
    ({**ACCESS, "keyAccess": {"enabled": True, "nodeReady": True, "userKeyCount": 0}}, "meshive ssh-key add"),
    ({**ACCESS, "keyAccess": {"enabled": True, "nodeReady": False, "userKeyCount": 2}}, "Try again in a few minutes"),
    ({**ACCESS, "keyAccess": {"enabled": False, "nodeReady": True, "userKeyCount": 2}}, "isn't available"),
    ({**ACCESS, "handle": None}, "can't be reached with an SSH key"),
    ({**ACCESS, "tools": False}, "meshive pod-restart ws p-0"),
    ({**ACCESS, "host": "-oProxyCommand=touch /tmp/x"}, "doesn't accept"),
])
def test_why_it_cant_copy(monkeypatch, capsys, copied, local_file, access, says):
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, access)}))
    assert cli.main(["cp", "data.tar", "ws/p-0:/workspace/"]) == 1
    assert copied.argv is None
    err = capsys.readouterr().err
    assert says in err and "pw-" not in err


@pytest.mark.parametrize("status, says", [("stopped", "meshive pod-start ws p-0"), ("waiting", "waiting for a machine")])
def test_a_pod_that_isnt_running(monkeypatch, capsys, copied, local_file, status, says):
    api = Api({("GET", POD_PATH): (200, {**POD, "status": status})})
    _use(monkeypatch, api)
    assert cli.main(["cp", "data.tar", "ws/p-0:/workspace/"]) == 1
    assert says in capsys.readouterr().err and copied.argv is None
    assert api.paths() == [STATUS]


def test_an_older_server(monkeypatch, capsys, copied, local_file):
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (404, {"detail": "Not Found"})}))
    assert cli.main(["cp", "data.tar", "ws/p-0:/workspace/"]) == 1
    assert "doesn't offer SSH key access" in capsys.readouterr().err


def test_no_scp(monkeypatch, capsys, copied, local_file):
    monkeypatch.setattr(ssh_cli, "find_program", lambda name, **kw: None)
    _use(monkeypatch, Api())
    assert cli.main(["cp", "data.tar", "ws/p-0:/workspace/"]) == 1
    assert "No OpenSSH scp" in capsys.readouterr().err and copied.argv is None


@pytest.mark.parametrize("argv, says", [
    (["cp", "missing.bin", "ws/p-0:/workspace/"], "no such file"),
    (["cp", "dataset", "ws/p-0:/workspace/"], "Add -r"),
    (["cp", "photo[12].png", "ws/p-0:/workspace/"], "no such file"),
])
def test_local_sources_are_checked_before_the_server(monkeypatch, capsys, copied, local_file, argv, says):
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(argv) == 1
    assert says in capsys.readouterr().err and api.requests == [] and copied.argv is None


@pytest.mark.parametrize("argv, says", [
    (["cp", "data.tar"], "a source and a destination"),
    (["cp", "data.tar", "copy.tar"], "one side must be a pod"),
    (["cp", "ws/p-0:/a", "ws/p-1:/b"], "from one pod to another"),
    (["cp", "backup-10:30.log", "ws/p-1:/b"], "written ./name"),
    (["cp", "ws/p-0:/a", "ws/p-1:/b", "."], "the same pod"),
    (["cp", "ws/:/a", "."], "POD:PATH"),
])
def test_usage_errors(monkeypatch, capsys, copied, local_file, argv, says):
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(argv) == 2
    assert says in capsys.readouterr().err and api.requests == []


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in sftp is a shell script")
def test_run_with_input_hands_over_the_commands(tmp_path):
    record = tmp_path / "stdin.txt"
    fake = tmp_path / "sftp"
    fake.write_text(f'#!/bin/sh\ncat > "{record}"\nexit 4\n')
    fake.chmod(0o755)
    assert ssh_cli.run_with_input([str(fake)], 'put "a" "b"\n') == 4
    assert record.read_text() == 'put "a" "b"\n'


GIT_PRINTF = r"C:\Program Files\Git\usr\bin\printf.exe"
needs_git = pytest.mark.skipif(not os.path.isfile(GIT_PRINTF), reason="needs Git for Windows")


@needs_git
def test_git_for_windows_programs_get_the_words_as_typed(tmp_path, monkeypatch, capfd):
    """Its ssh and scp expand words themselves, with what is on this computer. Its printf reads its command line the same
    way and shows what arrives."""
    monkeypatch.chdir(tmp_path)
    for name in ("one.log", "two.log", "a1.csv", "a2.csv", "photo1.png", "logs/1.csv", "logs/2.csv", "my data/1.csv"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("")
    (tmp_path / "list").write_text("text of a local file")

    def arrives(*words, sources=()):
        assert ssh_cli.run([GIT_PRINTF, "%s\\0", *words], sources=sources) == 0
        return capfd.readouterr().out.split("\0")[:-1]

    words = ["it's.txt", "a{1,2}.csv", "*.log", "~", "@list", f"{HANDLE}@{HOST}:/w/*.log", "photo[1].png", "(x)", "my file",
             'say "hi"', '{"re": "\\\\d+"}', "a\\\\b c", "pwd\nls", "C:\\x y\\z", "my dir\\", r"\\server\share\photo(1).png",
             "한글.txt", "a=b", "-p", "", "plain"]
    assert arrives(*words) == words
    # A wildcard in a source to copy is for the program: Windows' shells don't expand it.
    sources = ["*.log", r"logs\*.csv", "my data/?.csv", "a{1,2}.csv"]
    assert arrives(*sources, sources=sources) == ["one.log", "two.log", "logs/1.csv", "logs/2.csv", "my data/1.csv",
                                                  "a{1,2}.csv"]


@needs_git
def test_a_word_that_git_for_windows_programs_would_cut_is_refused():
    with pytest.raises(ValueError, match="bash -s"):
        ssh_cli.run([GIT_PRINTF, "x" * 9000])


def test_a_long_command_is_handed_over_in_short_words():
    """Git for Windows' ssh cuts a word after 8,186 characters. ssh puts the words together with spaces again."""
    script = "echo  one two;" * 700
    argv = ssh_cli.ssh_argv("ssh", TARGET, ["sh", "-c", script])
    command = argv[argv.index("--") + 1:]
    assert " ".join(command) == f"sh -c {script}" and max(map(len, command)) < 100
    assert ssh_cli.ssh_argv("ssh", TARGET, ["echo a  b"])[-1] == "echo a  b"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows command lines")
def test_other_windows_programs_get_a_command_line_as_python_writes_it():
    argv = [sys.executable, "-c", "x y", "*.log", "@list", 'say "hi"', "my dir\\"]
    assert ssh_cli._command_line(argv, ["*.log"]) == subprocess.list2cmdline(argv)
    with pytest.raises(ValueError, match="bash -s"):
        ssh_cli._command_line([sys.executable, "x " * 17000])


def test_windows_own_scp_gets_brackets_as_a_name(tmp_path, monkeypatch):
    """It reads local names as patterns: `photo[1].png` would be `photo1.png`."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "photo[1].png").write_text("")
    argv = lambda scp, platform: ssh_cli.scp_argv(scp, TARGET, ["photo[1].png", "new[1].png"], ["/w/"], upload=True,
                                                  recursive=False, method="scp", platform=platform)[-3:-1]
    assert argv(r"C:\Windows\System32\OpenSSH\scp.exe", "win32") == ["photo[[]1].png", "new[1].png"]
    assert argv("/usr/bin/scp", "linux") == ["photo[1].png", "new[1].png"]
    (tmp_path / "msys-2.0.dll").write_text("")
    assert argv(str(tmp_path / "scp.exe"), "win32") == ["photo[1].png", "new[1].png"]


@pytest.mark.parametrize("words, changed", [
    (["ls", "C:/Program Files/Git/workspace"], True), (["x", "--out=C:/Program Files/Git/w"], True),
    (["ls", "/workspace"], False), (["curl", "http://localhost:8000/"], False), (["echo", "a:b"], False),
])
def test_a_path_that_git_bash_changed_is_not_run(monkeypatch, words, changed):
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.delenv("MSYS_NO_PATHCONV", raising=False)
    assert bool(ssh_cli.changed_by_git_bash(words, platform="win32")) is changed
    assert ssh_cli.changed_by_git_bash(words, platform="linux") is None
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    assert ssh_cli.changed_by_git_bash(words, platform="win32") is None


def test_cp_and_ssh_say_what_git_bash_did(monkeypatch, capsys, copied, local_file):
    monkeypatch.setattr(ssh_cli, "in_git_bash", lambda **kw: True)
    api = Api()
    _use(monkeypatch, api)
    for argv in (["cp", "data.tar", "ws\\p-0;C:\\Program Files\\Git\\workspace\\"],
                 ["ssh", "ws", "p-0", "--", "ls", "C:/Program Files/Git/workspace"],
                 ["pod-exec", "ws", "p-0", "--", "ls", "C:/Program Files/Git/workspace"]):
        assert cli.main(argv) == 2
        assert "MSYS_NO_PATHCONV=1" in capsys.readouterr().err
    assert api.requests == [] and copied.argv is None
    assert cli.main(["cp", str(local_file / "data.tar"), "ws/p-0:/workspace/"]) == 0      # a local C:\\ path is fine


def test_cp_says_which_words_are_local_sources(monkeypatch, copied, local_file):
    _use(monkeypatch, Api())
    assert cli.main(["cp", "*.tar", "data.tar", "ws/p-0:/workspace/"]) == 0
    assert copied.sources == ["*.tar", "data.tar"]
    assert cli.main(["cp", "ws/p-0:/workspace/*.log", "."]) == 0
    assert copied.sources == []


def test_a_home_folder_path_that_the_shell_left_is_expanded(monkeypatch, copied, local_file, tmp_path_factory):
    """Command Prompt and PowerShell hand `~/x` to the program as it is, and scp takes the `~` for a folder's name."""
    home = tmp_path_factory.mktemp("home")
    (home / "in home.txt").write_text("x")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    _use(monkeypatch, Api())
    assert cli.main(["cp", "~/in home.txt", "ws/p-0:/workspace/"]) == 0
    assert Path(copied.argv[-2]) == home / "in home.txt"
    assert cli.main(["cp", "ws/p-0:/workspace/a.txt", "~/"]) == 0
    assert copied.argv[-1][-1] == "/" and Path(copied.argv[-1]) == home
    assert cli.main(["cp", "ws/p-0:/workspace/a.txt", "~"]) == 0
    assert Path(copied.argv[-1]) == home


def test_a_name_that_starts_with_a_tilde_is_a_name(monkeypatch, capsys, copied, local_file):
    (local_file / "~draft.txt").write_text("x")
    _use(monkeypatch, Api())
    for name in ("~draft.txt", "./~draft.txt"):
        assert cli.main(["cp", name, "ws/p-0:/workspace/"]) == 0
        assert copied.argv[-2] == name
    assert cli.main(["cp", "~missing.txt", "ws/p-0:/workspace/"]) == 1
    assert "~missing.txt: no such file" in capsys.readouterr().err


def test_find_program_finds_scp_like_ssh():
    builtin = r"C:\Windows\System32\OpenSSH\scp.exe"
    assert ssh_cli.find_program("scp", platform="win32", environ={}, exists=lambda p: p == builtin) == builtin
    assert ssh_cli.find_program("sftp", platform="linux", environ={"PATH": "/usr/bin"},
                                exists=lambda p: p == "/usr/bin/sftp") == "/usr/bin/sftp"
    assert Path(ssh_cli.find_program("scp", platform="linux", environ={"PATH": ".:bin"}, exists=lambda p: True)
                or "none") == Path("none")


def test_sftp_refuses_wildcards_instead_of_copying_nothing():
    """sftp takes `*` inside quotes literally, so on old OpenSSH a wildcard would fail as "not found"."""
    import pytest
    from meshive.cli import _ssh as ssh_cli

    with pytest.raises(ValueError, match="wildcard"):
        ssh_cli.sftp_batch(["."], ["/out/*.png"], upload=False, recursive=False, progress=False, platform="linux")
    with pytest.raises(ValueError, match="wildcard"):
        ssh_cli.sftp_batch(["data?.bin"], ["/workspace"], upload=True, recursive=False, progress=False,
                           platform="win32")
