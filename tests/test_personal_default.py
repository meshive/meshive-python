"""An omitted `workspace` on creating and listing methods means the caller's only workspace.

The server leaves a Personal space that Meshive added next to workspaces the account already used out of the list
until something is created in it, so an account that had one workspace keeps getting that one. With several, the SDK
asks for `workspace` instead of guessing.
"""
import asyncio

import httpx
import pytest

from meshive import MeshiveError
from tests.test_sdk import async_client, isolate_config_dir, slept, sync_client  # noqa: F401  (autouse fixtures)

PERSONAL = {"namespaceName": "aaaaaaaaaaaaaaaa", "workspaceName": "Personal", "isPersonal": True,
            "previousName": "my-workspace-ab12"}
SHARED = {"namespaceName": "0123456789abcdef", "workspaceName": "research", "isPersonal": False}


def _handler(seen, workspaces, *, hidden=()):
    """`hidden` workspaces are listed only with includePersonal=true, like an added Personal space never used."""
    def handler(request):
        seen.append((request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/workspaces"):
            listed = list(workspaces)
            if request.url.params.get("includePersonal") == "true":
                listed += list(hidden)
            return httpx.Response(200, json=listed)
        return httpx.Response(200, json={"pods": [], "storages": []})
    return handler


def _lookups(seen):
    return [q for p, q in seen if p.endswith("/workspaces")]


def test_omitted_workspace_uses_the_only_workspace_once():
    seen = []
    client = sync_client(_handler(seen, [PERSONAL]))
    client.list_pods()
    client.list_storages()
    assert _lookups(seen) == [{}]                                   # looked up once per client
    assert [q for p, q in seen if not p.endswith("/workspaces")] == [
        {"workspace": "aaaaaaaaaaaaaaaa"}, {"workspace": "aaaaaaaaaaaaaaaa"}]


def test_added_personal_left_out_keeps_the_old_workspace():
    """An account whose Personal space was added next to its workspace and never used: still that workspace."""
    seen = []
    client = sync_client(_handler(seen, [SHARED], hidden=[PERSONAL]))
    client.list_pods()
    assert [q for p, q in seen if not p.endswith("/workspaces")] == [{"workspace": "0123456789abcdef"}]
    # The Personal space is still found when asked for by name
    assert client.personal_workspace() == "aaaaaaaaaaaaaaaa"
    assert _lookups(seen)[-1] == {"includePersonal": "true"}


def test_several_workspaces_ask_for_one():
    seen = []
    with pytest.raises(MeshiveError, match="several workspaces.*'research' \\(0123456789abcdef\\)"):
        sync_client(_handler(seen, [SHARED, PERSONAL])).list_pods()
    assert all(p.endswith("/workspaces") for p, _ in seen)          # nothing listed in a workspace it guessed


def test_no_workspace_asks_for_one():
    with pytest.raises(MeshiveError, match="no workspace yet"):
        sync_client(_handler([], [])).list_pods()


def test_given_workspace_is_used_without_a_lookup():
    seen = []
    sync_client(_handler(seen, [SHARED, PERSONAL])).list_pods("0123456789abcdef")
    assert seen == [(seen[0][0], {"workspace": "0123456789abcdef"})]
    assert not seen[0][0].endswith("/workspaces")


def test_list_workspaces_include_personal_and_previous_name():
    seen = []
    client = sync_client(_handler(seen, [SHARED], hidden=[PERSONAL]))
    assert [w.namespace_name for w in client.list_workspaces()] == ["0123456789abcdef"]
    both = client.list_workspaces(include_personal=True)
    assert [w.namespace_name for w in both] == ["0123456789abcdef", "aaaaaaaaaaaaaaaa"]
    assert [w.previous_name for w in both] == [None, "my-workspace-ab12"]
    assert _lookups(seen) == [{}, {"includePersonal": "true"}]


def test_async_omitted_workspace_rules():
    seen = []

    async def run():
        only = async_client(_handler(seen, [PERSONAL]))
        await only.list_pods()
        several = async_client(_handler([], [PERSONAL, SHARED]))
        with pytest.raises(MeshiveError, match="several workspaces"):
            await several.list_pods()
        hidden = async_client(_handler([], [SHARED], hidden=[PERSONAL]))
        return await hidden.personal_workspace()

    assert asyncio.run(run()) == "aaaaaaaaaaaaaaaa"
    assert [q for p, q in seen if not p.endswith("/workspaces")] == [{"workspace": "aaaaaaaaaaaaaaaa"}]


def test_creating_or_deleting_a_workspace_forgets_the_remembered_default():
    """A client that remembered its only workspace asks again after it creates or deletes one."""
    state = {"listed": [SHARED]}
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path.endswith("/workspaces") and request.method == "GET":
            return httpx.Response(200, json=state["listed"])
        if request.url.path.endswith("/workspaces") and request.method == "POST":
            return httpx.Response(202, json={"workspace": "fedcba9876543210", "transactionId": 1})
        if request.method == "DELETE":
            return httpx.Response(200, json={"title": "Success", "message": "Deleted."})
        return httpx.Response(200, json={"pods": []})

    client = sync_client(handler)
    client.list_pods()                                               # remembers 0123456789abcdef
    client.create_workspace("second")
    state["listed"] = [SHARED, {"namespaceName": "fedcba9876543210", "workspaceName": "second"}]
    with pytest.raises(MeshiveError, match="several workspaces"):
        client.list_pods()
    client.delete_workspace("0123456789abcdef")
    state["listed"] = [{"namespaceName": "fedcba9876543210", "workspaceName": "second"}]
    client.list_pods()
    assert seen[-1] == ("GET", seen[-1][1]) and "pods" in seen[-1][1]
