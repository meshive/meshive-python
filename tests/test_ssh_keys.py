"""SSH with the account's own key: the SDK calls (ssh-keys, ssh-access), `meshive ssh` connecting with the key,
`meshive ssh-key`, and `meshive ssh-config` writing ~/.ssh/meshive_config."""
import asyncio
import importlib
import io
import json
import ntpath
import os
import posixpath
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import httpx
import pytest

import meshive
from meshive import ConflictError, NotFoundError, ResourceAction, SshKey, SshKeyAccess
from meshive.cli import _ssh as ssh_cli
from tests.test_sdk import async_client, isolate_config_dir, sync_client  # noqa: F401  (autouse fixture)

cli = importlib.import_module("meshive.cli.main")

PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBm6pCmnsNkTXYH6oPx0bXVZsJwQq0Qq1L4e1n9cW3pD me@laptop"
PRIVATE = ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
           "-----END OPENSSH PRIVATE KEY-----\n")
KEY_ROW = {"id": 7, "name": "laptop", "keyType": "ssh-ed25519", "fingerprint": "SHA256:abcDEF012+/xyz",
           "createdAt": "2026-12-01T10:00:00Z"}
HANDLE = "p-57e06965fb0c3c0f"
HOST = "m-123.machine.gpu-dev.meshive.ai"
ACCESS = {"host": HOST, "port": 2222, "handle": HANDLE, "alias": "meshive-57e06965",
          "keyAccess": {"enabled": True, "nodeReady": True, "userKeyCount": 2}, "tools": True,
          "sshCommand": f"ssh -p 2222 {HANDLE}@{HOST}", "configBlock": "Host meshive-57e06965\n",
          "innerConfigBlock": "Host meshive-57e06965-vscode\n"}
PASSWORD = {"password": "pw-123", "sshUrl": "ssh -p 2222 gateway@m.example", "sshWebUrl": "https://m.example/",
            "expiredAt": 4_000_000_000}
OLD_SERVER = (404, {"detail": "Not Found"})
ACCESS_PATH, KEYS_PATH, PASSWORD_PATH = "/v1/sdk/pods/p-0/ssh-access", "/v1/sdk/ssh-keys", "/v1/sdk/pods/p-0/ssh"
POD_PATH = "/v1/sdk/pods/p-0"
POD = {"podName": "p-0", "namespaceName": "ws", "userAlias": "mine", "status": "running", "rentalType": "demand"}
STATUS = ("GET", POD_PATH)   # `meshive ssh` reads the pod's status before anything else


class Api:
    """MockTransport handler: one answer per (method, path), every request recorded."""

    def __init__(self, routes=None):
        self.routes = {("GET", ACCESS_PATH): (200, ACCESS), ("POST", PASSWORD_PATH): (200, PASSWORD),
                       ("GET", POD_PATH): (200, POD),
                       ("GET", KEYS_PATH): (200, [KEY_ROW]), ("POST", KEYS_PATH): (201, KEY_ROW),
                       ("DELETE", KEYS_PATH + "/7"): (200, {"title": "Success", "message": "SSH key deleted."}),
                       **(routes or {})}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, request.url.path)
        if key not in self.routes:
            raise AssertionError(f"unexpected {request.method} {request.url}")
        status, body = self.routes[key]
        return httpx.Response(status, json=body)

    def paths(self) -> list[tuple[str, str]]:
        return [(r.method, r.url.path) for r in self.requests]


# =================================================================================================
# SDK
# =================================================================================================

def test_list_add_delete_keys_sync():
    api = Api()
    client = sync_client(api)
    keys = client.list_ssh_keys()
    assert keys == [SshKey(id=7, name="laptop", key_type="ssh-ed25519", fingerprint="SHA256:abcDEF012+/xyz",
                           created_at=keys[0].created_at, raw=KEY_ROW)]
    assert keys[0].created_at.isoformat() == "2026-12-01T10:00:00+00:00"

    added = client.add_ssh_key(PUB + "\n", "laptop")
    post = api.requests[-1]
    assert (post.method, post.url.path) == ("POST", KEYS_PATH)
    assert json.loads(post.content) == {"publicKey": PUB, "name": "laptop"}
    assert post.headers.get("Idempotency-Key")
    assert added.id == 7 and added.fingerprint == "SHA256:abcDEF012+/xyz" and added.replayed is False

    client.add_ssh_key(PUB)
    assert json.loads(api.requests[-1].content) == {"publicKey": PUB}   # no name: the server uses the key's comment

    removed = client.delete_ssh_key(7)
    delete = api.requests[-1]
    assert (delete.method, delete.url.path) == ("DELETE", KEYS_PATH + "/7")
    assert delete.headers.get("Idempotency-Key")
    assert isinstance(removed, ResourceAction)
    assert (removed.resource, removed.id, removed.action) == ("ssh_key", "7", "delete")


def test_list_add_delete_keys_async():
    async def run():
        api = Api()
        client = async_client(api)
        keys = await client.list_ssh_keys()
        added = await client.add_ssh_key(PUB, name="laptop")
        removed = await client.delete_ssh_key("7")
        connection = await client.get_ssh_connection("p-0", "ws")
        await client.close()
        return api, keys, added, removed, connection

    api, keys, added, removed, connection = asyncio.run(run())
    assert [k.id for k in keys] == [7] and added.name == "laptop"
    assert json.loads(api.requests[1].content) == {"publicKey": PUB, "name": "laptop"}
    assert api.requests[1].headers.get("Idempotency-Key") and api.requests[2].headers.get("Idempotency-Key")
    assert (removed.resource, removed.id) == ("ssh_key", "7")
    assert connection.handle == HANDLE and connection.key_access.ready
    assert api.requests[3].url.params["workspace"] == "ws"


@pytest.mark.parametrize("text", [PRIVATE, "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----",
                                  "PuTTY-User-Key-File-3: ssh-ed25519\nEncryption: none\nPrivate-Lines: 1\nAAAA"])
def test_add_refuses_a_private_key_before_sending(text):
    api = Api()
    with pytest.raises(ValueError, match="private key"):
        sync_client(api).add_ssh_key(text)
    assert api.requests == []


@pytest.mark.parametrize("text", ["", "   ", PUB + "\n" + PUB, PUB + "\rProxyCommand x", None, 5])
def test_add_refuses_what_isnt_one_line(text):
    api = Api()
    with pytest.raises(ValueError):
        sync_client(api).add_ssh_key(text)
    assert api.requests == []


def test_delete_needs_an_id_or_a_name():
    api = Api()
    for bad in (" ", "..", True, -1):
        with pytest.raises(ValueError):
            sync_client(api).delete_ssh_key(bad)
    assert api.requests == []


def test_get_ssh_connection_parses_every_field():
    api = Api()
    connection = sync_client(api).get_ssh_connection("p-0", "ws")
    assert api.requests[0].url.path == ACCESS_PATH and api.requests[0].url.params["workspace"] == "ws"
    assert (connection.host, connection.port, connection.handle, connection.alias) == (HOST, 2222, HANDLE,
                                                                                       "meshive-57e06965")
    assert connection.key_access == SshKeyAccess(enabled=True, node_ready=True, user_key_count=2)
    assert connection.tools is True and connection.ssh_command == ACCESS["sshCommand"]
    assert connection.config_block == ACCESS["configBlock"]
    assert connection.inner_config_block == ACCESS["innerConfigBlock"]


def test_get_ssh_connection_without_key_fields_is_none_not_false():
    data = {"host": HOST, "port": 2222, "handle": None, "alias": "meshive-x"}
    connection = sync_client(Api({("GET", ACCESS_PATH): (200, data)})).get_ssh_connection("p-0", "ws")
    assert connection.key_access is None and connection.tools is None and connection.handle is None
    assert connection.ssh_command is None
    assert SshKeyAccess.from_dict({}) == SshKeyAccess(None, None, None)
    assert not SshKeyAccess(enabled=True, node_ready=True, user_key_count=0).ready
    assert not SshKeyAccess(enabled=True, node_ready=None, user_key_count=3).ready


@pytest.mark.parametrize("call", [lambda c: c.list_ssh_keys(), lambda c: c.add_ssh_key(PUB),
                                  lambda c: c.delete_ssh_key(7), lambda c: c.get_ssh_connection("p-0", "ws")])
def test_an_older_server_says_it_doesnt_support_key_access(call):
    api = Api({k: OLD_SERVER for k in [("GET", ACCESS_PATH), ("GET", KEYS_PATH), ("POST", KEYS_PATH),
                                       ("DELETE", KEYS_PATH + "/7")]})
    with pytest.raises(NotFoundError, match="does not support SSH key access"):
        call(sync_client(api))


def test_a_missing_key_and_a_duplicate_keep_the_servers_answer():
    api = Api({("DELETE", KEYS_PATH + "/7"): (404, {"detail": {"title": "Not Found", "message": "SSH key not found."}}),
               ("POST", KEYS_PATH): (409, {"detail": {"title": "Already Registered",
                                                      "message": "This SSH key is already registered.",
                                                      "code": "ssh_key_already_registered"}})})
    with pytest.raises(NotFoundError, match="SSH key not found"):
        sync_client(api).delete_ssh_key(7)
    with pytest.raises(ConflictError, match="already registered"):
        sync_client(api).add_ssh_key(PUB)


def test_new_models_are_exported():
    for name in ("SshKey", "SshConnection", "SshKeyAccess"):
        assert name in meshive.__all__ and getattr(meshive, name)


# =================================================================================================
# CLI: meshive ssh
# =================================================================================================

@pytest.fixture
def ran(monkeypatch):
    """Records the ssh argv instead of running it; the exit code it returns is `ran.code`."""
    class Ran:
        code = 0
        argv: list[str] | None = None

    def fake_run(argv):
        Ran.argv = argv
        return Ran.code

    monkeypatch.setattr(ssh_cli, "run", fake_run)
    monkeypatch.setattr(ssh_cli, "find_ssh", lambda **kw: "/usr/bin/ssh")
    return Ran


def _use(monkeypatch, api):
    monkeypatch.setattr(cli, "Meshive", lambda *a, **kw: sync_client(api))


def _tty(monkeypatch):
    """A terminal on stdin and stdout. Called in the test body: capsys swaps sys.stdout only when the test starts."""
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)


def test_ssh_on_a_terminal_runs_ssh_with_the_key(monkeypatch, capsys, ran):
    _tty(monkeypatch)
    api = Api()
    _use(monkeypatch, api)
    ran.code = 0
    assert cli.main(["ssh", "ws", "p-0"]) == 0
    assert ran.argv == ["/usr/bin/ssh", "-p", "2222", f"{HANDLE}@{HOST}"]
    assert api.paths() == [STATUS, ("GET", ACCESS_PATH)]          # no password is issued
    assert "pw-123" not in capsys.readouterr().out


def test_ssh_returns_ssh_exit_code(monkeypatch, ran):
    _tty(monkeypatch)
    _use(monkeypatch, Api())
    ran.code = 255
    assert cli.main(["ssh", "ws", "p-0"]) == 255


def test_ssh_with_a_command_runs_it_without_a_terminal_and_keeps_every_word(monkeypatch, ran):
    api = Api()
    _use(monkeypatch, api)
    ran.code = 3
    assert cli.main(["ssh", "ws", "p-0", "--", "rm", "--", "-rf", "a b"]) == 3
    assert ran.argv == ["/usr/bin/ssh", "-p", "2222", f"{HANDLE}@{HOST}", "--", "rm", "--", "-rf", "a b"]
    assert api.paths() == [STATUS, ("GET", ACCESS_PATH)]


def test_ssh_options_between_the_pod_and_the_command(monkeypatch, ran):
    _use(monkeypatch, Api())
    assert cli.main(["ssh", "ws", "p-0", "-o", "json", "--timeout", "5", "--", "ls", "-la"]) == 0
    assert ran.argv[-3:] == ["--", "ls", "-la"]


@pytest.mark.parametrize("access, reason", [
    ({**ACCESS, "keyAccess": {"enabled": False, "nodeReady": True, "userKeyCount": 2}}, "isn't available"),
    ({**ACCESS, "keyAccess": {"enabled": True, "nodeReady": False, "userKeyCount": 2}}, "machine doesn't take"),
    ({**ACCESS, "keyAccess": {"enabled": True, "nodeReady": True, "userKeyCount": 0}}, "no SSH key"),
    ({**ACCESS, "handle": None, "keyAccess": {"enabled": False, "nodeReady": True, "userKeyCount": 2}},
     "can't be reached with an SSH key"),
    ({k: v for k, v in ACCESS.items() if k != "keyAccess"}, "isn't available"),
    ({**ACCESS, "host": "-oProxyCommand=touch /tmp/x"}, "doesn't accept"),
    ({**ACCESS, "host": HOST + "\n    ProxyCommand touch /tmp/x"}, "doesn't accept"),
    ({**ACCESS, "host": "a b"}, "doesn't accept"),
    ({**ACCESS, "handle": "root"}, "doesn't accept"),
    ({**ACCESS, "port": "22 -oX"}, "doesn't accept"),
    ({**ACCESS, "alias": "meshive-x\nHost *"}, "doesn't accept"),
])
def test_ssh_falls_back_to_the_password_with_one_line_why(monkeypatch, capsys, ran, access, reason):
    _tty(monkeypatch)
    api = Api({("GET", ACCESS_PATH): (200, access)})
    _use(monkeypatch, api)
    assert cli.main(["ssh", "ws", "p-0"]) == 0
    assert ran.argv is None
    captured = capsys.readouterr()
    assert "pw-123" in captured.out
    assert reason in captured.err and "one-time password" in captured.err
    assert api.paths() == [STATUS, ("GET", ACCESS_PATH), ("POST", PASSWORD_PATH)]


def test_ssh_falls_back_on_an_older_server(monkeypatch, capsys, ran):
    _tty(monkeypatch)
    api = Api({("GET", ACCESS_PATH): OLD_SERVER})
    _use(monkeypatch, api)
    assert cli.main(["ssh", "ws", "p-0"]) == 0
    assert ran.argv is None and "pw-123" in capsys.readouterr().out


def test_ssh_without_an_ssh_client_falls_back(monkeypatch, capsys, ran):
    _tty(monkeypatch)
    monkeypatch.setattr(ssh_cli, "find_ssh", lambda **kw: None)
    _use(monkeypatch, Api())
    assert cli.main(["ssh", "ws", "p-0"]) == 0
    captured = capsys.readouterr()
    assert "pw-123" in captured.out and "OpenSSH" in captured.err


def test_ssh_a_missing_pod_is_an_error_not_a_fallback(monkeypatch, capsys, ran):
    _tty(monkeypatch)
    api = Api({("GET", ACCESS_PATH): (404, {"detail": {"title": "Pod Not Found", "message": "No such pod."}})})
    _use(monkeypatch, api)
    assert cli.main(["ssh", "ws", "p-0"]) == 1
    assert "No such pod" in capsys.readouterr().err and api.paths() == [STATUS, ("GET", ACCESS_PATH)]


def test_ssh_with_a_command_and_no_key_access_runs_nothing(monkeypatch, capsys, ran):
    api = Api({("GET", ACCESS_PATH): (200, {**ACCESS, "keyAccess": {"enabled": True, "nodeReady": True,
                                                                    "userKeyCount": 0}})})
    _use(monkeypatch, api)
    assert cli.main(["ssh", "ws", "p-0", "--", "ls"]) == 1
    assert "The command was not run" in capsys.readouterr().err
    assert ran.argv is None and api.paths() == [STATUS, ("GET", ACCESS_PATH)]   # no password issued for nothing


@pytest.mark.parametrize("argv", [["ssh", "ws", "p-0", "--password"], ["ssh", "ws", "p-0", "-o", "json"],
                                  ["ssh", "ws", "p-0", "-o", "name"]])
def test_ssh_password_and_script_output_keep_the_old_behaviour(monkeypatch, capsys, ran, argv):
    _tty(monkeypatch)
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(argv) == 0
    assert ran.argv is None and api.paths() == [STATUS, ("POST", PASSWORD_PATH)]
    assert "ssh -p 2222 gateway@m.example" in capsys.readouterr().out


def test_ssh_without_a_terminal_keeps_the_old_behaviour(monkeypatch, capsys, ran):
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(["ssh", "ws", "p-0"]) == 0
    assert ran.argv is None and api.paths() == [STATUS, ("POST", PASSWORD_PATH)]


def test_ssh_password_and_a_command_dont_mix(monkeypatch, capsys, ran):
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(["ssh", "ws", "p-0", "--password", "--", "ls"]) == 2
    assert api.requests == [] and ran.argv is None


@pytest.mark.parametrize("status, says", [
    ("stopped", "The pod is stopped, so no one can log in to it. Start it with `meshive pod-start ws p-0`"),
    ("waiting", "The pod is waiting for a machine, so no one can log in to it yet."),
])
@pytest.mark.parametrize("argv, tty", [(["ssh", "ws", "p-0"], True), (["ssh", "ws", "p-0"], False),
                                       (["ssh", "ws", "p-0", "--password"], True),
                                       (["ssh", "ws", "p-0", "-o", "json"], False),
                                       (["ssh", "ws", "p-0", "--", "ls"], False)])
def test_ssh_to_a_pod_without_a_running_container_issues_nothing(monkeypatch, capsys, ran, status, says, argv, tty):
    if tty:
        _tty(monkeypatch)
    api = Api({STATUS: (200, {**POD, "status": status})})
    _use(monkeypatch, api)
    assert cli.main(argv) == 1
    captured = capsys.readouterr()
    assert says in captured.err and "pw-123" not in captured.out + captured.err
    assert "one-time password" not in captured.err and "isn't available" not in captured.err
    assert ran.argv is None and api.paths() == [STATUS]       # no password issued, no ssh run


def test_ssh_a_failed_status_read_keeps_the_login(monkeypatch, capsys, ran):
    api = Api({STATUS: (500, {"detail": "boom"})})
    _use(monkeypatch, api)
    assert cli.main(["ssh", "ws", "p-0", "--password"]) == 0
    assert "pw-123" in capsys.readouterr().out and ("POST", PASSWORD_PATH) in api.paths()


@pytest.mark.parametrize("argv", [["ssh", "ws", "p-0", "extra"], ["ssh", "ws", "p-0", "extra", "--", "ls"]])
def test_ssh_extra_words_without_the_separator_are_refused_as_before(monkeypatch, capsys, ran, argv):
    # Only words after -- are a command for the pod; a stray word stays the usage error (exit 2) it always was.
    api = Api()
    _use(monkeypatch, api)
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    assert "extra" in capsys.readouterr().err
    assert api.requests == [] and ran.argv is None


# =================================================================================================
# CLI: meshive ssh-key
# =================================================================================================

@pytest.fixture
def home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def test_ssh_key_list(monkeypatch, capsys):
    _use(monkeypatch, Api())
    assert cli.main(["ssh-key", "list"]) == 0
    out = capsys.readouterr().out
    assert "laptop" in out and "SHA256:abcDEF012+/xyz" in out and "ssh-ed25519" in out
    assert cli.main(["ssh-key", "list", "-o", "name"]) == 0
    assert capsys.readouterr().out == "7\n"
    assert cli.main(["ssh-key", "list", "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == [KEY_ROW]
    assert cli.main(["ssh-key", "list", "extra"]) == 2


def test_ssh_key_add_reads_the_default_key_and_asks(monkeypatch, capsys, home):
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ecdsa.pub").write_text("ecdsa-sha2-nistp256 AAAAE2Vj me@x\n")
    (home / ".ssh" / "id_rsa.pub").write_text("ssh-rsa AAAAB3 me@x\n")
    api = Api()
    _use(monkeypatch, api)
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert cli.main(["ssh-key", "add", "--name", "work"]) == 0
    assert json.loads(api.requests[-1].content) == {"publicKey": "ecdsa-sha2-nistp256 AAAAE2Vj me@x", "name": "work"}
    captured = capsys.readouterr()
    assert "id_ecdsa.pub" in captured.err and "every pod" in captured.err and "SHA256:abcDEF012" in captured.out


def test_ssh_key_add_declined_or_without_a_terminal_sends_nothing(monkeypatch, tmp_path, non_tty_stdin):
    path = tmp_path / "k.pub"
    path.write_text(PUB + "\n")
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(["ssh-key", "add", str(path)]) == 2
    assert api.requests == []
    assert cli.main(["ssh-key", "add", str(path), "--yes"]) == 0
    assert json.loads(api.requests[-1].content) == {"publicKey": PUB}


@pytest.fixture
def non_tty_stdin(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)


@pytest.mark.parametrize("content", [PRIVATE, PUB + "\n" + PRIVATE])
def test_ssh_key_add_refuses_a_private_key_file(monkeypatch, capsys, tmp_path, content):
    path = tmp_path / "id_ed25519"
    path.write_text(content)
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(["ssh-key", "add", str(path), "--yes"]) == 2
    assert api.requests == [] and "private key" in capsys.readouterr().err


def test_ssh_key_add_from_stdin_and_one_key_only(monkeypatch, capsys):
    api = Api()
    _use(monkeypatch, api)
    monkeypatch.setattr("sys.stdin", io.StringIO("# my key\n" + PUB + "\n"))
    assert cli.main(["ssh-key", "add", "-", "--yes"]) == 0
    assert json.loads(api.requests[-1].content) == {"publicKey": PUB}
    monkeypatch.setattr("sys.stdin", io.StringIO(PUB + "\n" + PUB + "\n"))
    assert cli.main(["ssh-key", "add", "-", "--yes"]) == 2
    assert len(api.requests) == 1


def test_ssh_key_add_with_no_key_anywhere(monkeypatch, capsys, home):
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(["ssh-key", "add", "--yes"]) == 2
    assert "ssh-keygen" in capsys.readouterr().err and api.requests == []


def test_ssh_key_remove(monkeypatch, capsys, non_tty_stdin):
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(["ssh-key", "remove", "7"]) == 2 and api.requests == []
    assert cli.main(["ssh-key", "remove", "7", "--yes"]) == 0
    assert api.paths() == [("DELETE", KEYS_PATH + "/7")]
    assert "removed" in capsys.readouterr().out
    assert cli.main(["ssh-key", "remove", "--yes"]) == 2
    assert len(api.requests) == 1


# =================================================================================================
# CLI: meshive ssh-config
# =================================================================================================

def _section(alias, host=HOST, handle=HANDLE, proxy="ssh"):
    return ssh_cli.render_section(ssh_cli.Target(host=host, port=2222, handle=handle, alias=alias), alias, proxy)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def posix_proxy(monkeypatch):
    monkeypatch.setattr(ssh_cli, "proxy_ssh", lambda **kw: "ssh")


def test_ssh_config_in_a_new_home(monkeypatch, capsys, home, posix_proxy):
    api = Api()
    _use(monkeypatch, api)
    assert cli.main(["ssh-config", "ws", "p-0"]) == 0
    managed = (home / ".ssh" / "meshive_config").read_text()
    assert managed.endswith(_section("meshive-57e06965"))
    assert textwrap.dedent(f"""\
        Host meshive-57e06965
            HostName {HOST}
            Port 2222
            User {HANDLE}
        Host meshive-57e06965-vscode
            ProxyCommand ssh -T meshive-57e06965 meshive-sshd
            StrictHostKeyChecking no
            UserKnownHostsFile /dev/null
            ServerAliveInterval 30
        """) in managed
    assert "IdentitiesOnly" not in managed
    assert (home / ".ssh" / "config").read_bytes() == b"Include meshive_config\n"
    if os.name != "nt":
        assert _mode(home / ".ssh") == 0o700
        assert _mode(home / ".ssh" / "meshive_config") == 0o600 and _mode(home / ".ssh" / "config") == 0o600
    assert "meshive-57e06965-vscode" in capsys.readouterr().out
    assert api.paths() == [("GET", ACCESS_PATH), STATUS]
    assert sorted(p.name for p in (home / ".ssh").iterdir()) == ["config", "meshive_config"]   # no temp files left


@pytest.mark.parametrize("existing", [b"Include meshive_config\nHost *\n  User me\n",
                                      b"# mine\n\n  include   ~/.ssh/meshive_config\nHost x\n  HostName y\n",
                                      b"INCLUDE=meshive_config\r\n"])
def test_ssh_config_leaves_a_config_that_includes_it_alone(monkeypatch, home, posix_proxy, non_tty_stdin, existing):
    (home / ".ssh").mkdir()
    (home / ".ssh" / "config").write_bytes(existing)
    _use(monkeypatch, Api())
    assert cli.main(["ssh-config", "ws", "p-0"]) == 0        # nothing to ask, so no --yes needed
    assert (home / ".ssh" / "config").read_bytes() == existing
    assert "Host meshive-57e06965\n" in (home / ".ssh" / "meshive_config").read_text()


def test_ssh_config_adds_the_include_on_top_and_keeps_every_other_byte(monkeypatch, capsys, home, posix_proxy,
                                                                       non_tty_stdin):
    (home / ".ssh").mkdir()
    config = home / ".ssh" / "config"
    existing = b"\xef\xbb\xbfHost *\r\n    ServerAliveInterval 60\r\n# Include meshive_config (a comment)\r\nHost gh"
    config.write_bytes(existing)
    if os.name != "nt":
        os.chmod(config, 0o644)
    _use(monkeypatch, Api())
    assert cli.main(["ssh-config", "ws", "p-0"]) == 2        # asks first; no terminal and no --yes
    assert config.read_bytes() == existing and not (home / ".ssh" / "meshive_config").exists()
    assert cli.main(["ssh-config", "ws", "p-0", "--yes"]) == 0
    assert config.read_bytes() == b"\xef\xbb\xbfInclude meshive_config\r\n" + existing[3:]
    if os.name != "nt":
        assert _mode(config) == 0o644
    assert cli.main(["ssh-config", "ws", "p-0"]) == 0        # the second time there is nothing to ask
    assert config.read_bytes().count(b"Include meshive_config") == 2   # the added line and the old comment


def test_ssh_config_rewrites_the_same_pod_and_keeps_others(monkeypatch, home, posix_proxy):
    other = _section("meshive-aaaaaaaa", host="m-9.machine.gpu-dev.meshive.ai", handle="p-aaaaaaaaaaaaaaaa")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "meshive_config").write_text("# my note\n" + other + _section("meshive-57e06965"))
    moved = {**ACCESS, "host": "m-456.machine.gpu-dev.meshive.ai"}
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, moved)}))
    assert cli.main(["ssh-config", "ws", "p-0", "--yes"]) == 0
    text = (home / ".ssh" / "meshive_config").read_text()
    assert text.count(f"# BEGIN meshive pod {HANDLE}") == 1
    assert "HostName m-456.machine.gpu-dev.meshive.ai" in text and f"HostName {HOST}" not in text
    assert other in text and "# my note\n" in text
    assert text.count("# Written by `meshive ssh-config`") == 1


def test_ssh_config_keeps_lines_after_a_section_where_they_were():
    # A line after a section belongs to that section's last Host block. Moved to the top of the file it would apply
    # to every host (ssh reads meshive_config from the top level of ~/.ssh/config).
    first = ssh_cli.Target(HOST, 2222, "p-" + "a" * 16, "meshive-aaaaaaaa")
    second = ssh_cli.Target(HOST, 2222, "p-" + "b" * 16, "meshive-bbbbbbbb")
    text, _ = ssh_cli.update_config_text("", first, "ssh")
    text = "# top\n" + text + "    ForwardAgent yes\n"
    added, _ = ssh_cli.update_config_text(text, second, "ssh")
    first_section = ssh_cli.render_section(first, "meshive-aaaaaaaa", "ssh")
    second_section = ssh_cli.render_section(second, "meshive-bbbbbbbb", "ssh")
    assert added.endswith(first_section + "    ForwardAgent yes\n" + second_section)
    assert added.index("# top\n") < added.index(first_section)
    replaced, _ = ssh_cli.update_config_text(added, first, "ssh")    # rewriting that pod keeps the line after it
    assert replaced == added
    unterminated = text[:-len("    ForwardAgent yes\n")].rstrip("\n")    # a file whose last line has no newline
    added, _ = ssh_cli.update_config_text(unterminated, second, "ssh")
    assert added.endswith(first_section + second_section)


def test_ssh_config_alias_taken_by_another_pod(monkeypatch, capsys, home, posix_proxy):
    other = _section("meshive-57e06965", handle="p-57e06965aaaaaaaa")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "meshive_config").write_text(other)
    _use(monkeypatch, Api())
    assert cli.main(["ssh-config", "ws", "p-0", "--yes", "-o", "name"]) == 0
    assert capsys.readouterr().out == "meshive-57e06965fb0c3c0f\n"
    text = (home / ".ssh" / "meshive_config").read_text()
    assert other in text
    assert "Host meshive-57e06965fb0c3c0f\n" in text
    assert "ProxyCommand ssh -T meshive-57e06965fb0c3c0f meshive-sshd" in text


@pytest.mark.parametrize("access", [
    {**ACCESS, "host": HOST + "\nProxyCommand touch /tmp/pwned"},
    {**ACCESS, "host": "-oProxyCommand=touch"},
    {**ACCESS, "alias": "meshive-x ProxyCommand"},
    {**ACCESS, "alias": "*"},
    {**ACCESS, "handle": "p-57e06965fb0c3c0f\n"},
    {**ACCESS, "port": 0},
    {**ACCESS, "port": 70000},
])
def test_ssh_config_refuses_odd_server_values_and_writes_nothing(monkeypatch, capsys, home, posix_proxy, access):
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, access)}))
    assert cli.main(["ssh-config", "ws", "p-0", "--yes"]) == 1
    assert not (home / ".ssh").exists()
    assert "nothing was written" in capsys.readouterr().err


def test_ssh_config_for_a_pod_without_a_handle(monkeypatch, capsys, home):
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, {**ACCESS, "handle": None})}))
    assert cli.main(["ssh-config", "ws", "p-0", "--yes"]) == 1
    assert not (home / ".ssh").exists()


def test_ssh_config_notes_why_the_key_wont_work_yet(monkeypatch, capsys, home, posix_proxy):
    access = {**ACCESS, "keyAccess": {"enabled": True, "nodeReady": True, "userKeyCount": 0}}
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, access)}))
    assert cli.main(["ssh-config", "ws", "p-0"]) == 0
    assert "no SSH key" in capsys.readouterr().out
    _use(monkeypatch, Api({("GET", ACCESS_PATH): (200, {**ACCESS, "tools": False})}))
    assert cli.main(["ssh-config", "ws", "p-0"]) == 0
    assert "Restart it once" in capsys.readouterr().out


def test_ssh_config_refuses_an_unclosed_section(monkeypatch, capsys, home, posix_proxy):
    (home / ".ssh").mkdir()
    broken = f"# BEGIN meshive pod {HANDLE}\nHost meshive-57e06965\n"
    (home / ".ssh" / "meshive_config").write_text(broken)
    _use(monkeypatch, Api())
    assert cli.main(["ssh-config", "ws", "p-0", "--yes"]) == 1
    assert (home / ".ssh" / "meshive_config").read_text() == broken
    assert not (home / ".ssh" / "config").exists()


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_ssh_config_leaves_a_linked_config_alone(monkeypatch, capsys, home, posix_proxy, tmp_path):
    (home / ".ssh").mkdir()
    real = tmp_path / "dotfiles-ssh-config"
    real.write_bytes(b"Host *\n")
    (home / ".ssh" / "config").symlink_to(real)
    _use(monkeypatch, Api())
    assert cli.main(["ssh-config", "ws", "p-0", "--yes"]) == 0
    assert real.read_bytes() == b"Host *\n" and (home / ".ssh" / "config").is_symlink()
    assert "symbolic link" in capsys.readouterr().out


def test_with_include_and_has_include():
    assert ssh_cli.with_include(b"") == b"Include meshive_config\n"
    assert ssh_cli.with_include(b"Host a\n") == b"Include meshive_config\nHost a\n"
    assert ssh_cli.with_include(b"Host a\r\nHost b\n") == b"Include meshive_config\r\nHost a\r\nHost b\n"
    assert not ssh_cli.has_include(b"Include meshive_config_old\n# Include meshive_config\n")
    assert ssh_cli.has_include(b"\xef\xbb\xbfInclude meshive_config\r\n")   # after a byte order mark too


@pytest.mark.parametrize("config", [
    b"Include meshive_config\n",
    b"# mine\n\n  include=~/.ssh/meshive_config\nHost a\n",
    b"Include other \"meshive_config\"\r\nHost a\r\n",
    b"ServerAliveInterval 30\nINCLUDE  meshive_config\n",
])
def test_has_include_counts_a_top_level_include_of_this_file(config):
    assert ssh_cli.has_include(config)


@pytest.mark.parametrize("config", [
    b"Include ~/other/meshive_config\n",          # another file with the same name
    b"Include meshive_config.bak\n",
    b"Host x\n  Include meshive_config\n",        # only applies inside Host x
    b"Host a\n\tInclude \"meshive_config\"\n",
    b"Match host a\nInclude meshive_config\n",
    b"Include \"meshive_config\n",                 # unbalanced quote: ssh refuses the line
])
def test_has_include_ignores_other_files_and_includes_inside_blocks(config):
    assert not ssh_cli.has_include(config)


def test_ssh_config_adds_the_include_when_the_only_one_is_inside_a_host_block(home, monkeypatch, capsys):
    (home / ".ssh").mkdir()
    (home / ".ssh" / "config").write_bytes(b"Host x\n  Include meshive_config\n")
    _use(monkeypatch, Api())
    assert cli.main(["ssh-config", "ws", "p-0", "--yes"]) == 0
    assert (home / ".ssh" / "config").read_bytes() == b"Include meshive_config\nHost x\n  Include meshive_config\n"


# =================================================================================================
# Finding and running ssh
# =================================================================================================

def test_find_ssh():
    linux = {"PATH": "/usr/local/bin:/usr/bin"}
    assert ssh_cli.find_ssh(platform="linux", environ=linux, exists=lambda p: p == "/usr/bin/ssh") == "/usr/bin/ssh"
    assert ssh_cli.find_ssh(platform="linux", environ=linux, exists=lambda p: False) is None
    assert ssh_cli.find_ssh(platform="linux", environ={"PATH": ""}, exists=lambda p: True) is None
    builtin = r"D:\Win\System32\OpenSSH\ssh.exe"
    assert ssh_cli.find_ssh(platform="win32", environ={"SystemRoot": "D:\\Win"},
                            exists=lambda p: p == builtin) == builtin
    assert ssh_cli.find_ssh(platform="win32", environ={},
                            exists=lambda p: p == r"C:\Windows\System32\OpenSSH\ssh.exe") \
        == r"C:\Windows\System32\OpenSSH\ssh.exe"
    assert ssh_cli.find_ssh(platform="win32", environ={"SystemRoot": "D:\\Win"}, exists=lambda p: False) is None
    git = r"C:\Program Files\Git\usr\bin\ssh.exe"
    windows = {"PATH": r'C:\tools;"C:\Program Files\Git\usr\bin";C:\Windows', "SystemRoot": r"C:\Windows"}
    assert ssh_cli.find_ssh(platform="win32", environ=windows, exists=lambda p: p in (git, builtin)) == git


def test_find_ssh_without_path_uses_the_default_search_path_on_posix():
    looked = []
    assert ssh_cli.find_ssh(platform="linux", environ={}, exists=lambda p: looked.append(p) or False) is None
    assert looked == [posixpath.join(folder, "ssh") for folder in os.defpath.split(":") if posixpath.isabs(folder)]
    looked.clear()      # Windows has no such default: only the ssh that ships with Windows is tried
    assert ssh_cli.find_ssh(platform="win32", environ={}, exists=lambda p: looked.append(p) or False) is None
    assert looked == [r"C:\Windows\System32\OpenSSH\ssh.exe"]


def test_find_ssh_never_runs_a_file_from_the_current_directory():
    """A downloaded folder can hold a file called ssh. Only absolute PATH directories are searched, and on Windows
    only ssh.exe, never ssh.cmd or ssh.bat (Windows itself would try the current directory first)."""
    looked = []

    def exists(path):
        looked.append(path)
        return not ntpath.isabs(path) and not posixpath.isabs(path) or path.lower().endswith((".cmd", ".bat"))

    windows = {"PATH": r".;tools;;C:\scripts", "SystemRoot": r"C:\Windows"}
    assert ssh_cli.find_ssh(platform="win32", environ=windows, exists=exists) is None
    assert looked == [r"C:\scripts\ssh.exe", r"C:\Windows\System32\OpenSSH\ssh.exe"]
    looked.clear()
    assert ssh_cli.find_ssh(platform="linux", environ={"PATH": ":.:bin:/usr/bin"}, exists=exists) is None
    assert looked == ["/usr/bin/ssh"]


def test_find_ssh_here(tmp_path, monkeypatch):
    """The same on this machine: an ssh in the current directory is not picked up."""
    for name in ("ssh", "ssh.exe", "ssh.cmd", "ssh.bat"):
        planted = tmp_path / name
        planted.write_text("planted")
        planted.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    found = ssh_cli.find_ssh(environ={"PATH": os.pathsep.join([".", "", str(tmp_path / "nothing")]),
                                      "SystemRoot": str(tmp_path / "nowhere")})
    assert found is None


def test_proxy_ssh_paths():
    assert ssh_cli.proxy_ssh(platform="linux", found="/usr/bin/ssh") == "ssh"
    assert ssh_cli.proxy_ssh(platform="win32", found=None) == "ssh"
    assert ssh_cli.proxy_ssh(platform="win32", found=r"C:\Program Files\Git\usr\bin\ssh.exe") \
        == r'"C:\Program Files\Git\usr\bin\ssh.exe"'
    assert ssh_cli.proxy_ssh(platform="win32", found=r"C:\WINDOWS\System32\OpenSSH\ssh.exe") \
        == r'"C:\WINDOWS\System32\OpenSSH\ssh.exe"'
    for odd in (r"C:\a%b\ssh.exe", 'C:\\a"b\\ssh.exe', "C:\\a\nb\\ssh.exe", r"C:\tools\ssh.bat", r".\ssh.EXE",
                "ssh.exe"):
        assert ssh_cli.proxy_ssh(platform="win32", found=odd) == "ssh"
    section = _section("meshive-57e06965", proxy=r'"C:\Program Files\Git\usr\bin\ssh.exe"')
    assert r'    ProxyCommand "C:\Program Files\Git\usr\bin\ssh.exe" -T meshive-57e06965 meshive-sshd' in section


def test_ssh_argv():
    target = ssh_cli.Target(host=HOST, port=2222, handle=HANDLE, alias="meshive-57e06965")
    assert ssh_cli.ssh_argv("ssh", target, []) == ["ssh", "-p", "2222", f"{HANDLE}@{HOST}"]
    assert ssh_cli.ssh_argv("ssh", target, ["-V"]) == ["ssh", "-p", "2222", f"{HANDLE}@{HOST}", "--", "-V"]


@pytest.mark.skipif(os.name == "nt", reason="the fake ssh is a shell script")
@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_run_hands_over_argv_and_exit_code(tmp_path, platform):
    """`run` with a stand-in ssh: on POSIX it replaces the process (os.execv), on Windows it waits for a child.
    Both are run here in a separate Python process, so the exit code is the one the stand-in returned."""
    record = tmp_path / "argv.txt"
    fake = tmp_path / "ssh"
    fake.write_text(f'#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a" >> "{record}"; done\nexit 7\n')
    fake.chmod(0o755)
    root = str(Path(__file__).resolve().parent.parent)
    argv = [str(fake), "-p", "2222", f"{HANDLE}@{HOST}", "--", "echo", "a b", "$HOME", ";id"]
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from meshive.cli import _ssh; "
            "sys.exit(_ssh.run(sys.argv[3:], platform=sys.argv[2]))")
    result = subprocess.run([sys.executable, "-c", code, root, platform, *argv], timeout=60)
    assert result.returncode == 7
    assert record.read_text().splitlines() == argv[1:]


def test_a_script_on_standard_input_is_not_dropped_silently(monkeypatch, capsys, ran, tmp_path):
    """`meshive ssh ws pod < script.sh` printed a one-time password, ran nothing and reported success."""
    script = tmp_path / "script.sh"
    script.write_text("echo hi")
    api = Api()
    _use(monkeypatch, api)
    with open(script) as file:
        monkeypatch.setattr("sys.stdin", file)
        assert cli.main(["ssh", "ws", "p-0"]) == 2
        assert "meshive ssh ws p-0 -- bash -s < script.sh" in capsys.readouterr().err
        assert ran.argv is None and not [path for path in api.paths() if path[1].endswith("/ssh")]
        assert cli.main(["ssh", "ws", "p-0", "--", "bash", "-s"]) == 0
        assert ran.argv[-3:] == ["--", "bash", "-s"]
        assert cli.main(["ssh", "--password", "ws", "p-0"]) == 0        # asked for: prints it as before


@pytest.mark.parametrize("words", [["d.pub", "--name", "laptop", "-y"], ["--name", "laptop", "-y", "d.pub"],
                                   ["-y", "d.pub", "--name", "laptop"]])
def test_ssh_key_add_takes_its_options_before_or_after_the_file(words):
    """argparse before Python 3.14 refuses an optional word that comes after an option."""
    args = cli._parse(["ssh-key", "add", *words])
    assert (args.action, args.target, args.name, args.yes) == ("add", "d.pub", "laptop", True)


def test_ssh_key_still_refuses_words_it_doesnt_know():
    for words in (["add", "a.pub", "b.pub"], ["add", "--nmae", "x"], ["list", "-x"]):
        with pytest.raises(SystemExit):
            cli._parse(["ssh-key", *words])
