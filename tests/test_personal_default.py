"""An omitted `workspace` on creating and listing methods means the caller's Personal space."""
import asyncio

import httpx
import pytest

from meshive import MeshiveError
from tests.test_sdk import async_client, isolate_config_dir, slept, sync_client  # noqa: F401  (autouse fixtures)

PERSONAL = {"namespaceName": "aaaaaaaaaaaaaaaa", "workspaceName": "Personal", "isPersonal": True}
SHARED = {"namespaceName": "0123456789abcdef", "workspaceName": "research", "isPersonal": False}


def _handler(seen, workspaces):
    def handler(request):
        seen.append((request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/workspaces"):
            return httpx.Response(200, json=workspaces)
        return httpx.Response(200, json={"pods": [], "storages": []})
    return handler


def test_omitted_workspace_lists_the_personal_space_once():
    seen = []
    client = sync_client(_handler(seen, [SHARED, PERSONAL]))
    client.list_pods()
    client.list_storages()
    assert [p for p, _ in seen if p.endswith("/workspaces")] == ["/v1/workspaces"] or \
        sum(p.endswith("/workspaces") for p, _ in seen) == 1      # looked up once per client
    assert [q for p, q in seen if not p.endswith("/workspaces")] == [
        {"workspace": "aaaaaaaaaaaaaaaa"}, {"workspace": "aaaaaaaaaaaaaaaa"}]
    assert client.personal_workspace() == "aaaaaaaaaaaaaaaa"


def test_given_workspace_is_used_without_a_lookup():
    seen = []
    sync_client(_handler(seen, [SHARED, PERSONAL])).list_pods("0123456789abcdef")
    assert seen == [(seen[0][0], {"workspace": "0123456789abcdef"})]
    assert not seen[0][0].endswith("/workspaces")


def test_no_personal_space_asks_for_a_workspace():
    seen = []
    with pytest.raises(MeshiveError, match="pass `workspace`"):
        sync_client(_handler(seen, [SHARED])).list_pods()
    assert all(p.endswith("/workspaces") for p, _ in seen)          # nothing listed in a workspace it guessed


def test_async_omitted_workspace_uses_personal():
    seen = []

    async def run():
        client = async_client(_handler(seen, [PERSONAL, SHARED]))
        await client.list_pods()
        return await client.personal_workspace()

    assert asyncio.run(run()) == "aaaaaaaaaaaaaaaa"
    assert [q for p, q in seen if not p.endswith("/workspaces")] == [{"workspace": "aaaaaaaaaaaaaaaa"}]
    assert sum(p.endswith("/workspaces") for p, _ in seen) == 1
