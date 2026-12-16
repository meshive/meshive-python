"""Flexible storage size: a storage that starts small, grows as it fills and is billed at its current size.

Covers the request bodies (storage create/update and a pod's new local volumes), the response fields, and the CLI
flags. Which sizes are allowed and whether flexible storage is offered at all are the server's rules.
"""
import asyncio
import importlib
import json

import pytest

from meshive import _write
from meshive.models import PodStorage, Storage, StorageEstimate, StorageUpdateEstimate
from tests.test_cli_write import STORAGE_UPDATE_ESTIMATE, FakeClient, _last, edit_client, non_tty  # noqa: F401
from tests.test_cli_write import patch_client  # noqa: F401  (autouse)
from tests.test_sdk import async_client, isolate_config_dir, sync_client  # noqa: F401  (autouse fixture)
from tests.test_sdk_write import ESTIMATE, Recorder

cli = importlib.import_module("meshive.cli.main")  # meshive.cli exposes main(), which shadows the module

FLEX_ESTIMATE = {"pricePerHourUsd": "0.001389", "pricePerGbMonthUsd": "0.1", "sizeGb": 10, "storageType": "nfs",
                 "maxSizeGb": 500, "sizeMode": "flexible", "flexibleMaxSizeGb": 200,
                 "note": "Flexible storage starts at 10 GiB and grows as it fills."}


# --- SDK: create ------------------------------------------------------------------------------------------------

def test_create_flexible_storage_sends_no_size():
    rec = Recorder((200, FLEX_ESTIMATE))
    est = sync_client(rec).estimate_storage("grow", workspace="ws", size_mode="flexible", max_size_gb=200)
    assert rec.body() == {"name": "grow", "storageType": "nfs", "encrypted": False, "sizeMode": "flexible",
                          "maxSizeGb": 200}
    # max_size_gb is the node's free space; flexible_max_size_gb is the storage's own cap
    assert (est.size_gb, est.size_mode, est.flexible_max_size_gb, est.max_size_gb) == (10, "flexible", 200, 500)

    rec = Recorder((202, {"name": "grow", "workspace": "ws", "transactionId": 5, "estimate": FLEX_ESTIMATE}))
    created = sync_client(rec).create_storage("grow", workspace="ws", size_mode="Flexible")
    assert rec.body() == {"name": "grow", "storageType": "nfs", "encrypted": False, "sizeMode": "flexible"}
    assert created.estimate.size_mode == "flexible"


def test_fixed_storage_body_is_unchanged():
    """Without size_mode nothing new is sent, so older servers see the same request as before."""
    rec = Recorder((200, {"pricePerHourUsd": "0.01", "sizeGb": 20, "storageType": "nfs", "maxSizeGb": 500}))
    est = sync_client(rec).estimate_storage("data", 20, workspace="ws")
    assert rec.body() == {"name": "data", "sizeGb": 20, "storageType": "nfs", "encrypted": False}
    assert est.size_mode == "fixed" and est.flexible_max_size_gb is None
    sync_client(rec).estimate_storage("data", 20, workspace="ws", size_mode="fixed")
    assert rec.body()["sizeMode"] == "fixed"


@pytest.mark.parametrize("args, kwargs", [
    (("grow", 20), dict(size_mode="flexible")),           # a flexible storage takes no size
    (("data",), dict()),                                  # a fixed one needs it
    (("data", 20), dict(max_size_gb=100)),                # a max size only for flexible
    (("data", 20), dict(size_mode="elastic")),
    (("grow",), dict(size_mode="flexible", max_size_gb=0)),
    (("grow",), dict(size_mode="flexible", max_size_gb="200")),
    (("grow",), dict(size_mode="flexible", max_size_gb=True)),
])
def test_create_shape_errors(args, kwargs):
    rec = Recorder((200, FLEX_ESTIMATE))
    with pytest.raises(ValueError):
        sync_client(rec).estimate_storage(*args, workspace="ws", **kwargs)
    with pytest.raises(ValueError):
        sync_client(rec).create_storage(*args, workspace="ws", **kwargs)
    assert rec.requests == []


def test_async_create_flexible_storage():
    rec = Recorder((202, {"name": "grow", "workspace": "ws", "transactionId": 5, "estimate": FLEX_ESTIMATE}))

    async def run():
        client = async_client(rec)
        await client.estimate_storage("grow", workspace="ws", size_mode="flexible")
        await client.create_storage("grow", workspace="ws", size_mode="flexible", max_size_gb=50)

    asyncio.run(run())
    assert rec.body(0)["sizeMode"] == "flexible" and "sizeGb" not in rec.body(0)
    assert rec.body() == {"name": "grow", "storageType": "nfs", "encrypted": False, "sizeMode": "flexible",
                          "maxSizeGb": 50}


# --- SDK: update ------------------------------------------------------------------------------------------------

def test_update_size_mode_and_max_size():
    rec = Recorder((202, {"pvName": "pv-1", "workspace": "ws", "accepted": True, "transactionId": None,
                          "estimate": {**STORAGE_UPDATE_ESTIMATE, "sizeMode": "flexible", "flexibleMaxSizeGb": 300}}))
    c = sync_client(rec)
    updated = c.update_storage("pv-1", "ws", size_mode="flexible", max_size_gb=300)
    assert rec.body() == {"sizeMode": "flexible", "maxSizeGb": 300}
    assert updated.estimate.size_mode == "flexible" and updated.estimate.flexible_max_size_gb == 300
    # None removes the max size (sent as null); leaving it out keeps the current one
    c.update_storage("pv-1", "ws", max_size_gb=None)
    assert rec.body() == {"maxSizeGb": None}
    c.update_storage("pv-1", "ws", name="data")
    assert rec.body() == {"name": "data"}
    c.estimate_storage_update("pv-1", "ws", size_mode="FIXED")
    assert rec.body() == {"sizeMode": "fixed"}


def test_async_update_size_mode():
    rec = Recorder((202, {"pvName": "pv-1", "workspace": "ws", "accepted": True, "estimate": STORAGE_UPDATE_ESTIMATE}))

    async def run():
        client = async_client(rec)
        await client.estimate_storage_update("pv-1", "ws", max_size_gb=None)
        await client.update_storage("pv-1", "ws", size_mode="flexible")

    asyncio.run(run())
    assert rec.body(0) == {"maxSizeGb": None} and rec.body() == {"sizeMode": "flexible"}


@pytest.mark.parametrize("kwargs", [dict(size_mode="grow"), dict(max_size_gb=0), dict(max_size_gb=1.5)])
def test_update_shape_errors(kwargs):
    rec = Recorder((202, {}))
    with pytest.raises(ValueError):
        sync_client(rec).update_storage("pv-1", "ws", **kwargs)
    assert rec.requests == []


def test_size_against_mode_on_update_is_the_servers_rule():
    """Whether size_gb fits the storage's mode depends on the storage, so the request goes out."""
    rec = Recorder((400, {"detail": {"title": "Flexible Size", "code": "flexible_size_set",
                                     "message": "'data' is flexible: it grows as it fills, so size_gb can't be set."}}))
    with pytest.raises(Exception) as err:
        sync_client(rec).update_storage("pv-1", "ws", size_gb=30)
    assert err.value.raw["detail"]["code"] == "flexible_size_set" and rec.body() == {"sizeGb": 30}


def test_unset_is_not_sent():
    assert _write.storage_update_body(name="a") == {"name": "a"}
    assert repr(_write.UNSET) == "UNSET" and not _write.UNSET


# --- SDK: a pod's new local volumes -----------------------------------------------------------------------------

def test_flexible_local_volume():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 8, "estimate": ESTIMATE}))
    sync_client(rec).create_pod("p", 457, workspace="ws", local_volumes=[
        {"name": "scratch", "mount_path": "/scratch", "size_mode": "flexible", "max_size_gb": 100,
         "delete_with_pod": True},
        {"name": "keys", "mountPath": "/keys", "sizeGb": 10, "deleteWithPod": False}])
    assert rec.body()["localVolumes"] == [
        {"name": "scratch", "mountPath": "/scratch", "sizeMode": "flexible", "maxSizeGb": 100, "deleteWithPod": True},
        {"name": "keys", "mountPath": "/keys", "sizeGb": 10, "deleteWithPod": False}]


@pytest.mark.parametrize("volume", [
    {"name": "s", "mount_path": "/s", "size_mode": "flexible", "size_gb": 20},
    {"name": "s", "mount_path": "/s"},
    {"name": "s", "mount_path": "/s", "size_gb": 20, "max_size_gb": 30},
    {"name": "s", "mount_path": "/s", "size_mode": "flexible", "max_size_gb": -1},
])
def test_local_volume_shape_errors(volume):
    rec = Recorder((202, {}))
    with pytest.raises(ValueError, match="local_volumes"):
        sync_client(rec).create_pod("p", 457, workspace="ws", local_volumes=[volume])
    assert rec.requests == []


# --- Responses --------------------------------------------------------------------------------------------------

def test_storage_fields():
    storage = Storage.from_dict({"pvName": "pv-1", "totalSize": 14643, "sizeMode": "flexible", "maxSizeGb": 200,
                                 "deleteWithPod": True})
    assert (storage.size_mode, storage.max_size_gb, storage.delete_with_pod) == ("flexible", 200, True)
    # older servers send none of them
    old = Storage.from_dict({"pvName": "pv-1"})
    assert (old.size_mode, old.max_size_gb, old.delete_with_pod) == ("fixed", None, False)
    pod_storage = PodStorage.from_dict({"pvName": "pv-1", "capacity": 10240, "sizeMode": "flexible",
                                        "deleteWithPod": True})
    assert (pod_storage.size_mode, pod_storage.max_size_gb, pod_storage.delete_with_pod) == ("flexible", None, True)
    assert PodStorage.from_dict({"pvName": "pv-1"}).size_mode == "fixed"
    assert StorageUpdateEstimate.from_dict({"pvName": "pv-1"}).size_mode is None
    assert StorageEstimate.from_dict({}).size_mode == "fixed"


# --- CLI --------------------------------------------------------------------------------------------------------

@pytest.fixture
def flexible_estimate(monkeypatch):
    def estimate_storage(self, *a, **kw):
        self._rec("estimate_storage", *a, **kw)
        return StorageEstimate.from_dict(dict(FLEX_ESTIMATE))
    monkeypatch.setattr(FakeClient, "estimate_storage", estimate_storage)


def test_cli_storage_create_flexible(capsys, flexible_estimate, non_tty):
    assert cli.main(["storage-create", "ws", "grow", "--flexible", "--max-size", "200", "--estimate"]) == 0
    out = capsys.readouterr().out
    assert "starts at 10 GiB, grows as it fills (up to 200 GiB)" in out and "to start" in out
    name, args, kw = _last("estimate_storage")
    assert args == ("grow", None) and kw["size_mode"] == "flexible" and kw["max_size_gb"] == 200
    assert cli.main(["storage-create", "ws", "grow", "--flexible", "--yes", "-o", "name"]) == 0
    capsys.readouterr()
    name, args, kw = _last("create_storage")
    assert args == ("grow", None) and kw["size_mode"] == "flexible" and kw["max_size_gb"] is None


def test_cli_storage_create_usage_warning(capsys, non_tty):
    assert cli.main(["storage-create", "ws", "data", "--size", "20", "--estimate"]) == 0
    assert "usage_warning" not in _last("estimate_storage")[2]          # the server's default applies
    assert cli.main(["storage-create", "ws", "data", "--size", "20", "--no-usage-warning", "--estimate"]) == 0
    assert _last("estimate_storage")[2]["usage_warning"] is False
    capsys.readouterr()
    with pytest.raises(SystemExit) as exit_:
        cli.main(["storage-create", "ws", "data", "--size", "20", "--usage-warning", "--no-usage-warning"])
    assert exit_.value.code == 2
    capsys.readouterr()


@pytest.mark.parametrize("flags, message", [
    (["--size", "20", "--flexible"], "either --size"),
    ([], "either --size"),
    (["--size", "20", "--max-size", "40"], "only with --flexible"),
])
def test_cli_storage_create_flag_errors(capsys, flags, message):
    assert cli.main(["storage-create", "ws", "grow", *flags, "--estimate"]) == 2
    assert message in capsys.readouterr().err
    assert FakeClient.instances[-1].calls == []


@pytest.mark.parametrize("flags, expected", [
    (["--flexible"], {"size_mode": "flexible"}),
    (["--fixed"], {"size_mode": "fixed"}),
    (["--flexible", "--max-size", "300"], {"size_mode": "flexible", "max_size_gb": 300}),
    (["--no-max-size"], {"max_size_gb": None}),
])
def test_cli_storage_update_size_mode(capsys, edit_client, flags, expected):
    assert cli.main(["storage-update", "ws", "pv-1", *flags, "--yes", "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["transactionId"] == 77
    assert _last("estimate_storage_update")[2] == expected and _last("update_storage")[2] == expected


def test_cli_storage_update_flag_conflicts(capsys, edit_client):
    for flags in (["--flexible", "--fixed"], ["--max-size", "10", "--no-max-size"]):
        with pytest.raises(SystemExit) as exit_:
            cli.main(["storage-update", "ws", "pv-1", *flags])
        assert exit_.value.code == 2
    capsys.readouterr()


@pytest.mark.parametrize("value, expected", [
    ("data:/data:flexible", {"name": "data", "mount_path": "/data", "size_mode": "flexible"}),
    ("data:/data:Flexible/200:encrypted", {"name": "data", "mount_path": "/data", "size_mode": "flexible",
                                           "max_size_gb": 200, "encrypted": True}),
    ("data:/data:20", {"name": "data", "mount_path": "/data", "size_gb": 20}),
])
def test_cli_local_volume_size(value, expected):
    from meshive.cli import _write as cli_write
    assert cli_write._parse_local_volumes([value]) == [expected]


@pytest.mark.parametrize("value", ["data:/data:flexible/", "data:/data:flexible/big", "data:/data:grow"])
def test_cli_local_volume_size_errors(value):
    from meshive.cli import _write as cli_write
    with pytest.raises(ValueError, match="flexible/MAX_GB"):
        cli_write._parse_local_volumes([value])


def test_cli_storage_detail_shows_the_size_mode(capsys):
    from meshive.cli.main import _print_storage, _print_storages
    flexible = Storage.from_dict({"pvName": "pv-1", "userAlias": "data", "totalSize": 14643, "sizeMode": "flexible",
                                  "maxSizeGb": 200, "status": "running"})
    _print_storage(flexible, False)
    assert "size mode: flexible — grows as it fills (up to 200 GiB)" in capsys.readouterr().out
    _print_storage(Storage.from_dict({"pvName": "pv-2", "status": "running"}), False)
    assert "size mode: fixed" in capsys.readouterr().out
    _print_storages([flexible], False)
    assert "(flex)" in capsys.readouterr().out
