"""Resources are called by the names the console shows, or by their IDs. The SDK sends either as given; the server
looks names up. What the SDK owns: which values it lets through, how a name travels, and which workspace is meant."""
import asyncio
import inspect

import httpx
import pytest

import meshive
from tests.test_sdk import async_client, isolate_config_dir, slept, sync_client  # noqa: F401  (autouse fixtures)

PERSONAL = "aaaaaaaaaaaaaaaa"


def _handler(seen):
    def handler(request):
        if request.url.path.endswith("/workspaces"):
            return httpx.Response(200, json=[{"namespaceName": PERSONAL, "workspaceName": "Personal",
                                              "isPersonal": True}])
        body = request.content.decode()
        seen.append((request.method, request.url.raw_path.decode().removeprefix("/v1/sdk"), body))
        return httpx.Response(200, json={})
    return handler


def _sent(call):
    seen = []
    call(sync_client(_handler(seen)))
    return seen[-1]


@pytest.mark.parametrize("call, method, path", [
    (lambda c: c.stop_pod("train-1", "Personal"), "POST", "/pods/train-1/stop?workspace=Personal"),
    (lambda c: c.stop_pod("train-1"), "POST", f"/pods/train-1/stop?workspace={PERSONAL}"),
    (lambda c: c.stop_pod("bbbbbbbbbbbbbbbb-0", "cccccccccccccccc"), "POST",
     "/pods/bbbbbbbbbbbbbbbb-0/stop?workspace=cccccccccccccccc"),
    (lambda c: c.delete_serving("Qwen3"), "DELETE", "/servings/Qwen3"),
    (lambda c: c.delete_serving(5), "DELETE", "/servings/5"),
    (lambda c: c.delete_serving("Qwen3", workspace="research"), "DELETE", "/servings/Qwen3?workspace=research"),
    (lambda c: c.stop_task("nightly", workspace="research"), "POST", "/tasks/nightly/stop?workspace=research"),
    (lambda c: c.delete_webhook("ops"), "DELETE", "/webhooks/ops"),
    (lambda c: c.delete_secret("WANDB_API_KEY"), "DELETE", f"/secrets/WANDB_API_KEY?workspace={PERSONAL}"),
    (lambda c: c.set_machine_listing("gpu-box", True), "POST", "/machines/gpu-box/listing"),
    # A "/" in a name is encoded twice, so nothing on the way can split the path
    (lambda c: c.delete_serving("Qwen/Qwen3 8B"), "DELETE", "/servings/Qwen%252FQwen3%208B"),
    (lambda c: c.stop_pod("학습", "ws"), "POST", "/pods/%ED%95%99%EC%8A%B5/stop?workspace=ws"),
])
def test_names_and_ids_are_sent_as_given(call, method, path):
    assert _sent(call)[:2] == (method, path)


def test_names_in_a_request_body():
    import json
    body = json.loads(_sent(lambda c: c.deploy_serving("Qwen3", price_cap_per_hour=1, output_bucket_id="prod"))[2])
    assert (body["modelRegistrationId"], body["outputBucketId"]) == ("Qwen3", "prod")
    body = json.loads(_sent(lambda c: c.deploy_serving("7", price_cap_per_hour=1))[2])
    assert body["modelRegistrationId"] == 7                          # digits are an ID, never a name


@pytest.mark.parametrize("bad", ["", "  ", True, None, -1, 1.5, ".."])
def test_what_is_neither_an_id_nor_a_name_is_not_sent(bad):
    seen = []
    with pytest.raises(ValueError):
        sync_client(_handler(seen)).delete_serving(bad)
    assert seen == []


def test_async_methods_do_the_same():
    seen = []

    async def run():
        client = async_client(_handler(seen))
        await client.stop_pod("train-1")
        await client.delete_serving("Qwen3", workspace="research")
        await client.set_port_lock("train-1", None, 8888, True)

    asyncio.run(run())
    assert [path for _, path, _ in seen][:2] == [f"/pods/train-1/stop?workspace={PERSONAL}",
                                                 "/servings/Qwen3?workspace=research"]
    assert f"workspace={PERSONAL}" in seen[2][1]


def test_every_method_lets_the_workspace_be_left_out():
    """Except the ones that change or delete the workspace itself: those never pick one."""
    own = {"delete_workspace", "update_workspace", "estimate_workspace_update", "check_workspace_delete",
           "wait_for_workspace"}
    for cls in (meshive.Meshive, meshive.AsyncMeshive):
        required = {name for name, method in inspect.getmembers(cls, inspect.isfunction)
                    if not name.startswith("_") and (p := inspect.signature(method).parameters.get("workspace"))
                    and "None" not in str(p.annotation)}
        assert required == own, cls


def test_the_two_clients_have_the_same_parameters():
    for name, method in inspect.getmembers(meshive.Meshive, inspect.isfunction):
        if not name.startswith("_") and hasattr(meshive.AsyncMeshive, name):       # local file helpers are sync only
            assert list(inspect.signature(method).parameters) == \
                list(inspect.signature(getattr(meshive.AsyncMeshive, name)).parameters), name


def test_a_notice_from_the_server_is_a_warning_and_one_line_in_the_cli(monkeypatch, capsys):
    from urllib.parse import quote

    import importlib
    cli = importlib.import_module("meshive.cli.main")

    text = "The workspace '연구' was renamed to '실험'. Use the new name."

    def handler(request):
        return httpx.Response(200, json={"pods": []}, headers={"X-Meshive-Notice": quote(text, safe=" '.,")})

    with pytest.warns(meshive.MeshiveNotice, match="실험"):
        sync_client(handler).list_pods("연구")
    monkeypatch.setattr(cli, "Meshive", lambda **kwargs: sync_client(handler))
    assert cli.main(["pods", "연구"]) == 0
    assert capsys.readouterr().err.strip() == f"Note: {text}"


@pytest.mark.parametrize("name", ["١٢", "１２", "²", "+5"])
def test_only_plain_digits_are_an_id(name):
    import json

    from meshive.cli import _format
    assert _sent(lambda c: c.delete_serving(name))[1] != "/servings/12" and _format.ref(name) == name
    body = json.loads(_sent(lambda c: c.deploy_serving(name, price_cap_per_hour=1))[2])
    assert body["modelRegistrationId"] == name


@pytest.mark.parametrize("name, folder", [("a/b", "a_b"), ("..", "download"), ("CON", "_CON"), ("run 1", "run 1"),
                                          ("C:\\x", "C_x"), ("학습", "학습")])
def test_a_name_as_a_folder(name, folder):
    from meshive.cli import _format
    assert _format.folder_name(name) == folder
