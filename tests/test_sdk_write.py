"""Write surface — request assembly (path/query/body), Idempotency-Key, retries, new exceptions, headers=, logs."""
import asyncio
import json
import warnings

import httpx
import pytest

from meshive import (
    MeshiveAPIError,
    MeshiveError,
    NotFoundError,
    PermissionDeniedError,
    PodCreationFailedError,
    AsyncMeshive,
    ConflictError,
    InsufficientCreditError,
    Logs,
    Meshive,
    PodCreated,
    PodEstimate,
    ResourceAction,
    StorageCreated,
    TaskSubmitted,
    WaitTimeoutError,
    WorkspaceCreated,
    WorkspaceEstimate,
    AssetImported,
    ListingResult,
    MachineDeleted,
    MaintenanceAction,
    MessageSent,
    MessagesRead,
    PodUpdated,
    RetryResult,
    StorageUpdated,
    WatchedFolders,
    WorkspaceUpdated,
)
from meshive import _client, _write
from tests.test_sdk import (_counting_handler, async_client, isolate_config_dir, slept,  # noqa: F401  (autouse fixtures)
                            preflight_answer, sync_client, with_preflight)

ESTIMATE = {"pricePerHourUsd": "0.068423", "breakdown": {"gpu": "0.068423"}, "resources": {"gpu_model": "RTX 3060"},
            "availability": {"available_gpus": 2}, "template": {"id": 457}, "volumes": [], "note": "Estimated"}


class Recorder:
    """MockTransport handler that records requests and returns preset responses in order. The reads a pod create or
    estimate makes first (the template, the server's capabilities) are answered apart and kept in `reads`, so
    `requests` holds what the test is about."""

    def __init__(self, *responses, template=None, capabilities=None):
        self.requests: list[httpx.Request] = []
        self.reads: list[httpx.Request] = []
        self.responses = list(responses)
        self.template, self.capabilities = template, capabilities

    def __call__(self, request: httpx.Request) -> httpx.Response:
        answer = preflight_answer(request, self.template, self.capabilities)
        if answer is not None:
            self.reads.append(request)
            return answer
        self.requests.append(request)
        status, body = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return httpx.Response(status, json=body)

    @property
    def last(self) -> httpx.Request:
        return self.requests[-1]

    def body(self, index=-1) -> dict:
        return json.loads(self.requests[index].content)


# --- Pods --------------------------------------------------------------------

def test_estimate_pod_builds_request():
    rec = Recorder((200, ESTIMATE))
    est = sync_client(rec).estimate_pod("agent-pod", 457, workspace="ws 1", gpu_model="RTX 3060", gpu_count=2,
                                        gpu_vram_gb=12, rental_type="Spot", vcpu=8, ram_gb=24,
                                        volumes=[("pv-data", "/data"), {"storage": "pv-b", "mount_path": "/b"}],
                                        env={"A": "1", "TOKEN": "x"}, secret_keys=["TOKEN"],
                                        ports=[8888, {"port": 6006, "name": "tb", "external": False}],
                                        command="sleep infinity", max_price_per_hour=0.5)
    assert isinstance(est, PodEstimate) and est.price_per_hour == "0.068423" and est.availability["available_gpus"] == 2
    req = rec.last
    assert req.method == "POST" and req.url.path == "/v1/sdk/pods/estimate" and req.url.params["workspace"] == "ws 1"
    assert "Idempotency-Key" in req.headers
    body = rec.body()
    assert body == {
        "name": "agent-pod", "templateId": 457, "gpuModel": "RTX 3060", "gpuCount": 2, "gpuVramGb": 12,
        "rentalType": "spot", "vcpu": 8, "ramGb": 24,
        "volumes": [{"storage": "pv-data", "mountPath": "/data"}, {"storage": "pv-b", "mountPath": "/b"}],
        "env": {"A": "1", "TOKEN": "x"}, "secretKeys": ["TOKEN"],
        "ports": [{"port": 8888, "external": True, "locked": True},
                  {"port": 6006, "external": False, "name": "tb"}],
        "command": "sleep infinity", "internetPremium": False, "uptimePremium": False, "cpuPremium": False,
        "maxPricePerHourUsd": "0.5",
    }


def test_create_pod_uses_given_idempotency_key_and_parses():
    rec = Recorder((202, {"podName": None, "name": "agent-pod", "workspace": "ws", "accepted": True,
                          "transactionId": 14765, "estimate": ESTIMATE}))
    created = sync_client(rec).create_pod("agent-pod", 457, workspace="ws", idempotency_key="my-key-0001")
    assert isinstance(created, PodCreated) and created.transaction_id == 14765 and created.pod_name is None
    assert created.estimate.price_per_hour == "0.068423"
    assert rec.last.headers["Idempotency-Key"] == "my-key-0001" and rec.last.url.path == "/v1/sdk/pods"
    assert rec.body()["gpuCount"] == 1 and "gpuModel" not in rec.body()   # CPU pod: gpuModel omitted


def test_write_retries_reuse_the_same_idempotency_key(slept):
    rec = Recorder((503, {"detail": {"title": "Scheduling Busy", "message": "busy"}}),
                   (202, {"name": "p", "workspace": "ws", "transactionId": 1, "estimate": ESTIMATE}))
    created = sync_client(rec).create_pod("p", 1, workspace="ws")
    assert created.transaction_id == 1 and len(rec.requests) == 2
    assert rec.requests[0].headers["Idempotency-Key"] == rec.requests[1].headers["Idempotency-Key"]
    assert slept == [0.5]


def test_pod_lifecycle_paths_and_params():
    rec = Recorder((202, {"podName": "p-0", "workspace": "ws", "action": "stop", "accepted": True, "result": 7}))
    c = sync_client(rec)
    action = c.stop_pod("p-0", "ws")
    assert isinstance(action, ResourceAction) and action.resource == "pod" and action.id == "p-0" and action.result == 7
    assert rec.last.url.path == "/v1/sdk/pods/p-0/stop"
    c.start_pod("p-0", "ws", placement="any_node")
    assert rec.last.url.path == "/v1/sdk/pods/p-0/start" and rec.last.url.params["placement"] == "any_node"
    c.restart_pod("p-0", "ws")
    assert rec.last.url.path == "/v1/sdk/pods/p-0/restart"
    c.delete_pod("p-0", "ws", delete_local_storages=["pv-a", " pv-b "])
    assert rec.last.method == "DELETE" and rec.last.url.params["deleteLocalStorages"] == "pv-a,pv-b"
    with pytest.raises(ValueError):
        c.start_pod("p-0", "ws", placement=" ")


@pytest.mark.parametrize("placement", ["same_node", "any_node", "wait_same_node", "wait_any_node"])
def test_start_pod_sends_every_placement(placement):
    rec = Recorder((202, {"podName": "p-0", "workspace": "ws", "action": "start"}))
    sync_client(rec).start_pod("p-0", "ws", placement=f" {placement.upper()} ", allow_data_loss=True)
    assert rec.last.url.params["placement"] == placement and rec.last.url.params["allow_data_loss"] == "true"


def test_start_pod_leaves_unknown_placements_to_the_server():
    """The server owns the list of placements — a value the SDK doesn't know is sent, and the server's 422 comes back."""
    rec = Recorder((422, {"detail": [{"loc": ["query", "placement"], "msg": "Input should be 'same_node', ..."}]}))
    with pytest.raises(MeshiveAPIError) as err:
        sync_client(rec).start_pod("p-0", "ws", placement="next_week")
    assert err.value.status_code == 422 and rec.last.url.params["placement"] == "next_week"


@pytest.mark.parametrize("kwargs", [
    dict(gpu_count=0), dict(gpu_count="2"), dict(gpu_count=True), dict(rental_type="hourly"),
    dict(env={"A": "1"}, secret_keys=["B"]), dict(volumes=[("pv", "data")]), dict(ports=[70000]),
    dict(max_price_per_hour="free"), dict(max_price_per_hour=0), dict(cpu_line=3),
    dict(local_volumes=[("scratch", "/scratch", 20)]),
    dict(local_volumes=[{"mount_path": "/scratch", "size_gb": 20}]),
    dict(local_volumes=[{"name": "scratch", "mount_path": "scratch", "size_gb": 20}]),
    dict(local_volumes=[{"name": "scratch", "mount_path": "/scratch"}]),
    dict(local_volumes=[{"name": "scratch", "mount_path": "/scratch", "size_gb": "20"}]),
    dict(local_volumes=[{"name": "scratch", "mount_path": "/scratch", "size_gb": 20, "usage_warning_threshold": "most"}]),
])
def test_pod_validation_errors(kwargs):
    rec = Recorder((200, ESTIMATE))
    with pytest.raises(ValueError):
        sync_client(rec).estimate_pod("p", 1, workspace="ws", **kwargs)
    assert rec.requests == []


def test_pod_limits_are_left_to_the_server():
    """Only the shape is checked locally — sizes and counts the server may accept go through (it answers with a 400)."""
    rec = Recorder((200, ESTIMATE))
    c = sync_client(rec)
    c.estimate_pod("p", 1, workspace="ws", gpu_model="H100", gpu_count=16)
    assert rec.body()["gpuCount"] == 16
    c.estimate_pod("p", 1, workspace="ws", local_volumes=[{"name": "tiny", "mount_path": "/t", "size_gb": 1,
                                                           "usage_warning_threshold": 5}])
    assert rec.body()["localVolumes"] == [{"name": "tiny", "mountPath": "/t", "sizeGb": 1, "usageWarningThreshold": 5.0}]
    c.estimate_pod("p", 1, workspace="ws", command="x" * 5000)
    assert len(rec.body()["command"]) == 5000


# --- Exceptions --------------------------------------------------------------------

def test_402_and_409_map_to_new_exceptions():
    rec = Recorder((409, {"detail": {"title": "Price Exceeds Cap", "message": "too expensive", "pricePerHourUsd": "0.1"}}))
    with pytest.raises(ConflictError) as exc:
        sync_client(rec).create_pod("p", 1, workspace="ws")
    assert exc.value.title == "Price Exceeds Cap" and exc.value.raw["detail"]["pricePerHourUsd"] == "0.1"
    with pytest.raises(InsufficientCreditError):
        sync_client(Recorder((402, {"detail": {"title": "Insufficient Credit", "message": "top up"}}))).start_pod("p", "ws")


# --- Storage / serving / tasks ---------------------------------------------------------

def test_storage_methods():
    rec = Recorder((202, {"name": "vol", "workspace": "ws", "transactionId": 5, "pvName": None,
                          "estimate": {"pricePerHourUsd": "0.000097", "pricePerGbMonthUsd": "0.07", "sizeGb": 1,
                                       "storageType": "nfs", "diskType": "NVMe", "maxSizeGb": 305}}))
    c = sync_client(rec)
    created = c.create_storage("vol", 1, workspace="ws", storage_type="NFS", encrypted=True)
    assert isinstance(created, StorageCreated) and created.estimate.max_size_gb == 305 and created.transaction_id == 5
    assert created.estimate.disk_type == "NVMe"
    assert rec.body() == {"name": "vol", "sizeGb": 1, "storageType": "nfs", "encrypted": True}   # no diskType/region
    c.delete_storage("pv-1", "ws")
    assert rec.last.method == "DELETE" and rec.last.url.path == "/v1/sdk/storages/pv-1"
    with pytest.raises(ValueError):
        c.estimate_storage("vol", 0, workspace="ws")
    with pytest.raises(ValueError):
        c.estimate_storage("vol", 1, workspace="ws", storage_type=" ")


def test_storage_types_are_left_to_the_server():
    """Which storage types can be created alone is the server's rule: hostPath (any spelling) and unknown types are sent, and the
    server's answer — "Local Storage Not Supported" for hostPath — comes back as it is."""
    rec = Recorder((400, {"detail": {"title": "Local Storage Not Supported",
                                     "message": "Create local storage together with a pod (local_volumes)."}}))
    c = sync_client(rec)
    with pytest.raises(MeshiveAPIError, match="local_volumes") as err:
        c.create_storage("vol", 10, workspace="ws", storage_type="hostpath", encrypted=True)
    assert err.value.title == "Local Storage Not Supported"
    assert rec.body() == {"name": "vol", "sizeGb": 10, "storageType": "hostPath", "encrypted": True}
    with pytest.raises(MeshiveAPIError):
        c.estimate_storage("vol", 10, workspace="ws", storage_type="floppy")
    assert rec.body()["storageType"] == "floppy"


def test_storage_disk_type_and_region_are_deprecated_and_not_sent():
    rec = Recorder((200, {"pricePerHourUsd": "0.0001", "sizeGb": 10, "storageType": "nfs", "diskType": "NVMe"}))
    c = sync_client(rec)
    with pytest.warns(DeprecationWarning, match="disk_type is ignored") as record:
        c.estimate_storage("vol", 10, workspace="ws", disk_type="SSD")
    assert record[0].filename == __file__          # the warning points at the caller, not at the SDK
    with pytest.warns(DeprecationWarning, match="region is ignored"):
        est = c.estimate_storage("vol", 10, workspace="ws", region="KR")
    assert est.disk_type == "NVMe" and not {"diskType", "region"} & rec.body().keys()
    with warnings.catch_warnings():
        warnings.simplefilter("error")             # the defaults (and an explicit NVMe) don't warn
        c.estimate_storage("vol", 10, workspace="ws")
        c.create_storage("vol", 10, workspace="ws", disk_type="nvme", region=None)


def test_serving_methods():
    rec = Recorder((201, {"resource": "serving", "id": "42", "workspace": "ws", "action": "deploy", "result": {"id": 42}}))
    c = sync_client(rec)
    action = c.deploy_serving(5, workspace="ws", price_cap_per_hour="1.5", min_replicas=1, max_replicas=2,
                              autoscale=False, max_context_tokens=8192)
    assert action.resource == "serving" and action.id == "42" and action.action == "deploy"
    assert rec.body() == {"modelRegistrationId": 5, "minReplicas": 1, "maxReplicas": 2, "autoscale": False,
                          "priceCapPerHourUsd": "1.5", "maxContextTokens": 8192, "shareIdleCapacity": False}
    c.scale_serving(42, max_replicas=4)
    assert rec.last.method == "PATCH" and rec.last.url.path == "/v1/sdk/servings/42/scale" and rec.body() == {"maxReplicas": 4}
    c.pause_serving(42, paused=False)
    assert rec.last.url.path == "/v1/sdk/servings/42/pause" and rec.body() == {"paused": False}
    c.delete_serving("42")
    assert rec.last.method == "DELETE" and rec.last.url.path == "/v1/sdk/servings/42"
    with pytest.raises(ValueError):
        c.deploy_serving(5, workspace="ws", price_cap_per_hour=None)
    with pytest.raises(ValueError):
        c.deploy_serving(5, workspace="ws", price_cap_per_hour=1, min_replicas=3, max_replicas=1)
    with pytest.raises(ValueError):
        c.scale_serving(42)


def test_task_methods():
    task = {"externalId": "task_1", "name": "train", "namespaceName": "ws", "status": "queued", "podName": "task-1",
            "image": "python:3.12-slim", "gpuModel": "RTX 3060", "gpuCount": 1, "cpuCores": 4, "ramGb": 12,
            "pricePerHour": "0.068", "costSoFar": "0", "totalCost": "0"}
    rec = Recorder((202, {"task": task, "estimate": {"pricePerHourUsd": "0.068", "maxCostUsd": "0.068", "maxDurationS": 3600,
                                                    "resources": {"gpu_count": 1}}}))
    c = sync_client(rec)
    with pytest.warns(DeprecationWarning, match="no longer have versions"):
        submitted = c.submit_task("train", "print('x', flush=True)", workspace="ws", image="python:3.12-slim",
                                  gpu_model="RTX 3060", env={"HF_TOKEN": "x"}, secret_keys=["HF_TOKEN"], args=["--epochs", "3"],
                                  input_assets=["asset_a", {"asset": "asset_b", "version": 2, "target_dir": "/inputs/b"}],
                                  max_duration=7200)
    assert isinstance(submitted, TaskSubmitted) and submitted.task.task_id == "task_1" and submitted.estimate.max_cost == "0.068"
    body = rec.body()
    assert body["gpuModel"] == "RTX 3060" and "cpuPreset" not in body and body["maxDurationS"] == 7200
    assert body["inputAssets"] == [{"asset": "asset_a"}, {"asset": "asset_b", "targetDir": "/inputs/b"}]   # version isn't sent
    assert body["args"] == ["--epochs", "3"] and body["secretKeys"] == ["HF_TOKEN"]
    c.stop_task("task_1")
    assert rec.last.url.path == "/v1/sdk/tasks/task_1/stop"
    for bad in (dict(), dict(gpu_model="x", cpu_preset="micro-2c8g"), dict(cpu_preset="micro-2c8g", max_duration=60),
                dict(cpu_preset="micro-2c8g", script=" ")):
        kwargs = {"image": "img", **bad}
        script = kwargs.pop("script", "print(1)")
        with pytest.raises(ValueError):
            c.estimate_task("t", script, workspace="ws", **kwargs)
    with pytest.raises(ValueError, match="256 KiB"):   # the limit is 256 × 1024 bytes (KiB, same as the server message)
        c.estimate_task("t", "x" * (256 * 1024 + 1), workspace="ws", image="img", cpu_preset="micro-2c8g")


@pytest.mark.parametrize("seconds,ok", [(899, False), (900, True), (172800, True), (172801, False)])
def test_task_max_duration_limits(seconds, ok):
    rec = Recorder((200, {"maxDurationS": seconds, "resources": {}}))
    kwargs = dict(workspace="ws", image="img", cpu_preset="micro-2c8g", max_duration=seconds)

    async def run_async():
        await async_client(rec).estimate_task("t", "print(1)", **kwargs)

    for call in (lambda: sync_client(rec).estimate_task("t", "print(1)", **kwargs), lambda: asyncio.run(run_async())):
        if ok:
            call()
            assert rec.body()["maxDurationS"] == seconds
        else:
            with pytest.raises(ValueError, match=r"between 900 and 172800 seconds \(15 minutes to 48 hours\)"):
                call()
    assert len(rec.requests) == (2 if ok else 0)


# --- Logs --------------------------------------------------------------------

def test_logs():
    rec = Recorder((200, {"podName": "p-0", "workspace": "ws", "source": "live", "count": 2, "truncated": False,
                          "lines": [{"line": "a", "ts": "2026-09-08T00:00:00Z"}, {"line": "b"}]}))
    c = sync_client(rec)
    logs = c.get_pod_logs("p-0", "ws", tail=50, wait=3, container="main")
    assert isinstance(logs, Logs) and logs.text == "a\nb" and logs.lines[0].ts.startswith("2026") and logs.source == "live"
    assert rec.last.method == "GET" and rec.last.url.path == "/v1/sdk/pods/p-0/logs"
    assert dict(rec.last.url.params) == {"tail": "50", "wait": "3", "container": "main", "workspace": "ws"}
    rec.responses = [(200, {"podName": "task-1", "workspace": "ws", "source": "external", "count": 0, "lines": [],
                            "taskId": "task_1", "finished": True, "nextCursor": 12})]
    logs = c.get_task_logs("task_1", cursor=12)
    assert logs.finished is True and logs.next_cursor == 12 and rec.last.url.params["cursor"] == "12"
    with pytest.raises(ValueError):
        c.get_pod_logs("p-0", "ws", tail=0)
    with pytest.raises(ValueError):
        c.get_pod_logs("p-0", "ws", wait=99)


# --- headers= ------------------------------------------------------------------

def test_custom_headers_are_sent_but_cannot_override_auth():
    rec = Recorder((200, ESTIMATE))
    client = sync_client(rec, headers={"X-Meshive-Client": "claude-code/2.1", "Authorization": "Bearer fake"})
    client.estimate_pod("p", 1, workspace="ws")
    assert rec.last.headers["X-Meshive-Client"] == "claude-code/2.1"
    assert rec.last.headers["Authorization"] == "Bearer meshive_test"
    assert rec.last.headers["User-Agent"].startswith("meshive-python/")


# --- async mirror --------------------------------------------------------------------

def test_async_write_methods_mirror_sync():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 3, "estimate": ESTIMATE}))
    stop = Recorder((202, {"podName": "p-0", "workspace": "ws", "action": "stop"}))

    async def main():
        async with async_client(rec) as c:
            created = await c.create_pod("p", 1, workspace="ws", gpu_model="RTX 3060", idempotency_key="k-1")
        async with async_client(stop) as c:
            action = await c.stop_pod("p-0", "ws")
            logs_rec = Recorder((200, {"podName": "p-0", "workspace": "ws", "source": "none", "count": 0, "lines": []}))
            c._client = httpx.AsyncClient(transport=httpx.MockTransport(logs_rec))
            logs = await c.get_pod_logs("p-0", "ws")
        return created, action, logs

    created, action, logs = asyncio.run(main())
    assert created.transaction_id == 3 and rec.last.headers["Idempotency-Key"] == "k-1"
    assert action.action == "stop" and logs.source == "none"


def test_generated_key_is_available_after_timeout_and_can_be_reused():
    seen = []
    def timeout(req):
        seen.append(req.headers['Idempotency-Key'])
        raise httpx.ReadTimeout('offline', request=req)
    client = sync_client(timeout, max_retries=0)
    with pytest.raises(httpx.ReadTimeout) as err:
        client.stop_task('task_1')
    key = err.value.idempotency_key
    assert key == seen[0] and err.value.operation_method == 'POST' and err.value.operation_path == '/tasks/task_1/stop'
    with pytest.raises(httpx.ReadTimeout):
        client.stop_task('task_1', idempotency_key=key)
    assert seen == [key, key]


# The other httpx errors a write can end with: the connection broke after the request may have reached the server
# (as when the API restarts a worker mid-request), the answer could not be read, or the request could not be sent.
CUT_OFF = [httpx.ReadError, httpx.WriteError, httpx.CloseError, httpx.RemoteProtocolError, httpx.LocalProtocolError,
           httpx.ProxyError, httpx.UnsupportedProtocol, httpx.DecodingError]


@pytest.mark.parametrize("failure", CUT_OFF)
def test_a_write_cut_off_mid_request_is_not_resent_and_keeps_its_operation_identity(slept, failure):
    seen = []

    def cut_off(request):
        seen.append(request.headers["Idempotency-Key"])
        raise failure("Server disconnected without sending a response.", request=request)

    async def run_async():
        async with async_client(cut_off) as c:
            await c.stop_task("task_1")

    with pytest.raises(failure) as sync_err:
        sync_client(cut_off).stop_task("task_1")
    with pytest.raises(failure) as async_err:
        asyncio.run(run_async())
    assert len(seen) == 2 and slept == []           # each client sent it once
    for err, key in zip((sync_err, async_err), seen):
        assert (err.value.idempotency_key, err.value.operation_method, err.value.operation_path) == (
            key, "POST", "/tasks/task_1/stop")


def test_write_result_and_status_lookup_keep_operation_identity():
    rec = Recorder((202, {'podName': 'p', 'action': 'start'}))
    result = sync_client(rec).start_pod('p', 'ws', placement='any_node', allow_data_loss=True,
                                      idempotency_key='move-operation-0001')
    assert rec.last.url.params['allow_data_loss'] == 'true'
    assert result.raw['idempotencyKey'] == 'move-operation-0001' and result.raw['operationPath'] == '/pods/p/start'
    client = sync_client(Recorder((200, {'state': 'unknown'})))
    assert client.get_operation('move-operation-0001', method='POST', path='/pods/p/start')['state'] == 'unknown'


def _answer(status, body, replayed_header=None):
    """MockTransport handler: one fixed answer, optionally with the server's Idempotent-Replayed header."""
    headers = {} if replayed_header is None else {"Idempotent-Replayed": replayed_header}
    return lambda request: httpx.Response(status, json=body, headers=headers)


@pytest.mark.parametrize("header", ["true", "TRUE", "True"])
def test_a_replayed_write_says_so(header):
    handler = _answer(202, {"podName": "p", "workspace": "ws", "action": "stop"}, header)
    result = sync_client(handler).stop_pod("p", "ws", idempotency_key="stop-operation-0001")
    assert result.replayed is True and result.raw["replayed"] is True
    assert result.raw["idempotencyKey"] == "stop-operation-0001"

    async def run():
        async with async_client(handler) as c:
            return await c.stop_pod("p", "ws", idempotency_key="stop-operation-0001")

    assert asyncio.run(run()).replayed is True


@pytest.mark.parametrize("header", [None, "false", ""])
def test_a_fresh_write_is_not_marked_replayed(header):
    handler = _answer(202, {"name": "p", "workspace": "ws", "transactionId": 3, "estimate": ESTIMATE}, header)
    created = sync_client(handler).create_pod("p", 1, workspace="ws", gpu_model="RTX 3060")
    assert created.replayed is False and "replayed" not in created.raw

    async def run():
        async with async_client(handler) as c:
            return await c.create_pod("p", 1, workspace="ws", gpu_model="RTX 3060")

    created = asyncio.run(run())
    assert created.replayed is False and "replayed" not in created.raw


def test_a_read_ignores_the_replayed_header():
    handler = _answer(200, {"version": "3:ab", "editable": True, "roots": []}, "true")
    folders = sync_client(handler).get_watched_folders("p-0", "ws")
    assert folders.replayed is False and "replayed" not in folders.raw

    async def run():
        async with async_client(handler) as c:
            return await c.get_watched_folders("p-0", "ws")

    assert asyncio.run(run()).replayed is False


@pytest.mark.parametrize("model", [ResourceAction, WorkspaceCreated, WorkspaceUpdated, PodCreated, PodUpdated,
                                   StorageCreated, StorageUpdated, WatchedFolders, AssetImported, TaskSubmitted,
                                   MaintenanceAction, ListingResult, RetryResult, MachineDeleted, MessageSent,
                                   MessagesRead])
def test_every_write_result_carries_replayed(model):
    assert model.from_dict({"replayed": True}).replayed is True
    assert model.from_dict({}).replayed is False


@pytest.mark.parametrize("client_class", [Meshive, AsyncMeshive])
def test_every_write_that_takes_an_idempotency_key_returns_replayed(client_class):
    import dataclasses
    import inspect
    import typing

    # connect_storage keeps polling until the storage is ready, so what it returns is a later read, not the write's answer.
    checked = []
    for name, fn in inspect.getmembers(client_class, inspect.isfunction):
        if name.startswith("_") or name == "connect_storage":
            continue
        signature = inspect.signature(fn, eval_str=True)
        if "idempotency_key" in signature.parameters:
            # A call that answers with one of several models (the spending limit's account or space view) names them all.
            for result in typing.get_args(signature.return_annotation) or (signature.return_annotation,):
                assert "replayed" in {f.name for f in dataclasses.fields(result)}, name
            checked.append(name)
    assert {"stop_pod", "create_pod", "submit_task", "delete_machine", "mark_host_messages_read"} <= set(checked)


def test_async_data_loss_flag_and_error_key():
    async def run():
        rec = Recorder((409, {'detail': {'title': 'Data Loss Consent Required', 'message': 'consent required'}}))
        client = async_client(rec)
        with pytest.raises(ConflictError) as err:
            await client.start_pod('p', 'ws', placement='any_node', idempotency_key='async-move-0001')
        assert rec.last.url.params['allow_data_loss'] == 'false'
        assert err.value.idempotency_key == 'async-move-0001'
        await client.close()
    asyncio.run(run())


def test_data_loss_consent_does_not_coerce_a_string_to_true():
    rec = Recorder((202, {}))
    with pytest.raises(ValueError, match='explicit boolean'):
        sync_client(rec).start_pod('p', 'ws', placement='any_node', allow_data_loss='false')
    assert rec.requests == []


# --- Serving cost-increase decision (the CLI/MCP confirmation rule) ----------------------------------------------

def test_serving_scale_raises_cost_covers_range_autoscale_and_cap():
    """Only a wider range, turning on autoscale and a higher cap "can raise cost" — reductions or setting a value on an unlimited cap don't."""
    from meshive.models import Serving
    current = Serving.from_dict({"id": 42, "namespaceName": "ws", "framework": "vllm", "status": "active",
                                 "minReplicas": 1, "maxReplicas": 3, "currentReplicas": 2, "autoScaleEnabled": False,
                                 "priceCapPerHour": "1.5"})
    assert current.autoscale is False and current.price_cap_per_hour == "1.5"
    assert current.scale_raises_cost(max_replicas=4) and current.scale_raises_cost(min_replicas=2)
    assert current.scale_raises_cost(autoscale=True) and current.scale_raises_cost(price_cap_per_hour=2)
    assert current.scale_raises_cost(price_cap_per_hour="not a number")
    assert not current.scale_raises_cost(max_replicas=2, min_replicas=0, autoscale=False, price_cap_per_hour="1.5")
    assert not current.scale_raises_cost(price_cap_per_hour=0.9)
    unlimited = Serving.from_dict({"id": 1, "namespaceName": "ws", "framework": "vllm", "status": "active",
                                   "minReplicas": 1, "maxReplicas": 3, "currentReplicas": 1, "autoScaleEnabled": True})
    assert unlimited.price_cap_per_hour is None and not unlimited.scale_raises_cost(price_cap_per_hour=99, autoscale=True)


def test_storage_estimate_carries_disk_type():
    from meshive.models import StorageEstimate
    est = StorageEstimate.from_dict({"pricePerHourUsd": "0.0001", "pricePerGbMonthUsd": "0.07", "sizeGb": 10,
                                     "storageType": "nfs", "diskType": "SSD", "maxSizeGb": 300})
    assert est.disk_type == "SSD"
    assert StorageEstimate.from_dict({"sizeGb": 1, "maxSizeGb": 1}).disk_type == "NVMe"   # older server response


def test_model_registration_methods():
    model = {"id": 12, "sourceId": 3, "modelName": "Qwen3-0.6B", "displayName": "qwen-small", "apiModelId": "qwen-small-ab12",
             "modelType": "llm", "framework": "vllm", "processingMode": "realtime", "huggingfaceRepo": "Qwen/Qwen3-0.6B",
             "contextLength": 40960}
    rec = Recorder((200, [model]))
    c = sync_client(rec)
    m, = c.list_models("ws")
    assert rec.last.url.path == "/v1/sdk/models" and rec.last.url.params["workspace"] == "ws"
    assert (m.registration_id, m.name, m.api_model_id, m.context_length) == (12, "qwen-small", "qwen-small-ab12", 40960)

    rec = Recorder((200, {"status": "unsupported", "output": "text", "engine": "no", "detail": "GGUF is not supported",
                          "suggestedRepo": "Qwen/Qwen3-0.6B"}))
    d = sync_client(rec).detect_model(" Qwen/Qwen3-0.6B-GGUF ", workspace="ws", hf_token_id=4)
    assert rec.last.url.path == "/v1/sdk/models/detect"
    assert json.loads(rec.last.content) == {"huggingfaceRepo": "Qwen/Qwen3-0.6B-GGUF", "hfTokenId": 4}
    assert not d.ok and d.suggested_repo == "Qwen/Qwen3-0.6B" and d.context_length is None

    rec = Recorder((201, {"resource": "model", "id": "12", "workspace": "ws", "action": "register",
                          "result": {"title": "Already Registered", "registrationId": 12}}))
    r = sync_client(rec).register_model("Qwen/Qwen3-0.6B", workspace="ws", name="qwen-small", framework="vllm",
                                        context_length=8192)
    assert rec.last.method == "POST" and rec.last.headers["Idempotency-Key"]
    assert json.loads(rec.last.content) == {"huggingfaceRepo": "Qwen/Qwen3-0.6B", "modelName": "qwen-small",
                                            "framework": "vllm", "contextLength": 8192}
    assert r.id == "12" and r.resource == "model"
    with pytest.raises(ValueError):
        sync_client(rec).register_model("Qwen/Qwen3-0.6B", workspace="ws", framework=" ")

    # The server decides which engines it serves and says why it refuses one, so the value goes out unchanged.
    rec = Recorder((400, {"detail": {"title": "SGLang Not Offered",
                                     "message": "SGLang is no longer offered for text models. Text models are served "
                                                "with vLLM — omit framework or set framework='vllm'."}}))
    with pytest.raises(MeshiveAPIError) as refused:
        sync_client(rec).register_model("Qwen/Qwen3-0.6B", workspace="ws", framework="sglang")
    assert json.loads(rec.last.content)["framework"] == "sglang"
    assert refused.value.status_code == 400 and "vLLM" in str(refused.value)
    rec = Recorder((400, {"detail": {"title": "Unsupported framework for LLM modality", "message": "Use 'vllm'."}}))
    with pytest.raises(MeshiveAPIError):
        sync_client(rec).register_model("Qwen/Qwen3-0.6B", workspace="ws", framework="comfyui")
    assert json.loads(rec.last.content)["framework"] == "comfyui"     # no local engine list

    rec = Recorder((200, {"resource": "model", "id": "12", "action": "delete", "result": {"title": "Success"}}))
    sync_client(rec).delete_model(12)
    assert rec.last.method == "DELETE" and rec.last.url.path == "/v1/sdk/models/12"

    rec = Recorder((200, [{"id": 4, "label": "hf-main", "createdAt": "2026-10-01T00:00:00Z", "usedByAssetCount": 2}]))
    t, = sync_client(rec).list_hf_tokens("ws")
    assert rec.last.url.path == "/v1/sdk/hf-tokens" and (t.token_id, t.label, t.used_by_asset_count) == (4, "hf-main", 2)

    old = sync_client(Recorder((404, {"detail": "Not Found"})))
    with pytest.raises(NotFoundError, match="does not support model registration"):
        old.list_models("ws")


def test_asset_import_picks_the_source():
    from meshive import _write

    assert _write.asset_import_body("Qwen/Qwen3-0.6B", paths="*.safetensors", hf_token_id=2) == {
        "source": "huggingface", "hfRepo": "Qwen/Qwen3-0.6B", "hfTokenId": 2, "pathFilters": ["*.safetensors"]}
    # The server reads the branch and the file out of the address; a cut one would link the whole repo.
    for url in ("https://huggingface.co/Qwen/Qwen3-0.6B/blob/main/model.safetensors", "https://hf.co/Qwen/Qwen3-0.6B/tree/v2/sub"):
        assert _write.asset_import_body(url, revision="v1") == {"source": "huggingface", "hfRepo": url, "hfRevision": "v1"}
    assert _write.asset_import_body("https://civitai.com/models/4384", asset_type="Checkpoint") == {
        "source": "civitai", "sourceUrl": "https://civitai.com/models/4384", "assetType": "checkpoint"}
    assert _write.asset_import_body("https://example.com/w/a.bin")["source"] == "url"
    for bad in ("not a repo", "a/b/c", "https://huggingface.co/onlyowner"):
        with pytest.raises(ValueError):
            _write.asset_import_body(bad)

    rec = Recorder((201, {"assetExternalId": "asset_abc", "name": "Qwen3-0.6B", "status": "active",
                          "ingestSource": "hf_import", "fileCount": 9, "totalBytes": 1500, "isGated": False,
                          "resolvedCommit": "c0ffee"}))
    a = sync_client(rec).import_asset("Qwen/Qwen3-0.6B", workspace="ws")
    assert rec.last.url.path == "/v1/sdk/assets/import" and rec.last.headers["Idempotency-Key"]
    assert (a.asset_id, a.file_count, a.resolved_commit) == ("asset_abc", 9, "c0ffee")
    # Older servers: POST /assets/import collides with GET /assets/{id}, so it's 405, not 404 (observed 2026-10-03)
    with pytest.raises(NotFoundError, match="does not support asset import"):
        sync_client(Recorder((405, {"detail": "Method Not Allowed"}))).import_asset("Qwen/Qwen3-0.6B", workspace="ws")
    with pytest.raises(NotFoundError, match="does not support watched folders"):
        sync_client(Recorder((404, {"detail": "Not Found"}))).set_watched_folders("p-0", "ws", expected_version=1)
    with pytest.raises(PermissionDeniedError):     # other errors pass through
        sync_client(Recorder((403, {"detail": {"title": "Forbidden", "message": "admin only"}}))).import_asset(
            "Qwen/Qwen3-0.6B", workspace="ws")


def test_pod_assets_and_watched_folders():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 1, "estimate": {"pricePerHourUsd": "1"}}))
    sync_client(rec).create_pod("p", 457, workspace="ws", gpu_model="RTX 3060",
                                input_assets=["asset_a", {"asset": "asset_b", "target_dir": "/workspace/models",
                                                          "role": "checkpoint", "paths": "unet/"}],
                                watched_folders=["/workspace/out", {"path": "/workspace/logs", "include": "*.txt",
                                                                    "include_existing": True}],
                                harvest_destination={"mode": "user_s3", "credential_id": 5})
    body = rec.body()
    assert body["inputAssets"] == [{"asset": "asset_a"}, {"asset": "asset_b", "targetDir": "/workspace/models",
                                                          "role": "checkpoint", "includePaths": ["unet/"]}]
    assert body["watchedFolders"] == [{"path": "/workspace/out"},
                                      {"path": "/workspace/logs", "include": ["*.txt"], "includeExisting": True}]
    assert body["harvestDestination"] == {"mode": "user_s3", "credentialId": 5}
    rec = Recorder((200, {"pricePerHourUsd": "1"}))
    sync_client(rec).estimate_pod("p", 457, workspace="ws")
    assert not {"inputAssets", "watchedFolders", "harvestDestination"} & rec.body().keys()   # not sent when unused

    # The console's create screen: Keep structure, a folder added turned off, and the template's own folders.
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 2, "estimate": {"pricePerHourUsd": "1"}}))
    sync_client(rec).create_pod("p", 457, workspace="ws",
                                input_assets=[{"asset": "asset_b", "paths": ["unet/"], "strip_prefix": ""}],
                                watched_folders=[{"path": "/workspace/later", "enabled": False}],
                                watched_template_folders={"/outputs": {"enabled": False},
                                                          "/workspace/config": {"include": ["*.yaml"]}})
    body = rec.body()
    assert body["inputAssets"] == [{"asset": "asset_b", "includePaths": ["unet/"], "stripPrefix": ""}]
    assert body["watchedFolders"] == [{"path": "/workspace/later", "includeExisting": False, "enabled": False}]
    assert body["watchedTemplateFolders"] == {"/outputs": {"enabled": False},
                                              "/workspace/config": {"enabled": True, "include": ["*.yaml"]}}
    # Moving the template's output folder (its $MESHIVE_OUTPUT_DIR and storage follow on the server)
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 3, "estimate": {"pricePerHourUsd": "1"}}))
    sync_client(rec).create_pod("p", 457, workspace="ws",
                                watched_template_folders={"/workspace/output": {"path": "/workspace/results"}})
    assert rec.body()["watchedTemplateFolders"] == {"/workspace/output": {"enabled": True,
                                                                          "path": "/workspace/results"}}
    for bad in (dict(input_assets=[{"asset": "asset_b", "include_paths": ["unet/"]}]),
                dict(input_assets=[{"asset": "asset_b", "strip_prefix": True}]),
                dict(watched_template_folders=["/outputs"]),
                dict(watched_template_folders={"/outputs": False}),
                dict(watched_template_folders={"/outputs": {"path": " "}})):
        with pytest.raises(ValueError):
            sync_client(Recorder()).create_pod("p", 457, workspace="ws", **bad)
    with pytest.raises(ValueError, match="unknown key.*include_paths.*paths"):
        sync_client(Recorder()).estimate_pod("p", 457, workspace="ws", input_assets=[{"asset": "a", "include_paths": "x"}])

    config = {"version": "3:ab", "editable": True, "applied": True, "roots": [
        {"role": "output", "path": "/workspace/outputs", "origin": "template", "enabled": True, "include": ["*.png"],
         "includeOverride": None},
        {"role": "user", "path": "/data", "origin": "user", "enabled": False, "include": [], "includeOverride": ["*.csv"],
         "since": "2026-10-03T00:00:00Z", "blockedReason": "network_storage"}]}
    rec = Recorder((200, config))
    w = sync_client(rec).get_watched_folders("p-0", "ws")
    assert rec.last.url.path == "/v1/sdk/pods/p-0/harvest" and w.revision == 3 and w.applied is True
    assert [(f.path, f.origin, f.enabled, f.blocked_reason) for f in w.folders] == [
        ("/workspace/outputs", "template", True, None), ("/data", "user", False, "network_storage")]

    rec = Recorder((200, config))
    sync_client(rec).set_watched_folders("p-0", "ws", expected_version=3,
                                         template={"/workspace/outputs": {"enabled": False}},
                                         user=[{"path": "/data", "include": ["*.csv"], "enabled": False}])
    assert rec.last.method == "PUT" and rec.last.headers["Idempotency-Key"]
    assert rec.body() == {"expectedVersion": 3, "template": {"/workspace/outputs": {"enabled": False}},
                          "user": [{"path": "/data", "include": ["*.csv"], "includeExisting": False, "enabled": False}]}
    with pytest.raises(ValueError):
        sync_client(rec).set_watched_folders("p-0", "ws", expected_version=-1)
    assert sync_client(Recorder((200, {"editable": False, "editableReason": "undecidable", "roots": None}))) \
        .get_watched_folders("p-0", "ws").folders is None


def test_ssh_access():
    rec = Recorder((200, {"password": "pw-123", "sshUrl": "ssh -p 2222 root@m.machine.c.meshive.ai",
                          "sshWebUrl": "https://m.machine.c.meshive.ai/?password=cHctMTIz", "expiredAt": 1_900_000_000}))
    a = sync_client(rec).ssh_access("p-0", "ws")
    assert rec.last.method == "POST" and rec.last.url.path == "/v1/sdk/pods/p-0/ssh"
    assert rec.last.url.params["workspace"] == "ws"
    assert a.command.startswith("ssh -p 2222") and a.password == "pw-123" and a.expires_at.year == 2030
    assert "pw-123" not in repr(a) and "cHctMTIz" not in repr(a)
    with pytest.raises(NotFoundError, match="does not support SSH access"):
        sync_client(Recorder((404, {"detail": "Not Found"}))).ssh_access("p-0", "ws")


# --- 1.1.0: local volumes, CPU lines, deprecated region ------------------------------------------------

def test_create_pod_sends_min_cuda_only_when_given():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 8, "estimate": ESTIMATE}))
    sync_client(rec).create_pod("p", 457, workspace="ws", gpu_model="RTX 5090", min_cuda=" 12.8 ")
    assert rec.body()["minCuda"] == "12.8"
    sync_client(rec).estimate_pod("p", 457, workspace="ws", gpu_model="RTX 5090")
    assert "minCuda" not in rec.body()
    with pytest.raises(ValueError):
        sync_client(rec).create_pod("p", 457, workspace="ws", gpu_model="RTX 5090", min_cuda=12.8)


def test_create_pod_sends_local_volumes_and_cpu_line():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 8, "estimate": ESTIMATE}))
    sync_client(rec).create_pod("p", 457, workspace="ws", cpu_line=" amd-epyc-4-ddr5 ", volumes=[("pv-net", "/data")],
                                local_volumes=[{"name": "scratch", "mount_path": "/scratch", "size_gb": 50},
                                               {"name": "keys", "mountPath": "/keys", "sizeGb": 10, "encrypted": True,
                                                "usage_warning": True, "usage_warning_threshold": 0.8}])
    body = rec.body()
    assert body["cpuLine"] == "amd-epyc-4-ddr5" and "gpuModel" not in body
    assert body["volumes"] == [{"storage": "pv-net", "mountPath": "/data"}]
    assert body["localVolumes"] == [
        {"name": "scratch", "mountPath": "/scratch", "sizeGb": 50},     # unset options are left to the server's defaults
        {"name": "keys", "mountPath": "/keys", "sizeGb": 10, "usageWarning": True, "usageWarningThreshold": 0.8,
         "encrypted": True}]
    sync_client(rec).create_pod("p", 457, workspace="ws", cpu_line=" ", local_volumes=[])
    assert not {"cpuLine", "localVolumes", "region"} & rec.body().keys()


def test_region_is_deprecated_and_not_sent():
    rec = Recorder((200, ESTIMATE))
    with pytest.warns(DeprecationWarning, match="region is ignored by the server") as record:
        sync_client(rec).estimate_pod("p", 457, workspace="ws", region="KR")
    assert record[0].filename == __file__ and "removed in meshive 2.0" in str(record[0].message)
    assert "region" not in rec.body()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        sync_client(rec).create_pod("p", 457, workspace="ws", region=None)


def test_estimate_includes_new_local_storage():
    payload = {**ESTIMATE, "pricePerHourUsd": "0.071", "breakdown": {"gpu": "0.068423", "local_storage": "0.002577"},
               "volumes": [{"storage": "pv-net", "mount_path": "/data", "storage_type": "nfs"},
                           {"storage": None, "name": "scratch", "mount_path": "/scratch", "storage_type": "hostPath",
                            "size_gb": 50, "encrypted": False, "new": True}]}
    est = sync_client(Recorder((200, payload))).estimate_pod(
        "p", 457, workspace="ws", gpu_model="RTX 3060", volumes=[("pv-net", "/data")],
        local_volumes=[{"name": "scratch", "mount_path": "/scratch", "size_gb": 50}])
    assert est.price_per_hour == "0.071" and est.breakdown["local_storage"] == "0.002577"
    assert est.volumes[1]["new"] is True and est.volumes[1]["storage"] is None


def test_async_pod_writes_take_the_new_arguments():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 3, "estimate": ESTIMATE}))
    start = Recorder((202, {"podName": "p-0", "action": "start"}))

    async def main():
        async with async_client(rec) as c:
            with pytest.warns(DeprecationWarning, match="region"):
                await c.create_pod("p", 1, workspace="ws", cpu_line="intel-xeon-3-ddr4", region="KR",
                                   local_volumes=[{"name": "s", "mount_path": "/s", "size_gb": 20}])
        async with async_client(start) as c:
            await c.start_pod("p-0", "ws", placement="wait_same_node")
        storage = Recorder((200, {"pricePerHourUsd": "0", "sizeGb": 10, "storageType": "nfs"}))
        async with async_client(storage) as c:
            with pytest.warns(DeprecationWarning, match="disk_type"):
                await c.estimate_storage("v", 10, workspace="ws", storage_type="hostPath", disk_type="HDD")
        return storage

    storage = asyncio.run(main())
    assert rec.body()["cpuLine"] == "intel-xeon-3-ddr4" and "region" not in rec.body()
    assert rec.body()["localVolumes"] == [{"name": "s", "mountPath": "/s", "sizeGb": 20}]
    assert start.last.url.params["placement"] == "wait_same_node"
    assert storage.body() == {"name": "v", "sizeGb": 10, "storageType": "hostPath", "encrypted": False}


# --- 1.1.0: CPU lines -------------------------------------------------------------------------------------

CPU_LINE = {"rentalType": "demand", "cpuModel": "amd-epyc-4-ddr5", "cpuProductLine": "EPYC", "cpuVendor": "AMD",
            "cpuGeneration": 4, "ddrType": 5, "cpuPricePerCore": "0.012", "ramPricePerGb": "0.002",
            "baseEphemeralStorage": 5, "ephemeralStoragePerCore": 2, "scratchDiskInitialGb": 20,
            "combinations": [{"maxCpu": 64, "maxRam": 262144, "maxStorage": 2000},
                             {"maxCpu": 96, "maxRam": 131072, "maxStorage": 1000}]}


def test_list_cpus_params_and_summary():
    from meshive import CpuLine

    rec = Recorder((200, [CPU_LINE]))
    line, = sync_client(rec).list_cpus(rental_type="Spot")
    assert rec.last.method == "GET" and rec.last.url.path == "/v1/sdk/cpus"
    assert dict(rec.last.url.params) == {"rentalType": "spot"}
    assert isinstance(line, CpuLine) and line.cpu_line == "amd-epyc-4-ddr5"
    assert (line.vendor, line.product_line, line.generation, line.ddr_type) == ("AMD", "EPYC", 4, 5)
    assert (line.price_per_core, line.ram_price_per_gb) == ("0.012", "0.002")
    assert (line.max_vcpus_per_pod, line.max_ram_per_pod, line.machine_count) == (96, 262144, 2)
    assert line.raw["scratchDiskInitialGb"] == 20
    sync_client(rec).list_cpus()
    assert dict(rec.last.url.params) == {"rentalType": "demand"}
    with pytest.raises(ValueError):
        sync_client(rec).list_cpus(rental_type="reserved")


def test_cpu_line_missing_values_are_none_not_zero():
    from meshive import CpuLine

    line = CpuLine.from_dict({"cpuModel": "x"})
    assert line.generation is None and line.ddr_type is None and line.price_per_core is None
    assert line.max_vcpus_per_pod == 0 and line.machine_count == 0


def test_list_cpus_on_an_older_server_and_async():
    with pytest.raises(NotFoundError, match="does not support CPU lines"):
        sync_client(Recorder((404, {"detail": "Not Found"}))).list_cpus()

    async def run():
        async with async_client(Recorder((200, [CPU_LINE]))) as c:
            return await c.list_cpus()
    assert asyncio.run(run())[0].max_vcpus_per_pod == 96


# --- 1.1.0: one transaction by id ------------------------------------------------------------------------

def _txn(status, steps=None, **extra):
    return {"transactionId": 99, "namespace": "ws", "userAlias": "p", "resource": "statefulset",
            "resourceName": "abc123", "action": "create", "status": status,
            "createdAt": "2026-10-14T00:00:00Z", "updatedAt": "2026-10-14T00:01:00Z",
            "transactionSteps": steps or [], **extra}


PULL_FAILED = [
    {"step": "create_statefulset", "status": "done", "detail": "", "updatedAt": "2026-10-14T00:00:10Z"},
    {"step": "image_pull", "status": "failed", "detail": "", "updatedAt": "2026-10-14T00:01:00Z",
     "failureDiagnostic": {"failureReason": "image pull stalled for 600s", "events": [], "containerStatuses": []}},
]


def test_get_transaction_reads_one_operation():
    rec = Recorder((200, _txn("failed", PULL_FAILED)))
    t = sync_client(rec).get_transaction(99, "ws")
    assert rec.last.url.path == "/v1/sdk/transactions/99" and dict(rec.last.url.params) == {"workspace": "ws"}
    assert t.transaction_id == 99 and t.status == "failed" and t.step == "image_pull"
    assert t.failure_reason == "failed at step image_pull: image pull stalled for 600s"
    sync_client(rec).get_transaction("99", "ws")        # PodCreated.transaction_id as the server sent it
    assert rec.last.url.path == "/v1/sdk/transactions/99"
    for bad in (None, "abc", -1, True):
        with pytest.raises(ValueError):
            sync_client(rec).get_transaction(bad, "ws")


def test_get_transaction_not_found_and_older_servers():
    missing = Recorder((404, {"detail": {"title": "Transaction Not Found", "message": "No pod transaction 5 in 'ws'."}}))
    with pytest.raises(NotFoundError) as err:
        sync_client(missing).get_transaction(5, "ws")
    assert err.value.title == "Transaction Not Found"
    with pytest.raises(NotFoundError, match="does not support transaction lookup"):
        sync_client(Recorder((404, {"detail": "Not Found"}))).get_transaction(5, "ws")


@pytest.mark.parametrize("diagnostic, detail, expected", [
    ({"failureReason": "image pull stalled", "oomReason": "RAM limit 16Gi reached"}, "",
     "failed at step run: image pull stalled; RAM limit 16Gi reached"),
    ({"oomReason": "CUDA out of memory"}, "", "failed at step run: CUDA out of memory"),
    ({"events": [{"type": "Normal", "reason": "Pulled", "message": "pulled"},
                 {"type": "Warning", "reason": "BackOff", "message": "Back-off restarting failed container"}]}, "",
     "failed at step run: Back-off restarting failed container"),
    ({"events": [{"type": "Normal", "reason": "Scheduled", "message": None}]}, "", "failed at step run"),  # Normal: never the reason
    ({}, "node went away", "failed at step run: node went away"),
    (None, "", "failed at step run"),
])
def test_transaction_failure_reason(diagnostic, detail, expected):
    from meshive import Transaction

    step = {"step": "run", "status": "failed", "detail": detail, "updatedAt": "2026-10-14T00:01:00Z"}
    if diagnostic is not None:
        step["failureDiagnostic"] = diagnostic
    assert Transaction.from_dict(_txn("failed", [step])).failure_reason == expected
    assert Transaction.from_dict(_txn("in_progress", [step])).failure_reason is None
    assert Transaction.from_dict(_txn("failed")).failure_reason == "failed"


def test_async_get_transaction():
    async def run():
        async with async_client(Recorder((200, _txn("done")))) as c:
            return await c.get_transaction(99, "ws")
    assert asyncio.run(run()).status == "done"


# --- 1.1.0: wait_for_new_pod follows the creation transaction ---------------------------------------------

POD_ROW = {"podName": "p-0", "namespaceName": "ws", "userAlias": "p", "status": "creating", "rentalType": "demand",
           "pricePerHour": "0.1", "isMaintenance": False}


class Server:
    """A fake API for waits: GET /pods, /pods/{name} and /transactions/{id} answer from lists that advance per call."""

    def __init__(self, *, pods, transactions=None):
        self.pods = list(pods)            # each item: a list of pods for GET /pods, or a status for GET /pods/p-0
        self.transactions = list(transactions or [])
        self.paths: list[str] = []

    @staticmethod
    def _next(items):
        return items.pop(0) if len(items) > 1 else items[0]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1/sdk")
        self.paths.append(path)
        if path.startswith("/transactions/"):
            status, body = self._next(self.transactions)
            return httpx.Response(status, json=body)
        item = self._next(self.pods)
        if path == "/pods":
            return httpx.Response(200, json={"pods": item if isinstance(item, list) else [{**POD_ROW, "status": item}]})
        return httpx.Response(200, json={**POD_ROW, "status": item if isinstance(item, str) else "creating"})


def test_wait_for_new_pod_reports_a_failed_creation_at_once(slept):
    server = Server(pods=[[]], transactions=[(200, _txn("in_progress")), (200, _txn("failed", PULL_FAILED))])
    with pytest.raises(PodCreationFailedError) as err:
        sync_client(server).wait_for_new_pod("p", "ws", transaction_id=99, interval=5)
    assert err.value.pod_name == "p"
    assert err.value.reason == "creation failed at step image_pull: image pull stalled for 600s"
    assert server.paths == ["/pods", "/transactions/99", "/pods", "/transactions/99"] and slept == [5]


def test_wait_for_new_pod_reports_a_cancelled_creation(slept):
    server = Server(pods=[[]], transactions=[(200, _txn("superseded"))])
    with pytest.raises(PodCreationFailedError, match="cancelled because the pod was deleted"):
        sync_client(server).wait_for_new_pod("p", "ws", transaction_id=99)
    assert server.paths == ["/pods", "/transactions/99"]


def test_wait_for_new_pod_keeps_following_after_the_pod_appears(slept):
    server = Server(pods=[[{**POD_ROW}], "creating"],
                    transactions=[(200, _txn("in_progress")), (200, _txn("failed", PULL_FAILED))])
    with pytest.raises(PodCreationFailedError, match="image pull stalled"):
        sync_client(server).wait_for_new_pod("p", "ws", transaction_id="99")
    assert server.paths == ["/pods", "/transactions/99", "/pods/p-0", "/transactions/99"]


def test_wait_for_new_pod_stops_following_a_finished_transaction(slept):
    server = Server(pods=[[], "creating", "running"], transactions=[(200, _txn("in_progress")), (200, _txn("done"))])
    pod = sync_client(server).wait_for_new_pod("p", "ws", transaction_id=99)
    assert pod.status == "running"
    assert server.paths == ["/pods", "/transactions/99", "/pods", "/transactions/99", "/pods/p-0"]   # no lookups after done


@pytest.mark.parametrize("answer", [
    (404, {"detail": {"title": "Transaction Not Found", "message": "No pod transaction 99"}}),
    (404, {"detail": "Not Found"}),           # a server without the lookup
])
def test_wait_for_new_pod_falls_back_when_the_transaction_cannot_be_read(slept, answer):
    server = Server(pods=[[], [{**POD_ROW}], "running"], transactions=[answer])
    assert sync_client(server).wait_for_new_pod("p", "ws", transaction_id=99).status == "running"
    assert server.paths == ["/pods", "/transactions/99", "/pods", "/pods/p-0"]


def test_wait_for_new_pod_without_transaction_id_watches_the_pod_only(slept):
    server = Server(pods=[[], [{**POD_ROW}], "running"], transactions=[(200, _txn("failed", PULL_FAILED))])
    assert sync_client(server).wait_for_new_pod("p", "ws").status == "running"
    assert "/transactions/99" not in server.paths
    with pytest.raises(ValueError):
        sync_client(server).wait_for_new_pod("p", "ws", transaction_id="not-a-number")


def test_wait_for_new_pod_until_a_terminal_status_is_not_cut_short(slept):
    """Waiting *for* terminated means a failed creation is the answer, not an error."""
    server = Server(pods=[[{**POD_ROW, "status": "terminated"}], "terminated"],
                    transactions=[(200, _txn("failed", PULL_FAILED))])
    pod = sync_client(server).wait_for_new_pod("p", "ws", until="terminated", transaction_id=99)
    assert pod.status == "terminated" and "/transactions/99" not in server.paths


def test_async_wait_for_new_pod_follows_the_transaction(slept):
    server = Server(pods=[[]], transactions=[(200, _txn("failed", PULL_FAILED))])
    fallback = Server(pods=[[{**POD_ROW}], "running"], transactions=[(404, {"detail": "Not Found"})])

    async def run():
        async with async_client(server) as c:
            with pytest.raises(PodCreationFailedError, match="image_pull"):
                await c.wait_for_new_pod("p", "ws", transaction_id=99)
        async with async_client(fallback) as c:
            return await c.wait_for_new_pod("p", "ws", transaction_id=99)

    assert asyncio.run(run()).status == "running"
    assert server.paths == ["/pods", "/transactions/99"] and fallback.paths == ["/pods", "/transactions/99", "/pods/p-0"]


# --- 1.1.0: server-chosen start placement, template ports, storage usage warnings ------------------------

def test_start_pod_without_placement_lets_the_server_choose():
    """No placement → the query parameter is left out (not sent empty), and the server's choice comes back."""
    rec = Recorder((202, {"podName": "p-0", "workspace": "ws", "action": "start", "accepted": True,
                          "placement": "wait_same_node"}))
    c = sync_client(rec)
    action = c.start_pod("p-0", "ws")
    assert dict(rec.last.url.params) == {"workspace": "ws", "allow_data_loss": "false"}
    assert "placement=" not in str(rec.last.url)
    assert isinstance(action, ResourceAction) and action.placement == "wait_same_node"
    c.start_pod("p-0", "ws", placement=None, allow_data_loss=True)
    assert dict(rec.last.url.params) == {"workspace": "ws", "allow_data_loss": "true"}
    c.start_pod("p-0", "ws", placement="Same_Node")
    assert rec.last.url.params["placement"] == "same_node"      # an explicit placement is still sent


def test_resource_action_placement_is_none_when_not_reported():
    rec = Recorder((202, {"podName": "p-0", "action": "stop"}))
    assert sync_client(rec).stop_pod("p-0", "ws").placement is None
    assert sync_client(Recorder((202, {"podName": "p-0", "action": "start"}))).start_pod("p-0", "ws").placement is None
    # Added after raw, so 1.0 code that builds one positionally keeps working.
    action = ResourceAction("pod", "p-0", "start", "ws", True, 7, {"podName": "p-0"})
    assert action.raw == {"podName": "p-0"} and action.placement is None


def test_start_pod_consent_refusal_names_the_servers_placement():
    rec = Recorder((409, {"detail": {"title": "Data Loss Consent Required", "message": "consent required",
                                     "placement": "any_node"}}))
    with pytest.raises(ConflictError) as err:
        sync_client(rec).start_pod("p-0", "ws")
    assert err.value.title == "Data Loss Consent Required" and err.value.raw["detail"]["placement"] == "any_node"
    assert "placement" not in rec.last.url.params and rec.last.url.params["allow_data_loss"] == "false"


def test_create_and_estimate_pod_send_template_ports():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 8, "estimate": ESTIMATE}))
    c = sync_client(rec)
    ports = [{"port": 8080, "name": " ide "}, {"port": 8888, "newPort": 9999}, {"port": 22, "external": False},
             {"port": 7860, "name": "ui", "new_port": 7861, "external": 1}, {"port": 3000}]
    expected = [{"port": 8080, "name": "ide"}, {"port": 8888, "newPort": 9999}, {"port": 22, "external": False},
                {"port": 7860, "name": "ui", "newPort": 7861, "external": True}, {"port": 3000}]
    c.create_pod("p", 457, workspace="ws", template_ports=ports, ports=[9000])
    assert rec.body()["templatePorts"] == expected
    assert rec.body()["ports"] == [{"port": 9000, "external": True, "locked": True}]
    c.estimate_pod("p", 457, workspace="ws", template_ports=ports)
    assert rec.last.url.path == "/v1/sdk/pods/estimate" and rec.body()["templatePorts"] == expected
    c.create_pod("p", 457, workspace="ws", template_ports=[])
    assert "templatePorts" not in rec.body()
    c.create_pod("p", 457, workspace="ws")
    assert "templatePorts" not in rec.body()


@pytest.mark.parametrize("template_ports", [
    [8080], [("8080", "ide")], [{"name": "ide"}], [{"port": 0}], [{"port": True}], [{"port": "8080"}],
    [{"port": 8080, "new_port": 70000}], [{"port": 8080, "newPort": "8443"}], [{"port": 8080, "name": " "}],
])
def test_template_ports_shape_errors(template_ports):
    rec = Recorder((200, ESTIMATE))
    with pytest.raises(ValueError, match="template_ports"):
        sync_client(rec).estimate_pod("p", 457, workspace="ws", template_ports=template_ports)
    assert rec.requests == []


def test_template_port_rules_are_the_servers():
    """Whether the port is the template's, or clashes with another, is the server's check — its 400 comes back."""
    rec = Recorder((400, {"detail": {"title": "Port Not In Template", "message": "8081 is not a port of this template",
                                     "templatePorts": [8081]}}))
    with pytest.raises(MeshiveAPIError) as err:
        sync_client(rec).create_pod("p", 457, workspace="ws", template_ports=[{"port": 8081, "name": "x"}])
    assert err.value.status_code == 400 and err.value.title == "Port Not In Template"
    assert err.value.raw["detail"]["templatePorts"] == [8081]


def test_storage_usage_warning_is_sent_only_when_given():
    rec = Recorder((202, {"name": "vol", "workspace": "ws", "transactionId": 5, "estimate": {}}))
    c = sync_client(rec)
    c.create_storage("vol", 10, workspace="ws", usage_warning=True, usage_warning_threshold=0.8)
    assert rec.body() == {"name": "vol", "sizeGb": 10, "storageType": "nfs", "encrypted": False,
                          "usageWarning": True, "usageWarningThreshold": 0.8}
    c.estimate_storage("vol", 10, workspace="ws", usage_warning=False)
    assert rec.body()["usageWarning"] is False and "usageWarningThreshold" not in rec.body()
    c.estimate_storage("vol", 10, workspace="ws", usage_warning_threshold="0.75")
    assert rec.body()["usageWarningThreshold"] == 0.75 and "usageWarning" not in rec.body()
    c.create_storage("vol", 10, workspace="ws")
    assert not {"usageWarning", "usageWarningThreshold"} & rec.body().keys()
    for bad in ("most", True):
        with pytest.raises(ValueError, match="usage_warning_threshold"):
            c.create_storage("vol", 10, workspace="ws", usage_warning=True, usage_warning_threshold=bad)


def test_storage_minimum_size_and_threshold_range_are_the_servers():
    rec = Recorder((422, {"detail": [{"loc": ["body", "sizeGb"], "msg": "Input should be greater than or equal to 10"}]}))
    c = sync_client(rec)
    with pytest.raises(MeshiveAPIError) as err:
        c.create_storage("vol", 5, workspace="ws")
    assert err.value.status_code == 422 and rec.body()["sizeGb"] == 5
    with pytest.raises(MeshiveAPIError):
        c.estimate_storage("vol", 10, workspace="ws", usage_warning=True, usage_warning_threshold=1.5)
    assert rec.body()["usageWarningThreshold"] == 1.5


def test_async_client_takes_the_new_start_port_and_storage_arguments():
    start = Recorder((202, {"podName": "p-0", "action": "start", "placement": "any_node"}))
    pod = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 3, "estimate": ESTIMATE}))
    storage = Recorder((202, {"name": "vol", "workspace": "ws", "transactionId": 5, "estimate": {}}))

    async def run():
        async with async_client(start) as c:
            action = await c.start_pod("p-0", "ws", allow_data_loss=True)
        async with async_client(pod) as c:
            await c.estimate_pod("p", 457, workspace="ws", template_ports=[{"port": 8080, "external": True}])
            await c.create_pod("p", 457, workspace="ws", template_ports=[{"port": 8080, "new_port": 8443}])
        async with async_client(storage) as c:
            await c.estimate_storage("vol", 20, workspace="ws", usage_warning=True)
            await c.create_storage("vol", 20, workspace="ws", usage_warning=True, usage_warning_threshold=0.5)
        return action

    action = asyncio.run(run())
    assert action.placement == "any_node" and "placement" not in start.last.url.params
    assert pod.body(0)["templatePorts"] == [{"port": 8080, "external": True}]
    assert pod.body(1)["templatePorts"] == [{"port": 8080, "newPort": 8443}]
    assert storage.body(0)["usageWarning"] is True and "usageWarningThreshold" not in storage.body(0)
    assert storage.body(1)["usageWarningThreshold"] == 0.5


# --- 1.2.0: storage edit -------------------------------------------------------------------------------------

STORAGE_UPDATE_ESTIMATE = {"pvName": "pv-1", "name": "data", "sizeGb": 200, "currentSizeGb": 100,
                           "pricePerHourUsd": "0.0194", "currentPricePerHourUsd": "0.0097", "usageWarning": True,
                           "usageWarningThreshold": 0.8, "note": "Billed at the new size."}


def test_update_storage_sends_only_what_is_given():
    from meshive import StorageUpdated

    rec = Recorder((202, {"pvName": "pv-1", "workspace": "ws", "accepted": True, "transactionId": 77,
                          "estimate": STORAGE_UPDATE_ESTIMATE}))
    c = sync_client(rec)
    updated = c.update_storage("pv-1", "ws", size_gb=200, idempotency_key="grow-0001")
    assert rec.last.method == "PATCH" and rec.last.url.path == "/v1/sdk/storages/pv-1"
    assert dict(rec.last.url.params) == {"workspace": "ws"} and rec.last.headers["Idempotency-Key"] == "grow-0001"
    assert rec.body() == {"sizeGb": 200}
    assert isinstance(updated, StorageUpdated) and updated.transaction_id == 77 and updated.accepted
    assert (updated.estimate.size_gb, updated.estimate.current_size_gb) == (200, 100)
    assert updated.estimate.price_per_hour == "0.0194" and updated.estimate.current_price_per_hour == "0.0097"
    c.update_storage("pv-1", "ws", name=" archive ", usage_warning=False)
    assert rec.body() == {"name": "archive", "usageWarning": False}
    c.update_storage("pv-1", "ws", usage_warning=True, usage_warning_threshold="0.75")
    assert rec.body() == {"usageWarning": True, "usageWarningThreshold": 0.75}


def test_update_storage_without_a_transaction():
    """A rename or a warning change alone is applied at once — no transaction (or an earlier one)."""
    rec = Recorder((202, {"pvName": "pv-1", "workspace": "ws", "accepted": True, "transactionId": None,
                          "estimate": {"pvName": "pv-1", "name": "archive", "sizeGb": 100}}))
    updated = sync_client(rec).update_storage("pv-1", "ws", name="archive")
    assert updated.transaction_id is None and updated.estimate.current_price_per_hour is None
    assert updated.estimate.usage_warning is None and updated.estimate.usage_warning_threshold is None


def test_estimate_storage_update():
    rec = Recorder((200, STORAGE_UPDATE_ESTIMATE))
    est = sync_client(rec).estimate_storage_update("pv-1", "ws", size_gb=200, usage_warning=True,
                                                   usage_warning_threshold=0.8)
    assert rec.last.method == "POST" and rec.last.url.path == "/v1/sdk/storages/pv-1/estimate"
    assert rec.body() == {"sizeGb": 200, "usageWarning": True, "usageWarningThreshold": 0.8}
    assert (est.pv_name, est.name, est.usage_warning, est.usage_warning_threshold) == ("pv-1", "data", True, 0.8)
    assert est.note == "Billed at the new size." and est.raw["currentSizeGb"] == 100


@pytest.mark.parametrize("kwargs", [
    dict(), dict(size_gb=0), dict(size_gb="200"), dict(size_gb=True), dict(name=" "), dict(name=5),
    dict(usage_warning_threshold="most"), dict(usage_warning_threshold=True),
])
def test_storage_update_shape_errors(kwargs):
    rec = Recorder((202, {}))
    c = sync_client(rec)
    with pytest.raises(ValueError):
        c.update_storage("pv-1", "ws", **kwargs)
    with pytest.raises(ValueError):
        c.estimate_storage_update("pv-1", "ws", **kwargs)
    assert rec.requests == []


def test_storage_update_rules_are_the_servers():
    """The minimum size and "can only grow" are the server's checks: the request goes out and its error comes back."""
    rec = Recorder((400, {"detail": {"title": "Storage Cannot Shrink", "message": "Storage can only grow.",
                                     "currentSizeGb": 100}}))
    with pytest.raises(MeshiveAPIError) as err:
        sync_client(rec).update_storage("pv-1", "ws", size_gb=50)
    assert err.value.title == "Storage Cannot Shrink" and err.value.raw["detail"]["currentSizeGb"] == 100
    assert rec.body() == {"sizeGb": 50}
    rec = Recorder((422, {"detail": [{"loc": ["body", "sizeGb"], "msg": "Input should be greater than or equal to 10"}]}))
    with pytest.raises(MeshiveAPIError):
        sync_client(rec).estimate_storage_update("pv-1", "ws", size_gb=5)
    assert rec.body() == {"sizeGb": 5}


def test_storage_update_not_found_and_older_servers():
    with pytest.raises(NotFoundError) as err:
        sync_client(Recorder((404, {"detail": {"title": "Storage Not Found", "message": "No storage pv-9"}}))) \
            .update_storage("pv-9", "ws", name="x")
    assert err.value.title == "Storage Not Found"
    # PATCH /storages/{pv} collides with GET/DELETE of the same path on an older server → 405
    with pytest.raises(NotFoundError, match="does not support storage editing"):
        sync_client(Recorder((405, {"detail": "Method Not Allowed"}))).update_storage("pv-1", "ws", name="x")
    with pytest.raises(NotFoundError, match="does not support storage editing"):
        sync_client(Recorder((404, {"detail": "Not Found"}))).estimate_storage_update("pv-1", "ws", size_gb=20)


# --- 1.2.0: storage connect ----------------------------------------------------------------------------------

SSH = {"password": "pw-123", "sshUrl": "ssh -p 2222 gateway@m.example", "sshWebUrl": "https://m.example/?p=x",
       "expiredAt": 1_900_000_000}


def _conn(phase, **extra):
    return {"pvName": "pv-1", "workspace": "ws", "encrypted": True, "phase": phase, **extra}


class ConnectServer:
    """POST/GET /storages/pv-1/connect answer from a list that advances per call; POST /pods/{pod}/ssh answers SSH."""

    def __init__(self, *phases):
        self.phases = list(phases)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1/sdk")
        self.calls.append((request.method, path))
        if path.endswith("/ssh"):
            return httpx.Response(200, json=SSH)
        if path == "/storages/pv-1":
            return httpx.Response(200, json={"pvName": "pv-1", "linkedPod": [
                {"podName": "train-0", "mountPath": "/data"}, {"podName": "acc-0", "mountPath": "/mnt/old name", "isDownloader": True}]})
        status, body = self.phases.pop(0) if len(self.phases) > 1 else self.phases[0]
        return httpx.Response(status, json=body)


def test_connect_storage_waits_until_ready_and_gets_ssh(slept):
    from meshive import SshAccess, StorageConnection

    ready = _conn("ready", podName="pv-1-access-0", transactionId=31, autoLockMinutes=30, remainingSeconds=1790)
    server = ConnectServer((200, _conn("preparing", transactionId=31)), (200, _conn("preparing")), (200, ready))
    conn = sync_client(server).connect_storage("pv-1", "ws", interval=2)
    assert server.calls == [("POST", "/storages/pv-1/connect"), ("GET", "/storages/pv-1/connect"),
                            ("GET", "/storages/pv-1/connect"), ("POST", "/pods/pv-1-access-0/ssh"), ("GET", "/storages/pv-1")]
    assert conn.mount_path == "/mnt/old name" and conn.files_note.startswith("The volume is at /mnt/old name. Save files there:")
    assert slept == [2, 2]
    assert isinstance(conn, StorageConnection) and conn.ready and conn.phase == "ready" and conn.encrypted is True
    assert (conn.pod_name, conn.transaction_id, conn.auto_lock_minutes, conn.remaining_seconds) == \
        ("pv-1-access-0", 31, 30, 1790)
    assert isinstance(conn.ssh, SshAccess) and conn.ssh.command.startswith("ssh -p 2222")
    assert conn.ssh.password == "pw-123" and "pw-123" not in repr(conn)


def test_connect_storage_ready_at_once_and_plain_storage(slept):
    server = ConnectServer((200, {**_conn("ready", podName="acc-0"), "encrypted": False}))
    conn = sync_client(server).connect_storage("pv-1", "ws")
    assert server.calls == [("POST", "/storages/pv-1/connect"), ("POST", "/pods/acc-0/ssh"), ("GET", "/storages/pv-1")] and slept == []
    assert conn.encrypted is False and conn.auto_lock_minutes is None and conn.ssh.password == "pw-123"


def test_connect_storage_without_waiting(slept):
    server = ConnectServer((200, _conn("preparing")))
    conn = sync_client(server).connect_storage("pv-1", "ws", wait=False, idempotency_key="connect-0001")
    assert server.calls == [("POST", "/storages/pv-1/connect")] and conn.ssh is None and not conn.ready
    server = ConnectServer((200, _conn("ready", podName="acc-0")))
    assert sync_client(server).connect_storage("pv-1", "ws", wait=False).ssh is not None


def test_connect_storage_error_phase(slept):
    from meshive import StorageConnectionError

    server = ConnectServer((200, _conn("preparing")), (200, _conn("error")))
    with pytest.raises(StorageConnectionError, match="could not be opened for SSH access") as err:
        sync_client(server).connect_storage("pv-1", "ws")
    assert err.value.pv_name == "pv-1" and err.value.connection.phase == "error"
    why = {**_conn("error"), "code": "storage_update", "message": "Meshive is updating this storage."}
    with pytest.raises(StorageConnectionError, match=r"Meshive is updating this storage\.$") as said:
        sync_client(ConnectServer((200, why))).connect_storage("pv-1", "ws")
    assert said.value.connection.code == "storage_update"
    assert not any(path.endswith("/ssh") for _, path in server.calls)
    with pytest.raises(StorageConnectionError):
        sync_client(ConnectServer((200, _conn("error")))).connect_storage("pv-1", "ws", wait=False)


def test_connect_storage_times_out(slept):
    server = ConnectServer((200, _conn("preparing")))
    with pytest.raises(WaitTimeoutError, match="not ready for SSH access within 0s .last phase: preparing") as err:
        sync_client(server).connect_storage("pv-1", "ws", timeout=0)
    assert isinstance(err.value, TimeoutError) and server.calls == [("POST", "/storages/pv-1/connect")]


def test_connect_storage_keeps_waiting_through_unknown_phases(slept):
    server = ConnectServer((200, _conn("unlocking")), (200, _conn("ready", podName="acc-0")))
    assert sync_client(server).connect_storage("pv-1", "ws").ready


def test_get_storage_connection_and_older_servers():
    rec = Recorder((200, _conn("preparing", podName=None)))
    conn = sync_client(rec).get_storage_connection("pv-1", "ws")
    assert rec.last.method == "GET" and rec.last.url.path == "/v1/sdk/storages/pv-1/connect"
    assert dict(rec.last.url.params) == {"workspace": "ws"} and conn.pod_name is None and conn.ssh is None
    for call in (lambda c: c.get_storage_connection("pv-1", "ws"), lambda c: c.connect_storage("pv-1", "ws")):
        with pytest.raises(NotFoundError, match="does not support storage SSH access"):
            call(sync_client(Recorder((404, {"detail": "Not Found"}))))
    with pytest.raises(NotFoundError) as err:
        sync_client(Recorder((404, {"detail": {"title": "Storage Not Found", "message": "x"}}))) \
            .connect_storage("pv-9", "ws")
    assert err.value.title == "Storage Not Found"


def test_async_connect_storage(slept):
    from meshive import StorageConnectionError

    server = ConnectServer((200, _conn("preparing")), (200, _conn("ready", podName="acc-0")))
    failing = ConnectServer((200, _conn("preparing")), (200, _conn("error")))

    async def run():
        async with async_client(server) as c:
            conn = await c.connect_storage("pv-1", "ws", interval=1)
            status = await c.get_storage_connection("pv-1", "ws")
        async with async_client(failing) as c:
            with pytest.raises(StorageConnectionError):
                await c.connect_storage("pv-1", "ws")
        async with async_client(ConnectServer((200, _conn("preparing")))) as c:
            with pytest.raises(WaitTimeoutError):
                await c.connect_storage("pv-1", "ws", timeout=0)
        return conn, status

    conn, status = asyncio.run(run())
    assert conn.ssh.password == "pw-123" and status.ready and slept == [1, 3]
    assert server.calls[:3] == [("POST", "/storages/pv-1/connect"), ("GET", "/storages/pv-1/connect"),
                                ("POST", "/pods/acc-0/ssh")]


# --- 1.2.0: model sets ---------------------------------------------------------------------------------------

MODEL_SETS = {"templateId": 457, "selectable": True, "modelSets": [{
    "slug": "sdxl-basics", "name": "SDXL basics", "description": "SDXL with a VAE", "family": "sdxl",
    "modality": "image", "task": "text-to-image", "totalSizeBytes": 7_000_000_000, "minVramGb": 12,
    "minVramEstimated": True, "bestResolution": "1024x1024",
    "licenses": [{"license": "openrail++", "licenseUrl": "https://example.com/l"}], "licenseUnknownCount": 1,
    "workflows": [{"slug": "t2i", "name": "Text to image", "task": "text-to-image"}],
    "items": [{"entrySlug": "sdxl-base", "name": "sd_xl_base_1.0.safetensors", "category": "checkpoints",
               "sizeBytes": 6_900_000_000, "defaultRole": "checkpoint", "license": "openrail++",
               "licenseUrl": "https://example.com/l", "alreadyInWorkspace": True},
              {"entrySlug": "sdxl-vae", "name": "sdxl_vae.safetensors", "category": "vae", "sizeBytes": None}]}]}


def test_list_model_sets_parses():
    from meshive import ModelSet, ModelSetItem, ModelSetList

    rec = Recorder((200, MODEL_SETS))
    sets = sync_client(rec).list_model_sets("ws", 457)
    assert rec.last.method == "GET" and rec.last.url.path == "/v1/sdk/model-sets"
    assert dict(rec.last.url.params) == {"workspace": "ws", "templateId": "457"}
    assert isinstance(sets, ModelSetList) and sets.selectable and sets.reason is None and len(sets) == 1
    s, = sets
    assert isinstance(s, ModelSet) and (s.slug, s.name, s.task, s.total_size_bytes) == \
        ("sdxl-basics", "SDXL basics", "text-to-image", 7_000_000_000)
    assert (s.min_vram_gb, s.min_vram_estimated, s.best_resolution, s.license_unknown_count) == (12.0, True, "1024x1024", 1)
    assert s.licenses[0].license == "openrail++" and s.workflows[0].slug == "t2i"
    base, vae = s.items
    assert isinstance(base, ModelSetItem) and base.already_in_workspace is True and base.size_bytes == 6_900_000_000
    assert vae.size_bytes is None and vae.already_in_workspace is None and vae.license is None
    sync_client(rec).list_model_sets("ws", "457")
    assert rec.last.url.params["templateId"] == "457"
    for bad in (None, " ", -1, True):
        with pytest.raises(ValueError):
            sync_client(rec).list_model_sets("ws", bad)


def test_list_model_sets_not_selectable_and_older_servers():
    rec = Recorder((200, {"templateId": 12, "selectable": False, "reason": "This template adds its own model set.",
                          "modelSets": []}))
    sets = sync_client(rec).list_model_sets("ws", 12)
    assert not sets.selectable and sets.reason == "This template adds its own model set." and list(sets) == []
    with pytest.raises(NotFoundError, match="does not support model sets"):
        sync_client(Recorder((404, {"detail": "Not Found"}))).list_model_sets("ws", 12)


MODEL_SET_ESTIMATE = {**ESTIMATE, "modelSet": {"slug": "sdxl-basics", "name": "SDXL basics", "file_count": 2,
                                               "total_size_bytes": 7_000_000_000, "min_vram_gb": 12,
                                               "min_vram_estimated": True}}


def test_estimate_pod_with_a_model_set():
    rec = Recorder((200, MODEL_SET_ESTIMATE))
    est = sync_client(rec).estimate_pod("p", 457, workspace="ws", gpu_model="RTX 4090", model_set=" sdxl-basics ")
    assert rec.body()["modelSet"] == "sdxl-basics" and est.model_set["file_count"] == 2
    assert rec.last.extensions["timeout"]["read"] < 900          # only the create waits long
    est = sync_client(Recorder((200, ESTIMATE))).estimate_pod("p", 457, workspace="ws", model_set=" ")
    assert est.model_set is None
    with pytest.raises(ValueError, match="model_set"):
        sync_client(rec).estimate_pod("p", 457, workspace="ws", model_set=3)


def test_create_pod_with_a_model_set_waits_long():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 5, "estimate": MODEL_SET_ESTIMATE}))
    created = sync_client(rec).create_pod("p", 457, workspace="ws", model_set="sdxl-basics")
    assert rec.body()["modelSet"] == "sdxl-basics" and created.estimate.model_set["slug"] == "sdxl-basics"
    assert rec.last.extensions["timeout"] == {"connect": 30.0, "read": 900.0, "write": 30.0, "pool": 30.0}
    sync_client(rec, timeout=1200.0).create_pod("p", 457, workspace="ws", model_set="sdxl-basics")
    assert rec.last.extensions["timeout"]["read"] == 1200.0     # a longer client timeout is kept
    sync_client(rec).create_pod("p", 457, workspace="ws")
    assert "modelSet" not in rec.body() and rec.last.extensions["timeout"]["read"] < 900


def test_create_pod_with_a_model_set_is_not_resent_after_a_timeout(slept):
    seen = []

    def timeout(request):
        seen.append(request.headers["Idempotency-Key"])
        raise httpx.ReadTimeout("no answer", request=request)

    with pytest.raises(httpx.ReadTimeout) as err:
        sync_client(with_preflight(timeout)).create_pod("p", 457, workspace="ws", model_set="sdxl-basics")
    assert len(seen) == 1 and slept == []
    assert err.value.idempotency_key == seen[0] and err.value.operation_path == "/pods"
    seen.clear()
    with pytest.raises(httpx.ReadTimeout):
        sync_client(with_preflight(timeout)).create_pod("p", 457, workspace="ws")   # no model set: retried as before
    assert len(seen) == 3 and len(set(seen)) == 1


@pytest.mark.parametrize("first, resent", [
    ((504, {"detail": "Gateway Timeout"}), False),       # the first request may still be running
    ((502, {"detail": "Bad Gateway"}), False),
    ((500, {"detail": "Internal Server Error"}), False),
    ((503, {"detail": {"title": "Scheduling Busy", "message": "busy"}}), True),   # refused before it started
    ((429, {"detail": {"title": "Too Many Requests", "message": "slow down"}}), True),
])
def test_create_pod_with_a_model_set_is_resent_only_when_it_never_started(slept, first, resent):
    rec = Recorder(first, (202, {"name": "p", "workspace": "ws", "transactionId": 5, "estimate": ESTIMATE}))
    c = sync_client(rec)
    if resent:
        assert c.create_pod("p", 457, workspace="ws", model_set="sdxl-basics").transaction_id == 5
        assert len(rec.requests) == 2
        assert rec.requests[0].headers["Idempotency-Key"] == rec.requests[1].headers["Idempotency-Key"]
    else:
        with pytest.raises(MeshiveAPIError):
            c.create_pod("p", 457, workspace="ws", model_set="sdxl-basics")
        assert len(rec.requests) == 1


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.PoolTimeout])   # nothing was sent either way
def test_create_pod_with_a_model_set_is_resent_when_no_connection_was_used(slept, failure):
    attempts = []

    def flaky(request):
        attempts.append(request)
        if len(attempts) == 1:
            raise failure("no connection", request=request)
        return httpx.Response(202, json={"name": "p", "workspace": "ws", "transactionId": 6, "estimate": ESTIMATE})

    assert sync_client(with_preflight(flaky)).create_pod("p", 457, workspace="ws", model_set="s").transaction_id == 6
    assert len(attempts) == 2 and slept == [0.5]


def test_async_writes_are_resent_after_a_timeout_or_when_no_connection_was_used(slept):
    stops, creates = [], []

    def stop(request):
        stops.append(request.headers["Idempotency-Key"])
        if len(stops) == 1:
            raise httpx.ReadTimeout("no answer", request=request)
        if len(stops) == 2:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(202, json={"podName": "p-0", "workspace": "ws", "action": "stop"})

    def create(request):
        creates.append(request.headers["Idempotency-Key"])
        if len(creates) == 1:
            raise httpx.PoolTimeout("no connection", request=request)
        return httpx.Response(202, json={"name": "p", "workspace": "ws", "transactionId": 6, "estimate": ESTIMATE})

    async def main():
        async with async_client(stop) as c:
            action = await c.stop_pod("p-0", "ws")
        async with async_client(with_preflight(create)) as c:
            created = await c.create_pod("p", 457, workspace="ws", model_set="s")
        return action, created

    action, created = asyncio.run(main())
    assert action.action == "stop" and len(stops) == 3 and len(set(stops)) == 1
    assert created.transaction_id == 6 and len(creates) == 2 and len(set(creates)) == 1
    assert slept == [0.5, 1.0, 0.5]


def test_create_pod_with_a_model_set_cut_off_mid_request_is_not_resent_and_keeps_its_identity(slept):
    seen = []

    def cut_off(request):
        seen.append(request.headers["Idempotency-Key"])
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.", request=request)

    async def run_async():
        async with async_client(with_preflight(cut_off)) as c:
            await c.create_pod("p", 457, workspace="ws", model_set="sdxl-basics")

    with pytest.raises(httpx.RemoteProtocolError) as sync_err:
        sync_client(with_preflight(cut_off)).create_pod("p", 457, workspace="ws", model_set="sdxl-basics")
    with pytest.raises(httpx.RemoteProtocolError) as async_err:
        asyncio.run(run_async())
    assert len(seen) == 2 and slept == []
    for err, key in zip((sync_err, async_err), seen):
        assert (err.value.idempotency_key, err.value.operation_method, err.value.operation_path) == (key, "POST", "/pods")


def test_model_set_errors_come_back_as_they_are():
    rec = Recorder((400, {"detail": {"title": "Model Set Unavailable", "message": "1 file could not be fetched.",
                                     "modelSet": "sdxl-basics",
                                     "failed": [{"slug": "sdxl-vae", "name": "sdxl_vae", "error": "403 from source"}]}}))
    with pytest.raises(MeshiveAPIError) as err:
        sync_client(rec).create_pod("p", 457, workspace="ws", model_set="sdxl-basics")
    assert err.value.title == "Model Set Unavailable" and err.value.raw["detail"]["failed"][0]["slug"] == "sdxl-vae"
    rec = Recorder((409, {"detail": {"title": "Operation Outcome Unknown",
                                     "message": "A request with this key is still running."}}))
    with pytest.raises(ConflictError) as err:
        sync_client(rec).create_pod("p", 457, workspace="ws", model_set="sdxl-basics", idempotency_key="k-1")
    assert err.value.title == "Operation Outcome Unknown" and len(rec.requests) == 1


def test_async_model_sets(slept):
    sets = Recorder((200, MODEL_SETS))
    pod = Recorder((200, MODEL_SET_ESTIMATE),
                   (202, {"name": "p", "workspace": "ws", "transactionId": 5, "estimate": MODEL_SET_ESTIMATE}))
    seen = []

    def timeout(request):
        seen.append(request)
        raise httpx.ReadTimeout("no answer", request=request)

    async def run():
        async with async_client(sets) as c:
            listed = await c.list_model_sets("ws", 457)
        async with async_client(pod) as c:
            est = await c.estimate_pod("p", 457, workspace="ws", model_set="sdxl-basics")
            await c.create_pod("p", 457, workspace="ws", model_set="sdxl-basics")
        async with async_client(with_preflight(timeout)) as c:
            with pytest.raises(httpx.ReadTimeout):
                await c.create_pod("p", 457, workspace="ws", model_set="sdxl-basics")
        return listed, est

    listed, est = asyncio.run(run())
    assert listed.model_sets[0].slug == "sdxl-basics" and est.model_set["name"] == "SDXL basics"
    assert pod.last.extensions["timeout"]["read"] == 900.0 and len(seen) == 1


# --- 1.2.0: pod edit -----------------------------------------------------------------------------------------

POD_UPDATE_ESTIMATE = {"podName": "p-0", "name": "agent-pod", "changes": ["GPU: 1x RTX 3060 -> 1x RTX 4090",
                                                                          "Environment: adds HF_HOME"],
                       "restarts": True, "pricePerHourUsd": "0.31", "currentPricePerHourUsd": "0.068",
                       "breakdown": {"gpu": "0.31"}, "resources": {"gpu_model": "RTX 4090"}, "volumes": [],
                       "note": "The running pod restarts."}


def test_update_pod_sends_every_change_in_the_servers_shape():
    from meshive import PodUpdated

    rec = Recorder((202, {"podName": "p-0", "workspace": "ws", "accepted": True, "transactionId": 900,
                          "renamedOnly": False, "estimate": POD_UPDATE_ESTIMATE}))
    updated = sync_client(rec).update_pod(
        "p-0", "ws", name=" agent-pod ", template_id=458, rental_type="Spot", gpu_model=" RTX 4090 ", gpu_vram_gb=24,
        gpu_count=2, vcpu=16, ram_gb=64, cpu_line="amd-epyc-4-ddr5", env={"HF_HOME": "/data/hf", "TOKEN": "x"},
        secret_keys=["TOKEN"], remove_env="OLD", ports=[9000, {"port": 7000, "name": "api", "external": False}],
        template_ports=[{"port": 8080, "new_port": 8443}], remove_ports=[6006], command="",
        volumes=[("pv-net", "/data")], local_volumes=[{"name": "scratch", "mount_path": "/scratch", "size_gb": 50}],
        detach_storages=["pv-old"], allow_node_migration=True, allow_data_loss=False,
        drop_watched_folders="/workspace/out", max_price_per_hour=0.5, idempotency_key="edit-0001")
    req = rec.last
    assert req.method == "PATCH" and req.url.path == "/v1/sdk/pods/p-0" and dict(req.url.params) == {"workspace": "ws"}
    assert req.headers["Idempotency-Key"] == "edit-0001"
    assert rec.body() == {
        "name": "agent-pod", "templateId": 458, "rentalType": "spot", "gpuModel": "RTX 4090", "gpuVramGb": 24,
        "gpuCount": 2, "vcpu": 16, "ramGb": 64, "cpuLine": "amd-epyc-4-ddr5",
        "env": {"HF_HOME": "/data/hf", "TOKEN": "x"}, "secretKeys": ["TOKEN"], "removeEnv": ["OLD"],
        # The new exposed port is locked, like a new pod's; the internal one carries no lock value.
        "ports": [{"port": 9000, "external": True, "locked": True}, {"port": 7000, "external": False, "name": "api"}],
        "templatePorts": [{"port": 8080, "newPort": 8443}], "removePorts": [6006], "command": "",
        "volumes": [{"storage": "pv-net", "mountPath": "/data"}],
        "localVolumes": [{"name": "scratch", "mountPath": "/scratch", "sizeGb": 50}], "detachStorages": ["pv-old"],
        "allowNodeMigration": True, "allowDataLoss": False, "dropWatchedFolders": ["/workspace/out"],
        "maxPricePerHourUsd": "0.5",
    }
    assert isinstance(updated, PodUpdated) and updated.transaction_id == 900 and updated.renamed_only is False
    assert updated.estimate.changes[0].startswith("GPU") and updated.estimate.restarts is True


@pytest.mark.parametrize("kwargs, body", [
    (dict(name="renamed"), {"name": "renamed"}),
    (dict(command=""), {"command": ""}),                              # "" = back to the template's command
    (dict(command="sleep infinity"), {"command": "sleep infinity"}),
    (dict(env={"A": 1}), {"env": {"A": "1"}}),
    (dict(remove_ports=8888), {"removePorts": [8888]}),
    (dict(detach_storages="pv-a", max_price_per_hour="0.2"), {"detachStorages": ["pv-a"], "maxPricePerHourUsd": "0.2"}),
    (dict(gpu_count=3, env={}, ports=[], volumes=None, remove_env=[]), {"gpuCount": 3}),   # empty means nothing
])
def test_update_pod_sends_only_what_is_given(kwargs, body):
    rec = Recorder((202, {"podName": "p-0", "workspace": "ws", "accepted": True, "transactionId": None,
                          "renamedOnly": True, "estimate": {}}))
    updated = sync_client(rec).update_pod("p-0", "ws", **kwargs)
    assert rec.body() == body
    assert updated.renamed_only is True and updated.transaction_id is None


def test_enable_folder_saving_is_a_change_only_when_true():
    rec = Recorder((202, {"podName": "p-0", "workspace": "ws", "accepted": True, "transactionId": 901,
                          "renamedOnly": False, "estimate": POD_UPDATE_ESTIMATE}))
    sync_client(rec).update_pod("p-0", "ws", enable_folder_saving=True)
    assert rec.body() == {"enableFolderSaving": True}
    with pytest.raises(ValueError):          # False asks for nothing — there is no change to send
        sync_client(Recorder()).update_pod("p-0", "ws", enable_folder_saving=False)
    with pytest.raises(ValueError):
        sync_client(Recorder()).update_pod("p-0", "ws", enable_folder_saving="yes")


def test_a_running_pods_template_folder_cannot_be_moved():
    with pytest.raises(ValueError, match="can't be moved"):
        sync_client(Recorder()).set_watched_folders("p-0", "ws", expected_version=1,
                                                    template={"/outputs": {"path": "/data/out"}})


def test_estimate_pod_update():
    from meshive import PodUpdateEstimate

    rec = Recorder((200, POD_UPDATE_ESTIMATE))
    est = sync_client(rec).estimate_pod_update("p-0", "ws", gpu_model="RTX 4090", env={"HF_HOME": "/data/hf"})
    assert rec.last.method == "POST" and rec.last.url.path == "/v1/sdk/pods/p-0/estimate"
    assert rec.body() == {"gpuModel": "RTX 4090", "env": {"HF_HOME": "/data/hf"}}
    assert isinstance(est, PodUpdateEstimate) and est.pod_name == "p-0" and est.name == "agent-pod"
    assert est.price_per_hour == "0.31" and est.current_price_per_hour == "0.068" and est.restarts is True
    assert len(est.changes) == 2 and est.breakdown == {"gpu": "0.31"} and est.note == "The running pod restarts."
    bare = PodUpdateEstimate.from_dict({"podName": "p-0"})          # an older or partial answer
    assert bare.restarts is None and bare.current_price_per_hour is None and bare.changes == []
    assert bare.scratch_disk is None and bare.warnings == []


def test_estimates_read_the_scratch_disk_and_warnings():
    from meshive import PodEstimate, PodUpdateEstimate

    body = {"pricePerHourUsd": "1.002", "breakdown": {"gpu": "1", "scratch_disk": "0.002"},
            "scratchDisk": {"paths": ["/workspace"], "newPaths": ["/workspace"], "initialGb": 20,
                            "pricePerHourUsd": "0.002"},
            "warnings": [{"code": "deletes_scratch_disk", "message": "Deletes the scratch disk at /mnt and its files."},
                         {"code": "x"}, "junk"]}
    for cls in (PodEstimate, PodUpdateEstimate):
        est = cls.from_dict(body)
        assert est.scratch_disk == {"paths": ["/workspace"], "new_paths": ["/workspace"], "initial_gb": 20,
                                    "price_per_hour": "0.002", "total_price_per_hour": None}
        assert est.warnings == [{"code": "deletes_scratch_disk",
                                 "message": "Deletes the scratch disk at /mnt and its files."}]
        assert est.breakdown["scratch_disk"] == "0.002"
    old = PodEstimate.from_dict({"pricePerHourUsd": "1"})             # a server without scratch disk reporting
    assert old.scratch_disk is None and old.warnings == []


def test_update_estimate_reads_what_a_kept_scratch_disk_costs():
    """price_per_hour is only what the request creates ("0" for a disk the pod keeps); the server's total says what
    the disks cost per hour after it."""
    from meshive import PodUpdateEstimate

    est = PodUpdateEstimate.from_dict({"scratchDisk": {"paths": ["/workspace"], "newPaths": [], "initialGb": 20,
                                                       "pricePerHourUsd": "0", "totalPricePerHourUsd": "0.00208333"}})
    assert est.scratch_disk["price_per_hour"] == "0" and est.scratch_disk["total_price_per_hour"] == "0.00208333"


def test_pod_scratch_disks():
    from meshive import Pod

    pod = Pod.from_dict({"podName": "p-0", "hasUnpreservedWorkspace": True,
                         "scratchDisks": [{"path": "/workspace", "sizeGib": 20.4, "pricePerHour": "0.00208"}]})
    assert pod.scratch_disks == [{"path": "/workspace", "size_gib": 20.4, "price_per_hour": "0.00208"}]
    assert Pod.from_dict({"podName": "p-0", "scratchDisks": []}).scratch_disks == []
    assert Pod.from_dict({"podName": "p-0"}).scratch_disks is None    # a server that doesn't say


def test_pod_folder_disks():
    from meshive import Pod

    pod = Pod.from_dict({"podName": "p-0", "hasUnpreservedWorkspace": False, "scratchDisks": [],
                         "folderDisks": ["/outputs", "/workspace/ComfyUI/models/vae"]})
    assert pod.folder_disks == ["/outputs", "/workspace/ComfyUI/models/vae"]
    assert pod.has_unpreserved_workspace is False and pod.scratch_disks == []
    assert Pod.from_dict({"podName": "p-0", "folderDisks": []}).folder_disks == []
    for d in ({}, {"folderDisks": None}, {"folderDisks": "/outputs"}):          # a server that doesn't say
        assert Pod.from_dict({"podName": "p-0", **d}).folder_disks is None


@pytest.mark.parametrize("kwargs", [
    dict(), dict(allow_node_migration=True, allow_data_loss=True), dict(drop_watched_folders=["/x"]),
    dict(max_price_per_hour=1), dict(name="p", allow_data_loss="false"), dict(name="p", allow_node_migration=1),
    dict(name=" "), dict(gpu_model=""), dict(cpu_line=" "), dict(template_id=True), dict(template_id=-1),
    dict(gpu_count=0), dict(vcpu="8"), dict(rental_type="hourly"), dict(env={"A": "1"}, secret_keys=["B"]),
    dict(secret_keys=["A"]), dict(remove_env=[""]), dict(remove_ports=[70000]), dict(remove_ports=["80"]),
    dict(ports=[True]), dict(template_ports=[8080]), dict(volumes=[("pv", "data")]), dict(command=5),
    dict(local_volumes=[{"name": "s", "mount_path": "/s"}]), dict(detach_storages=[None]),
    dict(name="p", max_price_per_hour="free"),
])
def test_pod_update_shape_errors(kwargs):
    rec = Recorder((202, {}))
    c = sync_client(rec)
    with pytest.raises(ValueError):
        c.update_pod("p-0", "ws", **kwargs)
    with pytest.raises(ValueError):
        c.estimate_pod_update("p-0", "ws", **kwargs)
    assert rec.requests == []


@pytest.mark.parametrize("status, detail, exc", [
    (409, {"title": "Node Migration Required", "message": "The pod's machine can't fit this change."}, ConflictError),
    (409, {"title": "Data Loss Consent Required", "message": "consent required"}, ConflictError),
    (409, {"title": "Resource values need confirmation", "message": "pass ramGb"}, ConflictError),
    (400, {"title": "Watched folders would be removed", "message": "…", "code": "harvest_roots_orphaned",
           "paths": ["/workspace/out"]}, MeshiveAPIError),
    (400, {"title": "Nothing To Change", "message": "The pod already has these settings."}, MeshiveAPIError),
    (402, {"title": "Insufficient Credit", "message": "top up"}, InsufficientCreditError),
])
def test_pod_update_refusals_come_back_as_they_are(status, detail, exc):
    rec = Recorder((status, {"detail": detail}))
    with pytest.raises(exc) as err:
        sync_client(rec).update_pod("p-0", "ws", gpu_model="RTX 4090")
    assert err.value.title == detail["title"] and err.value.raw["detail"] == detail and len(rec.requests) == 1


def test_pod_update_on_older_servers():
    with pytest.raises(NotFoundError, match="does not support pod editing"):
        sync_client(Recorder((405, {"detail": "Method Not Allowed"}))).update_pod("p-0", "ws", name="x")
    with pytest.raises(NotFoundError, match="does not support pod editing"):
        sync_client(Recorder((404, {"detail": "Not Found"}))).estimate_pod_update("p-0", "ws", name="x")
    with pytest.raises(NotFoundError) as err:      # a missing pod keeps the server's titled 404
        sync_client(Recorder((404, {"detail": {"title": "Pod Not Found", "message": "x"}}))).update_pod(
            "p-9", "ws", name="x")
    assert err.value.title == "Pod Not Found"


def test_async_pod_and_storage_edit():
    pod = Recorder((200, POD_UPDATE_ESTIMATE),
                   (202, {"podName": "p-0", "workspace": "ws", "accepted": True, "transactionId": 900,
                          "estimate": POD_UPDATE_ESTIMATE}))
    storage = Recorder((200, STORAGE_UPDATE_ESTIMATE),
                       (202, {"pvName": "pv-1", "workspace": "ws", "transactionId": 77, "estimate": STORAGE_UPDATE_ESTIMATE}))

    async def run():
        async with async_client(pod) as c:
            est = await c.estimate_pod_update("p-0", "ws", gpu_model="RTX 4090")
            updated = await c.update_pod("p-0", "ws", gpu_model="RTX 4090", allow_node_migration=True,
                                         idempotency_key="edit-0002")
        async with async_client(storage) as c:
            s_est = await c.estimate_storage_update("pv-1", "ws", size_gb=200)
            s_upd = await c.update_storage("pv-1", "ws", size_gb=200)
        with pytest.raises(ValueError):
            await async_client(pod).update_pod("p-0", "ws")
        return est, updated, s_est, s_upd

    est, updated, s_est, s_upd = asyncio.run(run())
    assert est.restarts and updated.transaction_id == 900
    assert pod.requests[1].method == "PATCH" and pod.body(1) == {"gpuModel": "RTX 4090", "allowNodeMigration": True}
    assert pod.requests[1].headers["Idempotency-Key"] == "edit-0002"
    assert s_est.size_gb == 200 and s_upd.transaction_id == 77 and storage.requests[1].method == "PATCH"


# Gated model sets (Hugging Face license): the files download with the user's own workspace token.

GATED_MODEL_SETS = {"templateId": 483, "selectable": False,
                    "reason": "This template adds its own model set when the pod is created.",
                    "modelSets": [{
                        "slug": "flux3-klein", "name": "FLUX 3 Image Klein", "hfTokenRequired": True,
                        "gatedSources": [{"hf_repo": "black-forest-labs/flux-3-image-klein-comfy",
                                          "url": "https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy",
                                          "mode": "auto"}],
                        "items": [{"entrySlug": "dm", "name": "dm", "category": "diffusion_model", "hfGated": "auto"},
                                  {"entrySlug": "vae", "name": "vae", "category": "vae"}]}]}


def test_list_model_sets_parses_gated_sets():
    from meshive import ModelSetGatedSource

    sets = sync_client(Recorder((200, GATED_MODEL_SETS))).list_model_sets("ws", 483)
    s, = sets
    assert s.hf_token_required is True
    assert s.gated_sources == [ModelSetGatedSource(
        hf_repo="black-forest-labs/flux-3-image-klein-comfy",
        url="https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy", mode="auto")]
    assert [i.hf_gated for i in s.items] == ["auto", None]
    plain, = sync_client(Recorder((200, MODEL_SETS))).list_model_sets("ws", 457)
    assert plain.hf_token_required is False and plain.gated_sources == []


def test_create_pod_with_an_hf_token_waits_long():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 7, "estimate": ESTIMATE}))
    sync_client(rec).create_pod("p", 483, workspace="ws", gpu_model="RTX 5090", hf_token_id=4)
    assert rec.body()["hfTokenId"] == 4 and "modelSet" not in rec.body()
    assert rec.last.extensions["timeout"]["read"] == 900.0     # the server links the set's files before it answers
    sync_client(rec).create_pod("p", 483, workspace="ws", gpu_model="RTX 5090")
    assert "hfTokenId" not in rec.body() and rec.last.extensions["timeout"]["read"] < 900
    rec = Recorder((200, ESTIMATE))
    sync_client(rec).estimate_pod("p", 483, workspace="ws", hf_token_id=4)
    assert rec.body()["hfTokenId"] == 4
    for bad in (" ", True, 0):
        with pytest.raises(ValueError, match="hf_token_id"):
            sync_client(rec).estimate_pod("p", 483, workspace="ws", hf_token_id=bad)


def test_async_create_pod_sends_the_hf_token():
    rec = Recorder((202, {"name": "p", "workspace": "ws", "transactionId": 7, "estimate": ESTIMATE}))

    async def main():
        async with async_client(rec) as client:
            await client.create_pod("p", 483, workspace="ws", hf_token_id=4)

    asyncio.run(main())
    assert rec.body()["hfTokenId"] == 4 and rec.last.extensions["timeout"]["read"] == 900.0


# --- 1.5.0: task output filter -------------------------------------------------------------------------------

TASK_ACCEPTED = {"externalId": "task_1", "name": "train", "namespaceName": "ws", "status": "queued"}
TASK_ESTIMATE = {"pricePerHourUsd": None, "maxCostUsd": None, "maxDurationS": 3600, "resources": {}}


def _task_rec(task: dict) -> Recorder:
    return Recorder((202, {"task": task, "estimate": TASK_ESTIMATE}))


def test_task_output_include_is_sent_as_a_list_only_when_given():
    rec = _task_rec({**TASK_ACCEPTED, "outputInclude": ["*.safetensors", "samples/*.png"]})
    c = sync_client(rec)
    with warnings.catch_warnings():
        warnings.simplefilter("error")             # the server kept the filter: no warning
        submitted = c.submit_task("train", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g",
                                  output_include=["*.safetensors", "samples/*.png"])
    assert rec.body()["outputInclude"] == ["*.safetensors", "samples/*.png"]
    assert submitted.task.output_include == ["*.safetensors", "samples/*.png"]

    rec = Recorder((200, TASK_ESTIMATE))
    sync_client(rec).estimate_task("t", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g",
                                   output_include="checkpoints/")
    assert rec.body()["outputInclude"] == ["checkpoints/"]           # one glob → a one-item list

    for unused in (None, [], ()):
        rec = Recorder((200, TASK_ESTIMATE))
        sync_client(rec).estimate_task("t", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g",
                                       output_include=unused)
        assert "outputInclude" not in rec.body()                     # not sent when unused: every file uploads
    rec = _task_rec(TASK_ACCEPTED)
    with warnings.catch_warnings():
        warnings.simplefilter("error")             # nothing asked for, nothing to warn about
        sync_client(rec).submit_task("t", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g")
    assert "outputInclude" not in rec.body()


@pytest.mark.parametrize("bad", ["", " ", ["*.png", ""], [None], [3], 3, {"*.png": True}])
def test_task_output_include_shape_is_checked_before_sending(bad):
    rec = Recorder((200, TASK_ESTIMATE))
    with pytest.raises(ValueError, match="output_include"):
        sync_client(rec).estimate_task("t", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g",
                                       output_include=bad)
    assert rec.requests == []


def test_task_output_include_patterns_are_left_to_the_server():
    # The pattern rules (leading /outputs, negation, limits) are the server's; the SDK sends what it is given.
    rec = Recorder((200, TASK_ESTIMATE))
    sync_client(rec).estimate_task("t", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g",
                                   output_include=["/outputs/a.png", "!b.png", "**/c"])
    assert rec.body()["outputInclude"] == ["/outputs/a.png", "!b.png", "**/c"]


def test_submit_task_warns_when_the_server_drops_the_output_filter():
    rec = _task_rec(TASK_ACCEPTED)                 # an older server: no outputInclude on the task
    with pytest.warns(RuntimeWarning, match="ignores output_include; every file in /outputs will be uploaded") as caught:
        submitted = sync_client(rec).submit_task("t", "print(1)", workspace="ws", image="img",
                                                 cpu_preset="micro-2c8g", output_include="*.png")
    assert caught[0].filename == __file__          # points at the caller, not inside the SDK
    assert "(task task_1 was submitted)" in str(caught[0].message)
    assert submitted.task.task_id == "task_1" and submitted.task.output_include is None


def test_submit_task_names_the_task_when_warnings_are_errors():
    # Warnings turned into errors lose the return value, but the task already exists: the error must say which one.
    rec = _task_rec(TASK_ACCEPTED)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(RuntimeWarning, match=r"\(task task_1 was submitted\)"):
            sync_client(rec).submit_task("t", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g",
                                         output_include="*.png")
    assert len(rec.requests) == 1                  # submitted once; nothing is retried behind the caller's back


def test_async_task_methods_take_the_output_filter():
    estimate = Recorder((200, TASK_ESTIMATE))
    kept = _task_rec({**TASK_ACCEPTED, "outputInclude": ["*.png"]})
    dropped = _task_rec(TASK_ACCEPTED)

    async def run():
        async with async_client(estimate) as c:
            await c.estimate_task("t", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g",
                                  output_include=["*.png"])
        async with async_client(kept) as c:
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                first = await c.submit_task("t", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g",
                                            output_include="*.png")
        async with async_client(dropped) as c:
            with pytest.warns(RuntimeWarning, match="ignores output_include") as caught:
                await c.submit_task("t", "print(1)", workspace="ws", image="img", cpu_preset="micro-2c8g",
                                    output_include="*.png")
        return first, caught

    first, caught = asyncio.run(run())
    assert estimate.body()["outputInclude"] == ["*.png"] and kept.body()["outputInclude"] == ["*.png"]
    assert first.task.output_include == ["*.png"] and caught[0].filename == __file__


# --- 1.6.0: workspaces ----------------------------------------------------------------------------------------

WORKSPACE_ESTIMATE = {"name": None, "pricePerHourUsd": "0",
                      "note": "A workspace costs nothing by itself. Pods, storage and tasks in it are billed as usual."}
WORKSPACE_CREATED = {"workspace": "my-workspace-ab12", "name": "my-workspace-ab12", "accepted": True,
                     "transactionId": 321, "estimate": WORKSPACE_ESTIMATE}


def _listed(status, namespace="my-workspace-ab12", name=None):
    return {"namespaceName": namespace, "workspaceName": name or namespace, "description": "", "memberCount": 1,
            "status": status, "pricePerHour": "0", "resources": {"pod": 0, "storage": 0, "serverless": 0}}


def _workspace_list(*items):
    return httpx.Response(200, json=list(items))


@pytest.fixture
def clock(monkeypatch, slept):
    """A clock that only moves when the code sleeps, so a wait can run to its deadline without waiting for real."""
    now = [0.0]

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(_client.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(_client.time, "sleep", sleep)
    return now


def test_workspace_body_sends_a_name_only_when_given():
    assert _write.workspace_body(None) == {}
    assert _write.workspace_body("") == _write.workspace_body("   ") == {}     # the server generates one for blank too
    assert _write.workspace_body("  research ") == {"name": "research"}
    for bad in (3, ["a"]):
        with pytest.raises(ValueError, match="name"):
            _write.workspace_body(bad)


def test_create_workspace_builds_request_and_parses():
    rec = Recorder((202, {**WORKSPACE_CREATED, "name": "research", "estimate": {**WORKSPACE_ESTIMATE, "name": "research"}}))
    created = sync_client(rec).create_workspace(" research ", idempotency_key="ws-key-0001")
    assert isinstance(created, WorkspaceCreated)
    assert rec.last.method == "POST" and rec.last.url.path == "/v1/sdk/workspaces" and not rec.last.url.params
    assert rec.last.headers["Idempotency-Key"] == "ws-key-0001" and rec.body() == {"name": "research"}
    assert (created.workspace, created.name, created.transaction_id) == ("my-workspace-ab12", "research", 321)
    assert isinstance(created.estimate, WorkspaceEstimate) and created.estimate.name == "research"
    assert created.estimate.price_per_hour == "0" and "costs nothing" in created.estimate.note
    assert created.raw["workspace"] == "my-workspace-ab12"


def test_create_workspace_without_a_name_sends_an_empty_body_and_a_generated_key(slept):
    rec = Recorder((503, {"detail": {"title": "Scheduling Busy", "message": "busy"}}), (202, WORKSPACE_CREATED))
    created = sync_client(rec).create_workspace()
    assert created.workspace == "my-workspace-ab12" and created.estimate.name is None
    assert [r.content for r in rec.requests] == [b"{}", b"{}"]
    keys = {r.headers["Idempotency-Key"] for r in rec.requests}
    assert len(keys) == 1 and keys != {""}                   # the retry resends the key, so it can't create twice


def test_estimate_workspace_builds_request_and_creates_nothing():
    rec = Recorder((200, {**WORKSPACE_ESTIMATE, "name": "research"}))
    est = sync_client(rec).estimate_workspace(" research ")
    assert isinstance(est, WorkspaceEstimate) and (est.name, est.price_per_hour) == ("research", "0")
    assert rec.last.method == "POST" and rec.last.url.path == "/v1/sdk/workspaces/estimate"
    assert not rec.last.url.params and rec.body() == {"name": "research"}
    rec = Recorder((200, WORKSPACE_ESTIMATE))
    est = sync_client(rec).estimate_workspace()
    assert est.name is None and "billed as usual" in est.note and rec.body() == {}
    with pytest.raises(TypeError):                           # nothing to replay: an estimate takes no idempotency key
        sync_client(rec).estimate_workspace("x", idempotency_key="k")


def test_workspace_name_shape_is_checked_before_sending():
    rec = Recorder((202, WORKSPACE_CREATED))
    for call in (lambda c: c.create_workspace(7), lambda c: c.estimate_workspace(["a"])):
        with pytest.raises(ValueError, match="name"):
            call(sync_client(rec))
    assert rec.requests == []


@pytest.mark.parametrize("answer", [(405, {"detail": "Method Not Allowed"}), (404, {"detail": "Not Found"})])
def test_workspace_creation_on_an_older_server(answer):
    for call in (lambda c: c.create_workspace("research"), lambda c: c.estimate_workspace("research")):
        with pytest.raises(NotFoundError, match="does not support workspace creation"):
            call(sync_client(Recorder(answer)))


def test_workspace_creation_errors_from_the_server_pass_through(slept):
    taken = {"detail": {"title": "Name Taken", "message": "You already have a workspace named research."}}
    with pytest.raises(ConflictError) as err:
        sync_client(Recorder((409, taken))).create_workspace("research")
    assert err.value.title == "Name Taken" and "research" in err.value.message
    with pytest.raises(PermissionDeniedError):               # a read-only key can't create, but can estimate
        sync_client(Recorder((403, {"detail": {"title": "Forbidden", "message": "write scope"}}))).create_workspace()
    with pytest.raises(NotFoundError) as err:                # a 404 that has a title is the server's answer, not an old server
        sync_client(Recorder((404, {"detail": {"title": "Not Found", "message": "x"}}))).create_workspace()
    assert err.value.title == "Not Found" and "does not support" not in str(err.value)
    busy = (503, {"detail": {"title": "No Cluster Available", "message": "try later"}})
    rec = Recorder(busy)
    with pytest.raises(MeshiveAPIError) as err:
        sync_client(rec, max_retries=1).create_workspace("research")
    assert err.value.status_code == 503 and err.value.title == "No Cluster Available" and len(rec.requests) == 2


def test_async_workspace_methods_mirror_sync():
    created = Recorder((202, WORKSPACE_CREATED))
    estimate = Recorder((200, {**WORKSPACE_ESTIMATE, "name": "research"}))
    old = Recorder((405, {"detail": "Method Not Allowed"}))

    async def main():
        async with async_client(created) as c:
            made = await c.create_workspace(idempotency_key="ws-key-0002")
        async with async_client(estimate) as c:
            est = await c.estimate_workspace("research")
        async with async_client(old) as c:
            with pytest.raises(NotFoundError, match="does not support workspace creation"):
                await c.create_workspace("research")
            with pytest.raises(NotFoundError, match="does not support workspace creation"):
                await c.estimate_workspace()
            with pytest.raises(ValueError, match="name"):
                await c.create_workspace(7)
        return made, est

    made, est = asyncio.run(main())
    assert made.workspace == "my-workspace-ab12" and created.last.url.path == "/v1/sdk/workspaces"
    assert created.last.headers["Idempotency-Key"] == "ws-key-0002" and created.body() == {}
    assert est.name == "research" and estimate.last.url.path == "/v1/sdk/workspaces/estimate"
    assert len(old.requests) == 2                            # the malformed name never left the client


# Renaming and deleting a workspace

WS_ID = "ab12cd34ef567890"
WS_UPDATE_ESTIMATE = {"workspace": WS_ID, "currentName": "research", "name": "research-2"}
WS_UPDATED = {"workspace": WS_ID, "name": "research-2"}
WS_DELETE_CHECK = {"workspace": WS_ID, "name": "research", "deletable": True, "blockers": {}}
WS_DELETE_BLOCKED = {"workspace": WS_ID, "name": "research", "deletable": False,
                     "blockers": {"assets": 3, "operations_in_progress": 1}}
WS_DELETED = {"resource": "workspace", "id": WS_ID, "workspace": WS_ID, "action": "delete", "accepted": True,
              "result": {"message": "Workspace deletion initiated"}}
WS_NOT_EMPTY = {"detail": {"title": "Workspace Not Empty", "message": "It still holds 3 assets.",
                           "blockers": {"assets": 3}}}


def test_workspace_update_body_refuses_a_blank_name():
    assert _write.workspace_update_body("  research-2 ") == {"name": "research-2"}
    for bad in ("", "   ", None, 3, ["a"]):                  # never "let the server generate one": that would rename at random
        with pytest.raises(ValueError, match="name"):
            _write.workspace_update_body(bad)


def test_update_workspace_builds_request_and_parses():
    rec = Recorder((200, WS_UPDATED))
    updated = sync_client(rec).update_workspace(WS_ID, name=" research-2 ", idempotency_key="ws-key-0003")
    assert (updated.workspace, updated.name) == (WS_ID, "research-2") and updated.raw["workspace"] == WS_ID
    assert rec.last.method == "PATCH" and rec.last.url.path == f"/v1/sdk/workspaces/{WS_ID}" and not rec.last.url.params
    assert rec.last.headers["Idempotency-Key"] == "ws-key-0003" and rec.body() == {"name": "research-2"}


def test_update_workspace_name_is_keyword_only():
    client = sync_client(Recorder((200, WS_UPDATED)))
    with pytest.raises(TypeError):
        client.update_workspace(WS_ID, "research-2")
    with pytest.raises(TypeError):
        client.update_workspace(WS_ID)


def test_estimate_workspace_update_builds_request_and_changes_nothing():
    rec = Recorder((200, WS_UPDATE_ESTIMATE))
    est = sync_client(rec).estimate_workspace_update(WS_ID, name="research-2")
    assert (est.workspace, est.current_name, est.name) == (WS_ID, "research", "research-2")
    assert rec.last.method == "POST" and rec.last.url.path == f"/v1/sdk/workspaces/{WS_ID}/estimate"
    assert not rec.last.url.params and rec.body() == {"name": "research-2"}
    with pytest.raises(TypeError):                           # nothing to replay: an estimate takes no idempotency key
        sync_client(rec).estimate_workspace_update(WS_ID, name="x", idempotency_key="k")


def test_check_workspace_delete_is_a_read():
    rec = Recorder((200, WS_DELETE_BLOCKED))
    check = sync_client(rec).check_workspace_delete(WS_ID)
    assert rec.last.method == "GET" and rec.last.url.path == f"/v1/sdk/workspaces/{WS_ID}/delete-check"
    assert "Idempotency-Key" not in rec.last.headers and rec.last.content == b""
    assert check.deletable is False and check.blockers == {"assets": 3, "operations_in_progress": 1}
    check = sync_client(Recorder((200, WS_DELETE_CHECK))).check_workspace_delete(WS_ID)
    assert check.deletable is True and check.blockers == {} and (check.workspace, check.name) == (WS_ID, "research")


def test_delete_workspace_builds_request_and_parses():
    rec = Recorder((202, WS_DELETED))
    action = sync_client(rec).delete_workspace(WS_ID, idempotency_key="ws-key-0004")
    assert isinstance(action, ResourceAction)
    assert (action.resource, action.id, action.workspace, action.action) == ("workspace", WS_ID, WS_ID, "delete")
    assert action.accepted is True and action.result == {"message": "Workspace deletion initiated"}
    assert rec.last.method == "DELETE" and rec.last.url.path == f"/v1/sdk/workspaces/{WS_ID}"
    assert not rec.last.url.params and rec.last.content == b""          # never a force flag
    assert rec.last.headers["Idempotency-Key"] == "ws-key-0004"
    bare = sync_client(Recorder((202, {"id": WS_ID, "action": "delete"}))).delete_workspace(WS_ID)
    assert bare.resource == "workspace"


def test_delete_workspace_retry_resends_the_key(slept):
    rec = Recorder((503, {"detail": {"title": "Scheduling Busy", "message": "busy"}}), (202, WS_DELETED))
    action = sync_client(rec).delete_workspace(WS_ID)
    assert action.id == WS_ID and len(rec.requests) == 2
    keys = {r.headers["Idempotency-Key"] for r in rec.requests}
    assert len(keys) == 1 and keys != {""}                   # a replay, not a second delete that finds nothing to delete


def test_workspace_id_is_encoded_and_checked_before_sending():
    rec = Recorder((200, WS_UPDATED))
    client = sync_client(rec)
    client.update_workspace("../me", name="x")
    assert rec.last.url.raw_path == b"/v1/sdk/workspaces/..%252Fme"        # can't change the path structure
    client.delete_workspace("a/b")
    assert rec.last.url.raw_path == b"/v1/sdk/workspaces/a%252Fb"
    client.estimate_workspace_update("a/b", name="x")
    assert rec.last.url.raw_path == b"/v1/sdk/workspaces/a%252Fb/estimate"
    client.check_workspace_delete("a/b")
    assert rec.last.url.raw_path == b"/v1/sdk/workspaces/a%252Fb/delete-check"
    sent = len(rec.requests)
    for call in (lambda: client.update_workspace("", name="x"), lambda: client.update_workspace(" ", name="x"),
                 lambda: client.update_workspace(WS_ID, name=""), lambda: client.update_workspace(WS_ID, name="  "),
                 lambda: client.estimate_workspace_update("", name="x"), lambda: client.estimate_workspace_update(WS_ID, name=" "),
                 lambda: client.check_workspace_delete(""), lambda: client.delete_workspace(" "),
                 lambda: client.delete_workspace(None)):
        with pytest.raises(ValueError):
            call()
    assert len(rec.requests) == sent


@pytest.mark.parametrize("workspace", [".", ".."])
def test_dot_segments_are_refused_before_sending(workspace):
    # httpx collapses them, so /workspaces/./estimate would reach the estimate for creating a workspace.
    rec = Recorder((200, WS_UPDATED))
    client = sync_client(rec)
    for call in (lambda: client.estimate_workspace_update(workspace, name="x"),
                 lambda: client.update_workspace(workspace, name="x"),
                 lambda: client.check_workspace_delete(workspace), lambda: client.delete_workspace(workspace)):
        with pytest.raises(ValueError, match="workspace"):
            call()
    assert rec.requests == []


@pytest.mark.parametrize("answer", [(405, {"detail": "Method Not Allowed"}), (404, {"detail": "Not Found"})])
@pytest.mark.parametrize("call, feature", [
    (lambda c: c.update_workspace(WS_ID, name="x"), "workspace renaming"),
    (lambda c: c.estimate_workspace_update(WS_ID, name="x"), "workspace renaming"),
    (lambda c: c.check_workspace_delete(WS_ID), "workspace deletion"),
    (lambda c: c.delete_workspace(WS_ID), "workspace deletion"),
])
def test_workspace_rename_and_delete_on_an_older_server(answer, call, feature):
    with pytest.raises(NotFoundError, match=f"does not support {feature}"):
        call(sync_client(Recorder(answer)))


def test_delete_workspace_not_empty_keeps_the_blockers():
    with pytest.raises(ConflictError) as err:
        sync_client(Recorder((409, WS_NOT_EMPTY))).delete_workspace(WS_ID)
    assert err.value.title == "Workspace Not Empty" and "3 assets" in err.value.message
    assert err.value.raw["detail"]["blockers"] == {"assets": 3}


def test_workspace_rename_and_delete_errors_from_the_server_pass_through():
    taken = {"detail": {"title": "Name Taken", "message": "You already have a workspace named research."}}
    missing = {"detail": {"title": "Workspace Not Found", "message": "No such workspace."}}
    for call in (lambda c: c.update_workspace(WS_ID, name="research"), lambda c: c.estimate_workspace_update(WS_ID, name="research")):
        with pytest.raises(ConflictError) as err:
            call(sync_client(Recorder((409, taken))))
        assert err.value.title == "Name Taken"
    for call in (lambda c: c.update_workspace(WS_ID, name="x"), lambda c: c.estimate_workspace_update(WS_ID, name="x"),
                 lambda c: c.check_workspace_delete(WS_ID), lambda c: c.delete_workspace(WS_ID)):
        with pytest.raises(NotFoundError) as err:            # a 404 that has a title is the server's answer, not an old server
            call(sync_client(Recorder((404, missing))))
        assert err.value.title == "Workspace Not Found" and "does not support" not in str(err.value)
        with pytest.raises(PermissionDeniedError):           # a viewer can't change a workspace
            call(sync_client(Recorder((403, {"detail": {"title": "Forbidden", "message": "Not an admin"}}))))


def test_async_workspace_rename_and_delete_mirror_sync():
    updated = Recorder((200, WS_UPDATED))
    estimate = Recorder((200, WS_UPDATE_ESTIMATE))
    check = Recorder((200, WS_DELETE_BLOCKED))
    deleted = Recorder((202, {"id": WS_ID, "action": "delete"}))
    old = Recorder((405, {"detail": "Method Not Allowed"}))
    not_empty = Recorder((409, WS_NOT_EMPTY))

    async def main():
        async with async_client(updated) as c:
            renamed = await c.update_workspace(WS_ID, name=" research-2 ", idempotency_key="ws-key-0005")
        async with async_client(estimate) as c:
            est = await c.estimate_workspace_update(WS_ID, name="research-2")
        async with async_client(check) as c:
            result = await c.check_workspace_delete(WS_ID)
        async with async_client(deleted) as c:
            action = await c.delete_workspace(WS_ID, idempotency_key="ws-key-0006")
        async with async_client(not_empty) as c:
            with pytest.raises(ConflictError) as err:
                await c.delete_workspace(WS_ID)
            assert err.value.raw["detail"]["blockers"] == {"assets": 3}
        async with async_client(old) as c:
            with pytest.raises(NotFoundError, match="does not support workspace renaming"):
                await c.update_workspace(WS_ID, name="x")
            with pytest.raises(NotFoundError, match="does not support workspace renaming"):
                await c.estimate_workspace_update(WS_ID, name="x")
            with pytest.raises(NotFoundError, match="does not support workspace deletion"):
                await c.check_workspace_delete(WS_ID)
            with pytest.raises(NotFoundError, match="does not support workspace deletion"):
                await c.delete_workspace(WS_ID)
            with pytest.raises(ValueError, match="name"):
                await c.update_workspace(WS_ID, name=" ")
            with pytest.raises(ValueError, match="workspace"):
                await c.delete_workspace("")
        return renamed, est, result, action

    renamed, est, result, action = asyncio.run(main())
    assert renamed.name == "research-2" and updated.last.method == "PATCH"
    assert updated.last.url.path == f"/v1/sdk/workspaces/{WS_ID}" and updated.body() == {"name": "research-2"}
    assert updated.last.headers["Idempotency-Key"] == "ws-key-0005"
    assert est.current_name == "research" and estimate.last.method == "POST"
    assert estimate.last.url.path == f"/v1/sdk/workspaces/{WS_ID}/estimate" and estimate.body() == {"name": "research-2"}
    assert result.blockers == {"assets": 3, "operations_in_progress": 1} and check.last.method == "GET"
    assert check.last.url.path == f"/v1/sdk/workspaces/{WS_ID}/delete-check"
    assert "Idempotency-Key" not in check.last.headers
    assert action.resource == "workspace" and action.id == WS_ID and deleted.last.method == "DELETE"
    assert deleted.last.url.path == f"/v1/sdk/workspaces/{WS_ID}" and not deleted.last.url.params
    assert deleted.last.headers["Idempotency-Key"] == "ws-key-0006"
    assert len(old.requests) == 4                            # the malformed arguments never left the client


# wait_for_workspace

def test_wait_for_workspace_returns_when_running(slept):
    handler, calls = _counting_handler([_workspace_list(_listed("running", name="Research"))])
    ws = sync_client(handler).wait_for_workspace("my-workspace-ab12")
    assert ws.status == "running" and ws.namespace_name == "my-workspace-ab12" and ws.workspace_name == "Research"
    assert calls["n"] == 1 and slept == []


def test_wait_for_workspace_polls_through_creating(slept):
    handler, calls = _counting_handler([_workspace_list(_listed("creating")), _workspace_list(_listed("creating")),
                                        _workspace_list(_listed("running"))])
    assert sync_client(handler).wait_for_workspace("my-workspace-ab12", interval=2.0).status == "running"
    assert calls["n"] == 3 and slept == [2.0, 2.0]


def test_wait_for_workspace_matches_the_id_not_the_display_name(slept):
    other = _listed("running", namespace="other-ns", name="my-workspace-ab12")     # someone's display name equals our id
    handler, calls = _counting_handler([_workspace_list(other, _listed("creating", name="Other name")),
                                        _workspace_list(other, _listed("running", name="Other name"))])
    ws = sync_client(handler).wait_for_workspace("my-workspace-ab12")
    assert ws.namespace_name == "my-workspace-ab12" and calls["n"] == 2


def test_wait_for_workspace_stops_at_once_on_error(slept):
    handler, calls = _counting_handler([_workspace_list(_listed("creating")), _workspace_list(_listed("error"))])
    with pytest.raises(MeshiveError, match="my-workspace-ab12 reached status 'error'") as err:
        sync_client(handler).wait_for_workspace("my-workspace-ab12")
    assert not isinstance(err.value, WaitTimeoutError) and calls["n"] == 2 and slept == [3.0]


def test_wait_for_workspace_waits_for_one_that_is_not_listed_yet(slept):
    # The list can lag a moment behind the create: the workspace is missing, then creating, then running.
    handler, calls = _counting_handler([_workspace_list(_listed("running", namespace="elsewhere")), _workspace_list(),
                                        _workspace_list(_listed("creating")), _workspace_list(_listed("running"))])
    assert sync_client(handler).wait_for_workspace("my-workspace-ab12").status == "running"
    assert calls["n"] == 4 and slept == [3.0, 3.0, 3.0]


def test_wait_for_workspace_waits_through_a_terminated_blip(slept):
    handler, calls = _counting_handler([_workspace_list(_listed("creating")), _workspace_list(_listed("terminated")),
                                        _workspace_list(_listed("running"))])
    assert sync_client(handler).wait_for_workspace("my-workspace-ab12").status == "running"
    assert calls["n"] == 3 and slept == [3.0, 3.0]


@pytest.mark.parametrize("statuses, last", [
    ([_listed("creating")], "creating"),
    ([_listed("creating"), _listed("terminated")], "terminated"),
    ([_listed("TERMINATED")], "TERMINATED"),
])
def test_wait_for_workspace_times_out_naming_the_last_status(clock, statuses, last):
    handler, calls = _counting_handler([_workspace_list(s) for s in statuses])
    with pytest.raises(WaitTimeoutError) as err:
        sync_client(handler).wait_for_workspace("my-workspace-ab12", timeout=10, interval=4)
    message = str(err.value)
    assert "my-workspace-ab12" in message and f"last status: {last})" in message
    assert "'terminated' means its setup failed" in message and isinstance(err.value, TimeoutError)
    assert calls["n"] == 4 and clock[0] == 10                # polls at 0, 4, 8, 10 and gives up at the deadline


def test_wait_for_workspace_times_out_when_it_never_shows_up(clock):
    handler, calls = _counting_handler([_workspace_list(_listed("running", namespace="elsewhere"))])
    with pytest.raises(WaitTimeoutError, match=r"workspace my-workspace-ab12 .*not in the workspace list"):
        sync_client(handler).wait_for_workspace("my-workspace-ab12", timeout=6, interval=3)
    assert calls["n"] == 3


def test_wait_for_workspace_remembers_the_last_status_it_saw(clock):
    handler, _ = _counting_handler([_workspace_list(_listed("creating")), _workspace_list()])
    with pytest.raises(WaitTimeoutError, match="last status: creating"):
        sync_client(handler).wait_for_workspace("my-workspace-ab12", timeout=6, interval=3)


def test_wait_for_workspace_checks_its_argument_first(slept):
    handler, calls = _counting_handler([_workspace_list(_listed("running"))])
    for bad in ("", "  ", None):
        with pytest.raises(ValueError, match="workspace"):
            sync_client(handler).wait_for_workspace(bad)
    assert calls["n"] == 0


def test_async_wait_for_workspace(slept):
    states = [_workspace_list(), _workspace_list(_listed("creating")), _workspace_list(_listed("terminated")),
              _workspace_list(_listed("running"))]
    handler, calls = _counting_handler(states)
    failing, failing_calls = _counting_handler([_workspace_list(_listed("creating")), _workspace_list(_listed("error"))])
    late, _ = _counting_handler([_workspace_list(_listed("creating"))])

    async def run():
        async with async_client(handler) as c:
            ws = await c.wait_for_workspace("my-workspace-ab12", interval=1.5)
        async with async_client(failing) as c:
            with pytest.raises(MeshiveError, match="status 'error'") as err:
                await c.wait_for_workspace("my-workspace-ab12")
        async with async_client(late) as c:
            with pytest.raises(WaitTimeoutError, match="last status: creating"):
                await c.wait_for_workspace("my-workspace-ab12", timeout=0.0)
            with pytest.raises(ValueError, match="workspace"):
                await c.wait_for_workspace(" ")
        return ws, err.value

    ws, error = asyncio.run(run())
    assert ws.status == "running" and calls["n"] == 4 and slept == [1.5, 1.5, 1.5, 3.0]
    assert not isinstance(error, WaitTimeoutError) and failing_calls["n"] == 2


# --- Asset changes and deletion ------------------------------------------------

ASSET_UPDATED = {"resource": "asset", "id": "asset_abc", "workspace": None, "action": "update", "accepted": True,
                 "result": {"assetExternalId": "asset_abc", "name": "imagenet", "assetType": "model"}}
ASSET_DELETED = {"resource": "asset", "id": "asset_abc", "workspace": "team-ns", "action": "delete",
                 "accepted": True, "result": {"status": "deleted"}}
FILE_DELETE_PLAN = {"action": "deleteFiles", "requestedFileCount": 3, "resolvedFileCount": 3, "activeFileCount": 3,
                    "deletableFileCount": 2, "blockedFileCount": 1, "staleFileCount": 0,
                    "activeTotalSizeBytes": 3 * 2**30, "assetExternalId": None, "assetName": "renders",
                    "assetDeletePath": None, "requiresAssetDelete": [],
                    "samplePaths": ["renders/a.png", "renders/b.png"]}
FILES_DELETED = {"results": [
    {"fileExternalId": "file_a", "relativePath": "renders/a.png", "status": "deleted", "reason": None},
    {"fileExternalId": "file_b", "relativePath": "renders/b.png", "status": "alreadyDeleted", "reason": None},
    {"fileExternalId": "file_c", "relativePath": "renders/c.png", "status": "blocked", "reason": "in_use"},
    {"fileExternalId": "file_d", "relativePath": "renders/d.png", "status": "failed", "reason": "storage error"}],
    "retiredAssetExternalIds": ["asset_single"]}


def test_asset_update_body_shape_and_local_checks():
    assert _write.asset_update_body(name="  imagenet ") == {"name": "imagenet"}
    assert _write.asset_update_body(asset_type=" Model") == {"assetType": "model"}
    assert _write.asset_update_body(name="x", asset_type="dataset") == {"name": "x", "assetType": "dataset"}
    with pytest.raises(ValueError, match="name or asset_type"):
        _write.asset_update_body()
    assert _write.asset_update_body(asset_type="Output") == {"assetType": "output"}     # the server decides which may
    for bad in ("", "   ", 3):
        with pytest.raises(ValueError, match="name"):
            _write.asset_update_body(name=bad)
    with pytest.raises(ValueError, match="asset_type"):
        _write.asset_update_body(asset_type="")


def test_update_asset_builds_request_and_parses():
    rec = Recorder((200, ASSET_UPDATED))
    updated = sync_client(rec).update_asset("asset_abc", name="imagenet", asset_type="model",
                                            idempotency_key="asset-key-0001")
    assert rec.last.method == "PATCH" and rec.last.url.path == "/v1/sdk/assets/asset_abc" and not rec.last.url.params
    assert rec.last.headers["Idempotency-Key"] == "asset-key-0001"
    assert rec.body() == {"name": "imagenet", "assetType": "model"}
    assert (updated.asset_id, updated.name, updated.asset_type, updated.replayed) == (
        "asset_abc", "imagenet", "model", False)
    with pytest.raises(TypeError):                         # changes are keyword-only
        sync_client(rec).update_asset("asset_abc", "imagenet")
    assert sync_client(_answer(200, ASSET_UPDATED, "true")).update_asset("asset_abc", name="x").replayed is True
    with pytest.raises(NotFoundError, match="does not support asset editing"):     # GET-only path on older servers
        sync_client(Recorder((405, {"detail": "Method Not Allowed"}))).update_asset("asset_abc", name="x")
    with pytest.raises(ConflictError) as err:                                      # titled errors pass through
        sync_client(Recorder((409, {"detail": {"title": "Asset Name Conflict", "message": "taken"}}))).update_asset(
            "asset_abc", name="x")
    assert err.value.title == "Asset Name Conflict"


def test_delete_asset_builds_request_and_parses():
    rec = Recorder((200, ASSET_DELETED))
    action = sync_client(rec).delete_asset("asset_abc", idempotency_key="asset-key-0002")
    assert isinstance(action, ResourceAction)
    assert (action.resource, action.id, action.workspace, action.action, action.result) == (
        "asset", "asset_abc", "team-ns", "delete", {"status": "deleted"})
    assert rec.last.method == "DELETE" and rec.last.url.path == "/v1/sdk/assets/asset_abc"
    assert not rec.last.url.params and rec.last.content == b""          # never a force flag
    assert rec.last.headers["Idempotency-Key"] == "asset-key-0002"
    with pytest.raises(NotFoundError, match="does not support asset deletion"):
        sync_client(Recorder((405, {"detail": "Method Not Allowed"}))).delete_asset("asset_abc")
    with pytest.raises(NotFoundError) as err:                            # a missing asset is not "unsupported"
        sync_client(Recorder((404, {"detail": {"title": "Asset Not Found", "message": "no such asset"}}))).delete_asset(
            "asset_x")
    assert "does not support" not in str(err.value)
    with pytest.raises(PermissionDeniedError):
        sync_client(Recorder((403, {"detail": {"title": "Asset Frozen", "message": "frozen"}}))).delete_asset("asset_abc")
    with pytest.raises(ValueError):
        sync_client(rec).delete_asset("..")


def test_asset_file_delete_body_selection_rules():
    assert _write.asset_file_delete_body(file_ids=["file_a", "file_b"]) == {"fileIds": ["file_a", "file_b"]}
    assert _write.asset_file_delete_body(file_ids="file_a") == {"fileIds": ["file_a"]}
    assert _write.asset_file_delete_body(asset_id="asset_abc", paths="renders/*", expected_file_count=0) == {
        "assetId": "asset_abc", "paths": ["renders/*"], "expectedFileCount": 0}
    for bad in ({}, {"asset_id": "asset_abc"}, {"paths": ["*.png"]}, {"file_ids": []},
                {"file_ids": ["file_a"], "asset_id": "asset_abc"}, {"file_ids": ["file_a"], "paths": ["*"]},
                {"file_ids": ["file_a", ""]}, {"asset_id": " ", "paths": ["*"]},
                {"file_ids": ["file_a"], "expected_file_count": -1},
                {"file_ids": ["file_a"], "expected_file_count": True}):
        with pytest.raises(ValueError):
            _write.asset_file_delete_body(**bad)
    assert len(_write.asset_file_delete_body(file_ids=[f"file_{i}" for i in range(1000)])["fileIds"]) == 1000
    with pytest.raises(ValueError, match="1000"):
        _write.asset_file_delete_body(file_ids=[f"file_{i}" for i in range(1001)])


def test_preview_asset_file_delete_is_a_read_and_parses():
    from meshive import AssetFileDeletePlan

    rec = Recorder((200, FILE_DELETE_PLAN))
    plan = sync_client(rec).preview_asset_file_delete("team-ns", asset_id="asset_abc", paths=["renders/*"])
    assert rec.last.method == "POST" and rec.last.url.path == "/v1/sdk/assets/files/delete/preflight"
    assert dict(rec.last.url.params) == {"workspace": "team-ns"}
    assert rec.body() == {"assetId": "asset_abc", "paths": ["renders/*"]}   # never an expected count
    assert (plan.action, plan.requested_file_count, plan.active_file_count, plan.deletable_file_count,
            plan.blocked_file_count, plan.stale_file_count, plan.active_total_size_bytes) == (
        "delete_files", 3, 3, 2, 1, 0, 3 * 2**30)
    assert plan.asset_id is None and plan.asset_name == "renders"
    assert plan.sample_paths == ["renders/a.png", "renders/b.png"] and plan.requires_asset_delete == []
    whole = AssetFileDeletePlan.from_dict({**FILE_DELETE_PLAN, "action": "deleteAsset", "assetExternalId": "asset_abc",
                                           "requiresAssetDelete": ["asset_abc"]})
    assert (whole.action, whole.asset_id, whole.requires_asset_delete) == ("delete_asset", "asset_abc", ["asset_abc"])
    assert AssetFileDeletePlan.from_dict({"action": "blocked"}).sample_paths == []
    # the size a delete really removes is separate from the selected size; an older server doesn't send it
    assert plan.deletable_total_size_bytes is None
    sized = AssetFileDeletePlan.from_dict({**FILE_DELETE_PLAN, "deletableTotalSizeBytes": 2 * 2**30})
    assert (sized.deletable_total_size_bytes, sized.active_total_size_bytes) == (2 * 2**30, 3 * 2**30)
    assert AssetFileDeletePlan.from_dict({**FILE_DELETE_PLAN, "deletableTotalSizeBytes": 0}).deletable_total_size_bytes == 0
    with pytest.raises(TypeError):                         # a preview records nothing, so it takes no key
        sync_client(rec).preview_asset_file_delete("team-ns", file_ids=["file_a"], idempotency_key="k")
    with pytest.raises(NotFoundError, match="does not support asset file deletion"):
        sync_client(Recorder((404, {"detail": "Not Found"}))).preview_asset_file_delete("team-ns", file_ids=["file_a"])
    with pytest.raises(ValueError):
        sync_client(rec).preview_asset_file_delete(" ", file_ids=["file_a"])


def test_delete_asset_files_builds_request_and_parses():
    from meshive import AssetFilesDeleted

    rec = Recorder((200, FILES_DELETED))
    done = sync_client(rec).delete_asset_files("team-ns", file_ids=["file_a", "file_b", "file_c", "file_d"],
                                               expected_file_count=3, idempotency_key="asset-key-0003")
    assert rec.last.method == "POST" and rec.last.url.path == "/v1/sdk/assets/files/delete"
    assert dict(rec.last.url.params) == {"workspace": "team-ns"}
    assert rec.last.headers["Idempotency-Key"] == "asset-key-0003"
    assert rec.body() == {"fileIds": ["file_a", "file_b", "file_c", "file_d"], "expectedFileCount": 3}
    assert [(r.file_id, r.path, r.status) for r in done.results] == [
        ("file_a", "renders/a.png", "deleted"), ("file_b", "renders/b.png", "already_deleted"),
        ("file_c", "renders/c.png", "blocked"), ("file_d", "renders/d.png", "failed")]
    assert done.deleted_count == 1 and done.already_deleted_count == 1
    assert [r.reason for r in done.blocked] == ["in_use"] and [r.file_id for r in done.failed] == ["file_d"]
    assert done.retired_asset_ids == ["asset_single"] and done.replayed is False
    bare = AssetFilesDeleted.from_dict({"results": [{"fileExternalId": "file_a", "status": "deleted"}]})
    assert bare.results[0].path is None and bare.retired_asset_ids == []          # server without relativePath
    with pytest.raises(NotFoundError, match="does not support asset file deletion"):
        sync_client(Recorder((404, {"detail": "Not Found"}))).delete_asset_files("team-ns", file_ids=["file_a"])
    with pytest.raises(ConflictError) as err:
        sync_client(Recorder((409, {"detail": {"title": "Selection Changed", "message": "preview again"}}))
                    ).delete_asset_files("team-ns", asset_id="asset_abc", paths="*", expected_file_count=2)
    assert err.value.title == "Selection Changed"


def test_async_asset_writes_mirror_sync():
    import inspect

    import meshive

    for name in ("update_asset", "delete_asset", "preview_asset_file_delete", "delete_asset_files", "list_assets"):
        assert inspect.signature(getattr(meshive.Meshive, name)) == \
            inspect.signature(getattr(meshive.AsyncMeshive, name)), name
        assert inspect.iscoroutinefunction(getattr(meshive.AsyncMeshive, name)), name
    for name in ("AssetUpdated", "AssetFileDeletePlan", "AssetFileDeleteResult", "AssetFilesDeleted", "AssetSource",
                 "AssetReference", "AssetActiveUpload"):
        assert name in meshive.__all__ and getattr(meshive, name).__name__ == name

    rec = Recorder((200, ASSET_UPDATED), (200, ASSET_DELETED), (200, FILE_DELETE_PLAN), (200, FILES_DELETED))

    async def run():
        async with async_client(rec) as client:
            return (await client.update_asset("asset_abc", name="imagenet", idempotency_key="k1"),
                    await client.delete_asset("asset_abc", idempotency_key="k2"),
                    await client.preview_asset_file_delete("team-ns", file_ids=["file_a"]),
                    await client.delete_asset_files("team-ns", file_ids=["file_a"], expected_file_count=1,
                                                    idempotency_key="k3"))

    updated, deleted, plan, done = asyncio.run(run())
    assert [(r.method, r.url.path) for r in rec.requests] == [
        ("PATCH", "/v1/sdk/assets/asset_abc"), ("DELETE", "/v1/sdk/assets/asset_abc"),
        ("POST", "/v1/sdk/assets/files/delete/preflight"), ("POST", "/v1/sdk/assets/files/delete")]
    keys = [r.headers["Idempotency-Key"] for r in rec.requests]
    assert (keys[0], keys[1], keys[3]) == ("k1", "k2", "k3")
    assert rec.body(-1) == {"fileIds": ["file_a"], "expectedFileCount": 1}
    assert updated.name == "imagenet" and deleted.action == "delete" and plan.action == "delete_files"
    assert done.deleted_count == 1
