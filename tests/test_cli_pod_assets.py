"""CLI pod-assets: list a pod's input assets, and remove and add some in one change."""
import importlib

import pytest

from meshive.cli import _write as write_cli
from tests.test_pod_assets import CHANGED, INJECTED, POD_ASSETS, ROW
from tests.test_port_locks import Api
from tests.test_sdk import isolate_config_dir, slept, sync_client  # noqa: F401  (autouse fixtures)

cli = importlib.import_module("meshive.cli.main")  # meshive.cli exposes main(), which shadows the module

ASSETS = "/v1/sdk/pods/p-0/assets"
CHANGE = f"{ASSETS}/change"
LIVE = {**ROW, "removal": "live"}
BASE = {**ROW, "connectionId": 44, "assetExternalId": "asset_base", "name": "base", "role": "lora",
        "targetDir": "/models/loras/base", "origin": "deploy", "removal": "restart", "startCommandUses": True}
TWIN = {**LIVE, "connectionId": 45, "role": "lora", "targetDir": "/models/loras/sdxl-base"}


@pytest.fixture
def api(monkeypatch):
    handler = Api({("GET", ASSETS): (200, {**POD_ASSETS, "inputs": [LIVE, BASE]}), ("POST", ASSETS): (202, INJECTED),
                   ("POST", CHANGE): (202, CHANGED),
                   ("DELETE", f"{ASSETS}/41"): (202, {"connectionId": 41, "status": "detaching"}),
                   ("DELETE", f"{ASSETS}/44"): (202, {"connectionId": 44, "status": "released", "transactionId": 88})})
    monkeypatch.setattr(cli, "Meshive", lambda *a, **kw: sync_client(handler))
    monkeypatch.setattr(write_cli.sys.stdin, "isatty", lambda: False, raising=False)
    return handler


def _writes(api):
    return [(m, p) for m, p in api.paths() if m != "GET"]


def test_lists_the_assets_and_how_each_can_be_removed(api, capsys):
    assert cli.main(["pod-assets", "ws", "p-0"]) == 0
    out = capsys.readouterr().out
    assert "41" in out and "sdxl-base" in out and "while it runs" in out and "with a restart (--restart)" in out
    assert "Takes assets as: checkpoint (/models/checkpoints), lora (/models/loras/)" in out
    assert cli.main(["pod-assets", "ws", "p-0", "-o", "name"]) == 0
    assert capsys.readouterr().out.split() == ["41", "44"] and not _writes(api)


@pytest.mark.parametrize("given", ["41", "sdxl-base", "asset_sdxl"])
def test_removes_one_by_id_or_name(api, capsys, given):
    assert cli.main(["pod-assets", "ws", "p-0", "--remove", given]) == 2        # asks first
    assert not _writes(api) and "--yes" in capsys.readouterr().err
    assert cli.main(["pod-assets", "ws", "p-0", "--remove", given, "--yes"]) == 0
    assert _writes(api) == [("DELETE", f"{ASSETS}/41")]
    assert "while the pod runs" in capsys.readouterr().out


def test_a_removal_that_needs_a_restart_is_not_sent_without_it(api, capsys):
    assert cli.main(["pod-assets", "ws", "p-0", "--remove", "base", "--yes"]) == 1
    err = capsys.readouterr().err
    assert "Add --restart" in err and not _writes(api)
    assert cli.main(["pod-assets", "ws", "p-0", "--remove", "base", "--restart", "--yes"]) == 0
    text = capsys.readouterr()
    assert api.sent("DELETE", f"{ASSETS}/44")[0].url.params["restart"] == "true"
    assert "restarts to make the change (transaction 88)" in text.out
    assert "start command names the folder of base" in text.err


def test_the_question_says_what_happens(api, capsys, monkeypatch):
    monkeypatch.setattr(write_cli.sys.stdin, "isatty", lambda: True, raising=False)
    answers = iter(["n\n", "y\n"])
    monkeypatch.setattr(write_cli.sys.stdin, "readline", lambda: next(answers), raising=False)
    argv = ["pod-assets", "ws", "p-0", "--remove", "base", "--add", "asset_new=/models/loras/new", "--restart"]
    assert cli.main(argv) == 2
    err = capsys.readouterr().err
    assert "Remove base and add asset_new on p-0? A running pod restarts once." in err and "billed by size" in err
    assert not _writes(api)
    assert cli.main(argv) == 0
    assert _writes(api) == [("POST", CHANGE)] and api.body("POST", CHANGE)["restart"] is True


def test_failed_rows_and_linked_downloads_can_be_removed_too(api, capsys):
    api.routes[("GET", ASSETS)] = (200, {**POD_ASSETS, "inputs": [
        {**ROW, "connectionStatus": "failed", "removal": None},
        {**BASE, "connectionStatus": "pending", "origin": "injection", "referenceMode": "external", "removal": None}]})
    assert cli.main(["pod-assets", "ws", "p-0"]) == 0
    out = capsys.readouterr().out
    assert "yes (clears the row)" in out and "yes (stops the download)" in out
    assert cli.main(["pod-assets", "ws", "p-0", "--remove", "41", "--yes"]) == 0
    assert "Cleared." in capsys.readouterr().out


def test_remove_and_add_are_one_request(api, capsys):
    assert cli.main(["pod-assets", "ws", "p-0", "--remove", "41", "--add", "asset_new", "--role", "checkpoint",
                     "--yes"]) == 0
    assert _writes(api) == [("POST", CHANGE)]
    assert api.body("POST", CHANGE) == {"remove": [41], "add": [{"asset": "asset_new", "role": "checkpoint"}]}
    assert cli.main(["pod-assets", "ws", "p-0", "--remove", "41", "--remove", "sdxl-base", "--remove", "44",
                     "--restart", "--yes"]) == 0
    assert api.body("POST", CHANGE) == {"remove": [41, 44], "restart": True}    # the same row named twice goes once


def test_add_takes_the_role_from_the_folder(api, capsys):
    assert cli.main(["pod-assets", "ws", "p-0", "--add", "asset_l=/models/loras/style", "--yes"]) == 0
    assert _writes(api) == [("POST", ASSETS)]
    assert api.body("POST", ASSETS) == {"asset": "asset_l", "role": "lora", "targetDir": "/models/loras/style"}
    assert cli.main(["pod-assets", "ws", "p-0", "--add", "asset_l", "--yes"]) == 2     # two input folders
    assert "--role" in capsys.readouterr().err


def test_usage_errors_change_nothing(api, capsys):
    api.routes[("GET", ASSETS)] = (200, {**POD_ASSETS, "inputs": [LIVE, TWIN]})
    for argv, text in ((["--remove", "nope"], "no input asset 'nope'"),
                       (["--remove", "sdxl-base"], "pass one of the IDs 41, 45"),
                       (["--restart"], "--restart with --add or --remove"), (["--role", "lora"], "--role goes with"),
                       (["--role", "lora", "--remove", "41"], "--role goes with --add")):
        assert cli.main(["pod-assets", "ws", "p-0", *argv, "--yes"]) == 2, argv
        assert text in capsys.readouterr().err
    assert not _writes(api)
