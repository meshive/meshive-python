"""What the console tells people about a pod, its folders and the account, read from the same answers."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import meshive
from meshive import (Credit, Pod, PodMetrics, SharedModel, Storage, TaskEstimate, WatchedFolders, pod_deletion_notes,
                     pod_move_notes, pod_stop_notes)
from meshive.models import DiskHealthIssue, PreviousRun, WorkspaceBilling


def ago(**kw) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


def pod(**over) -> Pod:
    return Pod.from_dict({"podName": "p-0", "namespaceName": "ws", "userAlias": "trainer", "status": "running",
                          "rentalType": "demand", "pricePerHour": "0.69", "isMaintenance": False, **over})


def test_pod_says_what_it_runs_on_and_runs():
    p = pod(machine={"machineId": "m-1"}, userRequested={"memoryMiB": 49152},
            request={"gpu": {"model": "RTX 5090", "number": 2, "vram": 32, "minCuda": "12.8"}, "cpu": {"core": 12.0}},
            template={"image": "org/app:1", "command": ["/bin/sh", "-c", "exec run"], "args": [], "envs": [
                {"key": "TOKEN", "value": "{{secret:API}}", "isSecret": True, "secretRef": {"kind": "secret", "name": "API", "missing": True}},
                {"key": "MODE", "value": "fast", "isBase": True}]})
    assert (p.gpu_model, p.gpu_count, p.gpu_vram_gb, p.vcpu, p.ram_gib, p.min_cuda, p.machine_id) == (
        "RTX 5090", 2, 32, 12.0, 48.0, "12.8", "m-1")
    assert (p.image, p.command, p.args) == ("org/app:1", ["/bin/sh", "-c", "exec run"], [])
    token, mode = p.envs
    assert token.secret and token.secret_ref.missing and mode.from_template
    assert "fast" not in repr(p.envs) and not hasattr(mode, "value")


def test_cpu_pod_and_old_server_values_are_not_made_up():
    cpu = pod(request={"gpu": {"model": "", "number": 0, "vram": 0}, "cpu": {"core": 8}})
    assert (cpu.gpu_model, cpu.gpu_count, cpu.gpu_vram_gb) == (None, 0, None)
    old = pod()
    assert [getattr(old, n) for n in ("gpu_model", "gpu_count", "vcpu", "ram_gib", "image", "command", "envs", "uploader",
                                      "machine_offline", "disk_move", "original_node_removed_at")] == [None] * 11


@pytest.mark.parametrize("state, side, seen, started, shown", [           # seen, started: seconds ago
    ("preparing", "platform", 10, 3600, False),          # recovers by itself
    ("preparing", "platform", 120, 180, True),
    ("preparing", "app", 180, 240, False),               # still loading
    ("preparing", "app", 180, 540, True),
    ("interrupted", "app", 180, 9 * 3600, False),        # counts from the break
    ("interrupted", "app", 360, 9 * 3600, True),
    ("ready", "app", 3600, 9 * 3600, False),
])
def test_connect_problem_waits_as_long_as_the_console(state, side, seen, started, shown):
    # The times are taken when the test runs: taken on import, a slow suite would age them past the limits.
    p = pod(containerRunningAt=ago(seconds=started), template={"endpoints": [
        {"userAlias": "ui", "containerPort": 8188, "isExternal": True, "readinessState": state,
         "connectProblem": {"side": side, "since": ago(seconds=seen), "alerted": True}}]})
    found = p.endpoints[0].connect_problem
    assert (found is not None) is shown
    if shown:
        assert found.side == side and found.alerted is True


def test_offline_machine_storage_and_node_removal():
    p = pod(status="unreachable", machineOffline={"since": ago(hours=1), "emailOnReturn": True}, originalNodeRemovedAt=ago(),
            linkedStorages=[{"pvName": "pv-1", "storageType": "nfs", "offlineSince": ago(minutes=5)}])
    assert p.machine_offline.email_on_return and p.machine_offline.since and p.original_node_removed_at
    assert p.linked_storages[0].offline_since is not None


def test_disk_move_is_dropped_once_the_pod_starts():
    move = {"state": "copying", "percent": 41.5, "etaSeconds": 300, "diskRatePerHour": "0.02", "hold": {"pricePerHour": "0.69"}}
    p = pod(status="stopped", diskMove=move)
    assert p.disk_move.active and (p.disk_move.percent, p.disk_move.eta_seconds, p.disk_move.hold_price_per_hour) == (41.5, 300, "0.69")
    assert pod(status="creating", diskMove=move).disk_move is None
    failed = pod(status="stopped", diskMove={"state": "failed", "failure": {"code": "no_room", "message": "No room."}}).disk_move
    assert not failed.active and (failed.failure_code, failed.failure_message) == ("no_room", "No room.")


def folders(**over) -> WatchedFolders:
    return WatchedFolders.from_dict({
        "version": "3:a", "editable": True, "applied": True,
        "outsideFolders": {"allowed": True, "keptOnStop": False, "folderDisk": None},
        "roots": [{"path": "/outputs", "origin": "template", "enabled": True, "outsideStorage": False},
                  {"path": "/data/results", "origin": "user", "enabled": True, "outsideStorage": True},
                  {"path": "/off", "origin": "user", "enabled": False, "outsideStorage": False}], **over})


def report(agent="2.2", **root):
    return {"agent": agent, "paused": "storage_cap", "lastError": "boom", "receivedAt": ago(minutes=1), "roots": [
        {"path": "/outputs", "status": "ok", "pending": 3, "failed": 1, "lastScanAt": ago(minutes=1)},
        {"path": "/data/results/", "status": "rejected", "pending": 2, **root}]}


def test_saved_folders_read_the_uploader_report():
    w = folders(status=report(problems=[{"code": "folder_is_link"}, {"code": "brand_new", "detail": "what it said"}]))
    outputs, results, off = w.folders
    assert (outputs.status, outputs.pending, outputs.failed, outputs.problems) == ("ok", 3, 1, [])
    assert results.problems == [{"code": "folder_is_link", "message": "The folder is a link. Add the folder it points to instead."},
                                {"code": "brand_new", "message": "what it said"}]
    assert (off.status, off.pending, off.problems) == (None, None, None)
    assert (w.pending_files, w.paused, w.last_error) == (5, "storage_cap", "boom") and w.reported_at is not None


def test_pending_counts_of_old_uploaders_are_not_trusted():
    for agent in ("2.1", "uploader/2.1 (x)", None):
        w = folders(status=report(agent=agent))
        assert w.pending_files is None and w.folders[0].pending is None and w.folders[0].failed == 1
    assert folders(status=report(agent="uploader/2.10")).pending_files == 5
    assert folders().pending_files is None and folders().reported_at is None


def test_a_folder_outside_the_storage_is_never_told_to_restart():
    """Restarting empties it: the console says the machine is being waited for, and hides the restart hint."""
    problem = {"problems": [{"code": "outside_data_mounts"}]}
    waiting = folders(restartHint=True, status=report(**problem))
    assert waiting.restart_hint is False
    assert (waiting.folders[1].status, waiting.folders[1].problems[0]["code"]) == ("unavailable", "waiting_for_machine")
    off = folders(restartHint=True, outsideFolders={"allowed": False}, status=report(**problem))
    assert off.restart_hint is True and off.folders[1].problems[0]["code"] == "outside_storage_off"


def test_folders_a_stop_would_empty():
    assert folders().cleared_on_stop == ["/data/results"]
    assert [f.kept_on_stop for f in folders().folders] == [True, False, True]
    disk = {"exists": False, "sizeGib": 2, "pricePerGibMonth": "0.1"}
    being_made = {"allowed": True, "keptOnStop": False, "folderDisk": disk}
    assert folders(outsideFolders=being_made, applied=False).cleared_on_stop == []        # the disk is on its way
    assert folders(outsideFolders=being_made).cleared_on_stop == ["/data/results"]        # no room for one
    assert folders(outsideFolders={"allowed": True, "keptOnStop": True}).cleared_on_stop == []
    old = WatchedFolders.from_dict({"version": "1:a", "roots": [{"path": "/o", "origin": "template"}]})
    assert (old.cleared_on_stop, old.folders[0].outside_storage, old.folders[0].kept_on_stop) == ([], None, None)


def test_system_disk_warning_starts_at_three_quarters():
    def metrics(used):
        return PodMetrics.from_dict({"podName": "p", "ephemeralStorage": {"request": 51200, "usage": used}})
    assert metrics(38000).system_disk_warning is None
    assert metrics(41984).system_disk_warning == (
        "The system disk is 82% full. At 50 GiB the pod restarts and the files on that disk are erased.")
    assert PodMetrics.from_dict({}).system_disk_warning is None


def test_small_fields():
    credit = Credit.from_dict({"creditBalance": -0.48, "creditDepletedAt": ago(days=1), "deletionScheduledAt": ago(days=-6)})
    assert credit.depleted_at < credit.deletion_scheduled_at
    assert Credit.from_dict({}).deletion_scheduled_at is None
    assert TaskEstimate.from_dict({"resources": {"estimated_runtime_compute_cost_usd": "1.38"}}).runtime_cost == "1.38"
    assert TaskEstimate.from_dict({}).runtime_cost is None and TaskEstimate.from_dict({}).disk_price_per_hour is None
    assert TaskEstimate.from_dict({"diskPricePerHourUsd": "0.00312"}).disk_price_per_hour == "0.00312"
    assert SharedModel.from_dict({"apiModelId": "shared/org/m"}).model == "shared/org/m"
    assert SharedModel.from_dict({"apiModelId": "org/m"}).model == "shared/org/m"
    assert (Storage.from_dict({"isMoving": True}).is_moving, Storage.from_dict({}).is_moving) == (True, None)
    assert PreviousRun.from_dict({"logState": "empty", "unavailable": True}).log_state == "empty"
    assert meshive.PodExit.from_dict({"logState": "unreadable"}).log_state == "unreadable"
    issue = DiskHealthIssue.from_dict({"kind": "full", "topPaths": [{"path": "/var/lib/containerd", "bytes": 9}]})
    assert issue.top_paths == [{"path": "/var/lib/containerd", "bytes": 9}] and DiskHealthIssue.from_dict({}).top_paths is None
    billing = WorkspaceBilling.from_dict({"diskMoves": [{"moveId": "m", "date": "2027-01-01", "disks": "0.12", "hold": "0"}]})
    assert str(billing.disk_moves[0].disks) == "0.12" and WorkspaceBilling.from_dict({}).disk_moves is None


DISKS = {"scratchDisks": [{"path": "/workspace", "sizeGib": 4}], "folderDisks": ["/models", "/inputs", "/outputs", "/config"],
         "storageRatePerHour": "0.012"}
LOCAL = {"pvName": "pv-l", "userAlias": "cache", "capacity": 10240, "storageType": "hostPath", "mountPath": "/cache"}


def test_deletion_notes_name_everything_that_goes_and_what_stays_billed():
    notes = pod_deletion_notes(pod(**DISKS, linkedStorages=[LOCAL]), folders(status=report()))
    assert notes == [
        "This erases every file that isn't on attached storage, the ones at /outputs, /workspace, /models and 2 other folders included.",
        "5 files in its saved folders are not uploaded to Assets yet.",
        "Stopping it instead keeps its disks, billed by size.",
        "Its local volume 'cache' (10 GiB) is kept and stays billed until it is deleted."]
    assert pod_deletion_notes(pod(linkedStorages=[LOCAL]), delete_local_storages=["pv-l"]) == [
        "This erases every file that isn't on attached storage."]
    chosen = pod_deletion_notes(pod(linkedStorages=[{**LOCAL, "deleteWithPod": True}]))
    assert chosen[-1].startswith("'cache' (10 GiB) was set to be deleted with the pod when created")
    # a stopped pod's report is from before it stopped
    assert not any("uploaded" in n for n in pod_deletion_notes(pod(status="stopped"), folders(status=report())))


def test_a_broken_uploader_is_said_instead_of_a_count():
    down = pod(uploader={"state": "down", "since": "2027-01-02T03:04:00Z", "notify": False})
    line = "File uploads on this pod stopped at 2027-01-02 03:04 UTC: files saved since then may exist only on its disks."
    assert pod_deletion_notes(down, folders(status=report()))[1:] == [line] and pod_move_notes(down) == [line]
    assert pod_move_notes(pod(uploader={"state": "catching_up", "pendingFiles": 4})) == []


def test_stop_and_restart_notes():
    p = pod(**DISKS, linkedStorages=[{**LOCAL, "storageType": "nfs", "mountPath": "/data"}])
    stop = pod_stop_notes(p)
    assert stop[0] == ("Stopping erases the files outside /outputs, /data, /workspace and 3 other folders: installed "
                       "packages, /root and so on.")
    assert stop[1:] == ["While it is stopped, its disks cost $0.012/hour.",
                        "If its machine has no room when you start it again, it has to start on another one, which deletes the "
                        "files at /outputs, /workspace, /models and 2 other folders."]
    assert pod_stop_notes(p, restart=True) == [stop[0].replace("Stopping", "Restarting")]
    bare = pod_stop_notes(pod())
    assert bare == ["Stopping erases the files on its system disk, and it has no other: installed packages, /root and so on."]
    assert "outside its scratch disk" in pod_stop_notes(pod(hasUnpreservedWorkspace=True))[0]                 # older server


def test_move_notes_offer_the_way_that_keeps_the_files():
    notes = pod_move_notes(pod(status="stopped", **DISKS, linkedStorages=[LOCAL]))
    assert notes[0].startswith("Its local volume 'cache' (10 GiB) stays on the old machine") and "Move everything" in notes[1]
    assert pod_move_notes(pod(status="stopped", rentalType="spot", **DISKS)) == []
    assert pod_move_notes(pod(status="stopped")) == []
