"""The CLI lines for what the console warns about: what a stop or delete loses, why a pod can't be reached, what
disks cost, and when a depleted account's resources go."""
from __future__ import annotations

import importlib
import io
from datetime import datetime, timedelta, timezone

import pytest

from meshive import Credit, Pod, PodAssets, PodMetrics, Storage, Task, TaskEstimate, UploadedAsset, WatchedFolders
from meshive.cli import _write as write_cli
from meshive.exceptions import MeshiveAPIError
from meshive.models import MachineDetail, PreviousRun, ResourceAction

cli = importlib.import_module("meshive.cli.main")      # `meshive.cli.main` is also the name of its function
POD = {"podName": "p-0", "namespaceName": "ws", "userAlias": "trainer", "status": "running", "rentalType": "demand",
       "pricePerHour": "0.69", "storageRatePerHour": "0.012", "scratchDisks": [{"path": "/workspace", "sizeGib": 4}],
       "folderDisks": ["/outputs"]}


def ago(**kw) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


class Client:
    """Just the calls these commands make; `calls` is what was sent."""

    def __init__(self, pod=None, watched=None):
        self.pod, self.watched, self.calls = pod or POD, watched, []

    def get_pod(self, *a):
        self.calls.append("get_pod")
        if isinstance(self.pod, Exception):
            raise self.pod
        return Pod.from_dict(self.pod)

    def get_watched_folders(self, *a):
        self.calls.append("get_watched_folders")
        if self.watched is None:
            raise MeshiveAPIError(404, "no such route")
        return WatchedFolders.from_dict(self.watched)

    def _act(self, name, resource="pod"):
        self.calls.append(name)
        return ResourceAction.from_dict({"podName": "p-0", "action": name}, resource=resource)

    def stop_pod(self, *a):
        return self._act("stop")

    def restart_pod(self, *a):
        return self._act("restart")

    def delete_pod(self, *a, **kw):
        return self._act("delete")

    def stop_task(self, *a, **kw):
        return self._act("stop_task", "task")


@pytest.fixture
def run(monkeypatch, capsys):
    def go(argv, client, answer=None):
        monkeypatch.setattr("sys.stdin", type("In", (io.StringIO,), {"isatty": lambda self: answer is not None})(answer or ""))
        args = cli._parse(argv)
        code = write_cli.HANDLERS[args.command](client, args, getattr(args, "output", None) or "table", False)
        return code, capsys.readouterr()
    return go


PENDING = {"version": "1:a", "roots": [{"path": "/outputs", "origin": "template", "enabled": True}],
           "status": {"agent": "2.2", "roots": [{"path": "/outputs", "status": "ok", "pending": 3}]}}


def test_pod_delete_says_what_is_lost_before_it_asks(run):
    client = Client(watched=PENDING)
    code, out = run(["pod-delete", "ws", "p-0"], client, "n\n")
    assert code == 2 and "delete" not in client.calls
    assert out.err.splitlines() == [
        "This erases every file that isn't on attached storage, the ones at /outputs and /workspace included.",
        "3 files in its saved folders are not uploaded to Assets yet.",
        "Stopping it instead keeps its disks, billed by size.", "Delete pod p-0? [y/N] "]


def test_pod_delete_still_asks_when_the_pod_cannot_be_read_and_yes_reads_nothing(run):
    code, out = run(["pod-delete", "ws", "p-0"], Client(pod=MeshiveAPIError(500, "x")), "y\n")
    assert code == 0 and out.err == "Delete pod p-0? [y/N] "
    client = Client()
    assert run(["pod-delete", "ws", "p-0", "--yes"], client)[0] == 0 and client.calls == ["delete"]


def test_stop_and_restart_say_what_they_erase(run):
    stop = run(["pod-stop", "ws", "p-0"], Client())[1].out
    assert "Stopping erases the files outside /outputs and /workspace" in stop and "its disks cost $0.012/hour" in stop
    restart = run(["pod-restart", "ws", "p-0"], Client())[1].out
    assert "Restarting erases the files outside" in restart and "its disks cost" not in restart
    client = Client()
    assert "erases" not in run(["pod-stop", "ws", "p-0", "-o", "name"], client)[1].out and client.calls == ["stop"]


def test_task_stop_says_what_is_kept(run):
    out = run(["task-stop", "t-1"], Client())[1].out
    assert "It can't be resumed. Only the files already in /outputs are kept" in out


@pytest.mark.parametrize("estimate, asked", [
    ({"maxDurationS": 7200, "resources": {"estimated_runtime_compute_cost_usd": "1.38"}},
     "(about $1.38 if it runs the full 2h, storage billed on top)?"),
    ({"maxDurationS": 7200, "resources": {"estimated_runtime_compute_cost_usd": "1.38"}, "diskPricePerHourUsd": "0.00312"},
     "(about $1.38 if it runs the full 2h, plus $0.003/hr for its disks)?"),
    ({"maxDurationS": 3600, "resources": {}}, "(the price depends on the machine it lands on)?")])
def test_task_submit_asks_with_what_the_full_run_costs(run, estimate, asked):
    client = Client()
    client.estimate_task = lambda *a, **kw: TaskEstimate.from_dict(estimate)
    code, out = run(["task-submit", "ws", "t", "--script-text", "x", "--image", "i", "--cpu-preset", "micro-2c8g"], client, "n\n")
    assert code == 2 and out.err == f"Submit task 't' {asked} [y/N] "


def detail(capsys, **over) -> str:
    cli._print_pod(Pod.from_dict({**POD, **over}), False)
    return capsys.readouterr().out


def test_pod_shows_hardware_disk_price_and_start_command(capsys):
    out = detail(capsys, status="stopped", billingActive=False, userRequested={"memoryMiB": 49152},
                 request={"gpu": {"model": "RTX 5090", "number": 1, "vram": 32}, "cpu": {"core": 12}},
                 template={"image": "org/app:1", "command": ["/bin/sh", "-c", "exec run me"], "envs": [
                     {"key": "TOKEN", "secretRef": {"kind": "secret", "name": "API", "missing": True}}]})
    assert "hardware:  1x RTX 5090 (32 GB), 12 vCPU, 48 GiB RAM\n" in out
    assert "price/hr:  -\ndisks/hr:  $0.012 (also while stopped)\n" in out
    assert "image:     org/app:1\ncommand:   /bin/sh -c 'exec run me'\n" in out
    assert "TOKEN points at a saved secret that was deleted" in out


@pytest.mark.parametrize("fields, said", [
    ({"status": "unreachable", "machineOffline": {"since": None, "emailOnReturn": True}},
     "Its machine is disconnected. Restarting doesn't help: the pod comes back when the machine does, and its owner is emailed then."),
    ({"linkedStorages": [{"pvName": "pv", "userAlias": "data", "offlineSince": "2027-01-02T01:00:00Z"}]}, "Its storage 'data' is offline since 2027-01-02 01:00 UTC"),
    ({"uploader": {"state": "down", "since": None, "notify": True}},
     "Meshive is restarting the uploader. Don't delete the pod or move it to another machine until uploads are back."),
    ({"originalNodeRemovedAt": "2027-01-03T04:00:00Z"}, "Disks left there are deleted at 2027-01-03 04:00 UTC: move the pod or copy its files before then"),
    ({"status": "stopped", "diskMove": {"state": "copying", "percent": 41.5, "etaSeconds": 290}},
     "It is moving to another machine with its disks (42% done, about 5 min left): it can't be started"),
    ({"status": "stopped", "diskMove": {"state": "failed", "failure": {"message": "No room there."}}}, "No room there."),
    ({"containerRunningAt": ago(hours=1), "template": {"endpoints": [
        {"containerPort": 1, "readinessState": "preparing", "connectProblem": {"side": "platform", "since": ago(hours=1)}}]}},
     "blocked by a problem on Meshive's side, not in the pod. Restarting doesn't help.\n"),
    ({"containerRunningAt": ago(hours=1), "template": {"endpoints": [
        {"containerPort": 1, "readinessState": "preparing",
         "connectProblem": {"side": "platform", "since": ago(hours=1), "alerted": True}}]}},
     "Restarting doesn't help. The Meshive team has been alerted."),
    ({"containerRunningAt": ago(hours=1), "template": {"endpoints": [
        {"containerPort": 8188, "userAlias": "ComfyUI", "readinessState": "ready"},
        {"containerPort": 6006, "userAlias": "board", "readinessState": "preparing",
         "connectProblem": {"side": "app", "since": ago(hours=1)}}]}},
     "\nNothing answers on port 6006 (board). Requests reach the pod, so check its logs"),
    ({"status": "stopped", "stopReasonCode": "system_credit_depleted"}, "deleted for good 7 days after that."),
    ({"lastExit": {"summary": "It ended (exit code 1).", "logState": "empty"}}, "it printed nothing"),
])
def test_pod_says_what_is_wrong(capsys, fields, said):
    assert said in detail(capsys, **fields) and said not in detail(capsys)


def test_pods_list_adds_the_disk_price_last_and_shows_a_move(capsys):
    moving = {**POD, "status": "stopped", "billingActive": False, "diskMove": {"state": "copying"}}
    cli._print_pods([Pod.from_dict(moving), Pod.from_dict({**POD, "storageRatePerHour": "0"})], False)
    header, first, second = capsys.readouterr().out.splitlines()[:3]
    assert header.split() == ["NAME", "ID", "STATUS", "RENTAL", "PRICE/HR", "CREATED", "DISKS/HR"]
    assert "moving" in first and first.split()[-1] == "$0.012" and second.split()[-1] == "-"
    cli._print_pods([Pod.from_dict({**POD, "storageRatePerHour": "0"})], False)
    assert "DISKS/HR" not in capsys.readouterr().out


def test_metrics_credit_and_full_machine_disk(capsys):
    cli._print_pod_metrics(PodMetrics.from_dict({"podName": "p", "ephemeralStorage": {"request": 51200, "usage": 41984}}), False)
    assert "The system disk is 82% full. At 50 GiB the pod restarts" in capsys.readouterr().out
    cli._print_credit(Credit.from_dict({"creditBalance": -1, "creditDepletedAt": ago(days=2), "deletionScheduledAt": "2027-01-08T00:00:00Z"}), False)
    assert "deleted for good at 2027-01-08 00:00 UTC (the credit ran out 2 days ago)" in capsys.readouterr().out
    cli._print_credit(Credit.from_dict({"creditBalance": 5}), False)
    assert "deleted" not in capsys.readouterr().out
    issue = {"kind": "full", "device": "/", "value": 92, "topPaths": [{"path": "/var/log", "bytes": 2 * 1024 ** 3}]}
    machine = MachineDetail.from_dict({"machineId": "m", "state": {"diskHealth": {"issues": [issue]}}, "diskHealth": {"issues": [issue]},
                                       "diskWarnings": [issue]})
    lines = cli._full_disk_lines(machine)
    assert lines[-1].startswith("Never delete anything under /var/lib/containerd or /var/lib/kubelet")
    assert lines[0] == "Largest folders: /var/log 2.00 GiB"


def test_watch_table_says_why_a_folder_is_not_saved(run):
    watched = {**PENDING, "editable": True, "applied": True, "outsideFolders": {"allowed": True, "keptOnStop": False},
               "status": {"agent": "2.2", "paused": "storage_cap", "lastError": "boom", "roots": [
                   {"path": "/outputs", "status": "rejected", "pending": 3, "failed": 1, "problems": [{"code": "folder_is_link"}]}]},
               "roots": [*PENDING["roots"], {"path": "/data", "origin": "user", "enabled": True, "outsideStorage": True}]}
    out = run(["pod-watch", "ws", "p-0"], Client(watched=watched))[1].out
    assert "on, skipped, 3 waiting, 1 failed" in out and "/outputs: The folder is a link." in out
    assert "reached its asset storage limit" in out and "The uploader reported an error: boom" in out
    assert "Stopping the pod now empties /data;" in out


def test_upload_says_what_was_left_out_and_what_went_along(run):
    client = Client()
    asset = UploadedAsset("asset_x", "p", "ready", 10, 2, skipped_env_files=1, tool_folders=[".git"])
    client.upload_asset = lambda *a, **kw: asset
    out = run(["asset-upload", "ws", "."], client)[1].out
    assert "Left out 1 .env file(s)" in out and "Uploaded .git too" in out


def test_previous_run_header_says_why_there_are_no_lines():
    run_ = {"exitCode": 1, "summary": "It ended.", "unavailable": True}
    assert write_cli._previous_run_header(PreviousRun.from_dict({**run_, "logState": "empty"})) == \
        "--- previous run (exit 1: It ended. It printed nothing.) ---"
    assert write_cli._previous_run_header(PreviousRun.from_dict(run_)) == "--- previous run (exit 1: It ended.) ---"


def shown(capsys, **over) -> str:
    cli._print_task(Task.from_dict({"externalId": "task_1", "name": "t", "status": "failed", "pricePerHour": "1", "costSoFar": "0.5",
                                    "totalCost": "1.2", **over}), False)
    return capsys.readouterr().out


def test_task_says_what_it_waits_for_what_is_refunded_and_why_nothing_was_saved(capsys):
    out = shown(capsys, status="pulling", startProgress={"stage": "downloading_image", "freeUntilStart": True})
    assert "Downloading the container image, which can take several minutes for a large one. Nothing is billed until" in out
    out = shown(capsys, status="running", weInitiatedDelete=True, usesEphemeralLv=True, storageRatePerHour="0.003")
    assert "stopping\n             Compute is billed until the task exits." in out
    assert "disks/hr:    $0.003 on top of the costs above" in out
    assert "refunded:    $0.70" in shown(capsys, refundedAmount="0.7", faultClass="platform")
    assert "refund:      It failed on Meshive's side" in shown(capsys, faultClass="platform") and "refund" not in shown(capsys)
    out = shown(capsys, status="succeeded", outputs={"phase": "empty"}, outputInclude=["*.png"])
    assert "outputs:     no output files matched the output filter; only files that match it are saved" in out
    over = {"phase": "partially_saved", "filesSaved": 2000, "filesNotSaved": 431, "filesOverLimit": 431, "filesLimit": 2000}
    assert "The files closest to /outputs were kept: put small files in one archive" in shown(capsys, outputs=over)


def test_pod_assets_say_which_files_are_missing(capsys):
    write_cli._print_pod_assets(PodAssets.from_dict({"inputs": [
        {"connectionId": 1, "name": "lora", "connectionStatus": "active", "failureCause": "unreachable"},
        {"connectionId": 2, "name": "vae", "connectionStatus": "failed", "failureCause": "gone", "failureReason": "404"}]}), False)
    out = capsys.readouterr().out
    assert "active, files missing" in out
    assert "lora: Its files weren't downloaded when the pod last started. The source couldn't be reached" in out
    assert "vae: 404. The files are no longer at the source: use another asset." in out


def test_task_estimate_and_storage_lines(capsys):
    write_cli._print_task_estimate(TaskEstimate.from_dict({"maxDurationS": 3600, "resources": {}, "diskLimitGb": 25}), False)
    assert "25 GiB for installed packages and files outside /outputs and /tmp" in capsys.readouterr().out
    cli._print_storage(Storage.from_dict({"pvName": "pv-1", "isPlatformUpdate": True}), False)
    assert "Meshive is updating the machine this storage is on" in capsys.readouterr().out
