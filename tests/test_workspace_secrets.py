"""Workspace secrets and references to saved values: the reference helpers, listing / usage / delete, what points at
a saved Hugging Face token, and the reference fields on templates, tasks and tokens."""
import asyncio
import inspect

import pytest

import meshive
from meshive import (
    EnvSecretRef,
    HfToken,
    HfTokenReferences,
    NotFoundError,
    ResourceAction,
    SecretUsage,
    SecretUsedBy,
    Task,
    TemplateEnv,
    WorkspaceSecret,
)
from tests.test_port_locks import Api
from tests.test_sdk import async_client, isolate_config_dir, slept, sync_client  # noqa: F401  (autouse fixtures)

SDK = "/v1/sdk"
OLD_SERVER = (404, {"detail": "Not Found"})
NEW_METHODS = ("list_secrets", "get_secret_usage", "delete_secret", "get_hf_token_references")
NEW_NAMES = ("WorkspaceSecret", "SecretUsedBy", "SecretUsage", "SecretUsagePod", "SecretUsageTask",
             "SecretUsageTemplate", "HfTokenReferences", "HfTokenModel", "EnvSecretRef", "SecretRef", "secret_ref",
             "hf_token_ref", "is_secret_ref", "parse_secret_ref")

SECRETS = [{"id": 3, "name": "WANDB_API_KEY", "createdAt": "2026-12-01T00:00:00Z",
            "valueUpdatedAt": "2026-12-10T00:00:00Z", "usedBy": {"pods": 2, "tasks": 0, "templates": 1}}]
USAGE = {"pods": [{"podName": "trainer-0", "userAlias": "trainer", "status": "running"}],
         "tasks": [{"externalId": "task_1", "name": "finetune", "status": "queued"}],
         "templates": [{"id": 51, "name": "train"}]}
REFERENCES = {**USAGE, "models": [{"registrationId": 77, "name": "llama", "servings": 2, "runningServings": 1}]}

# The same table the server uses (only a whole value is a reference; a near miss is not one).
REFS = [("{{secret:WANDB_API_KEY}}", "secret", "WANDB_API_KEY", "{{secret:WANDB_API_KEY}}"),
        ("  {{ secret : WANDB_API_KEY }}  ", "secret", "WANDB_API_KEY", "{{secret:WANDB_API_KEY}}"),
        ("{{secret:" + "A" * 128 + "}}", "secret", "A" * 128, "{{secret:" + "A" * 128 + "}}"),
        ("{{hf_token:12}}", "hf_token", "12", "{{hf_token:12}}"),
        ("{{ hf_token:4294967295 }}\n", "hf_token", "4294967295", "{{hf_token:4294967295}}")]
NOT_REFS = ["{{hf_token:012}}", "{{hf_token:0}}", "{{hf_token:abc}}", "{{secret:my-key}}", "{{Secret:X}}",
            "{{secrets:X}}", "{{secret:}}", "{{secret:" + "A" * 129 + "}}", "{{hf-token:3}}", "prefix {{secret:X}}",
            "{{secret:X}} suffix", "{{user}}", "${{ secrets.X }}", "", "hf_EXAMPLE", None, 12]


@pytest.mark.parametrize("value, kind, key, canonical", REFS)
def test_references_are_parsed_like_the_server(value, kind, key, canonical):
    ref = meshive.parse_secret_ref(value)
    assert (ref.kind, ref.key, ref.canonical) == (kind, key, canonical)
    assert meshive.is_secret_ref(value)
    assert ref.hf_token_id == (int(key) if kind == "hf_token" else None)


@pytest.mark.parametrize("value", NOT_REFS)
def test_anything_else_is_not_a_reference(value):
    assert meshive.parse_secret_ref(value) is None and not meshive.is_secret_ref(value)


def test_reference_helpers_refuse_what_the_server_would():
    assert meshive.secret_ref("WANDB_API_KEY") == "{{secret:WANDB_API_KEY}}"
    assert meshive.hf_token_ref(12) == "{{hf_token:12}}"
    for bad in ("my-key", "", "1abc", "A" * 129, None):
        with pytest.raises(ValueError):
            meshive.secret_ref(bad)
    for bad in (0, -1, True, "12", 10 ** 10):
        with pytest.raises(ValueError):
            meshive.hf_token_ref(bad)


def test_list_and_usage():
    api = Api({("GET", f"{SDK}/secrets"): (200, SECRETS), ("GET", f"{SDK}/secrets/3/usage"): (200, USAGE)})
    client = sync_client(api)
    (secret,) = client.list_secrets("ws")
    usage = client.get_secret_usage("3", "ws")
    assert api.sent("GET", f"{SDK}/secrets")[0].url.params["workspace"] == "ws"
    assert api.sent("GET", f"{SDK}/secrets/3/usage")[0].url.params["workspace"] == "ws"
    assert isinstance(secret, WorkspaceSecret)
    assert (secret.secret_id, secret.name, secret.used_by) == (3, "WANDB_API_KEY", SecretUsedBy(2, 0, 1))
    assert secret.value_updated_at.day == 10
    assert isinstance(usage, SecretUsage)
    assert [(p.pod_name, p.user_alias, p.status) for p in usage.pods] == [("trainer-0", "trainer", "running")]
    assert [(t.task_id, t.name) for t in usage.tasks] == [("task_1", "finetune")]
    assert [(t.template_id, t.name) for t in usage.templates] == [(51, "train")]


def test_delete_secret():
    answer = {"resource": "credential", "id": "3", "workspace": "ws", "action": "delete", "accepted": True,
              "result": {"kind": "secret", "label": "WANDB_API_KEY"}}
    api = Api({("DELETE", f"{SDK}/secrets/3"): (200, answer)})
    action = sync_client(api).delete_secret(3, "ws", idempotency_key="d-1")
    request = api.sent("DELETE", f"{SDK}/secrets/3")[0]
    assert request.url.params["workspace"] == "ws" and request.headers["Idempotency-Key"] == "d-1"
    assert isinstance(action, ResourceAction)
    assert (action.resource, action.id, action.action) == ("credential", "3", "delete")
    assert action.result == {"kind": "secret", "label": "WANDB_API_KEY"}


def test_hf_token_references():
    api = Api({("GET", f"{SDK}/hf-tokens/7/references"): (200, REFERENCES)})
    references = sync_client(api).get_hf_token_references(7, "ws")
    assert isinstance(references, HfTokenReferences) and isinstance(references, SecretUsage)
    assert [p.pod_name for p in references.pods] == ["trainer-0"]
    assert [(m.registration_id, m.name, m.servings, m.running_servings) for m in references.models] == [
        (77, "llama", 2, 1)]


def test_a_missing_secret_keeps_the_server_words():
    missing = {"detail": {"title": "Not Found", "message": "Secret not found."}}
    api = Api({("DELETE", f"{SDK}/secrets/3"): (404, missing), ("GET", f"{SDK}/secrets/3/usage"): (404, missing)})
    with pytest.raises(NotFoundError, match="Secret not found"):
        sync_client(api).delete_secret(3, "ws")
    with pytest.raises(NotFoundError, match="Secret not found"):
        sync_client(api).get_secret_usage(3, "ws")


def test_an_older_server_says_it_does_not_support_these():
    client = sync_client(Api({("GET", f"{SDK}/secrets"): OLD_SERVER, ("GET", f"{SDK}/secrets/3/usage"): OLD_SERVER,
                              ("DELETE", f"{SDK}/secrets/3"): OLD_SERVER,
                              ("GET", f"{SDK}/hf-tokens/7/references"): OLD_SERVER}))
    for call in (lambda: client.list_secrets("ws"), lambda: client.get_secret_usage(3, "ws"),
                 lambda: client.delete_secret(3, "ws"), lambda: client.get_hf_token_references(7, "ws")):
        with pytest.raises(NotFoundError, match="does not support"):
            call()


def test_reference_fields_on_tokens_templates_and_tasks():
    token = HfToken.from_dict({"id": 7, "label": "team", "usedByAssetCount": 1,
                               "usedByEnv": {"pods": 1, "tasks": 0, "templates": 0}, "usedByModels": 2})
    assert (token.used_by_env, token.used_by_models) == (SecretUsedBy(1, 0, 0), 2)
    old = HfToken.from_dict({"id": 7, "label": "team"})
    assert (old.used_by_env, old.used_by_models) == (None, None)

    ref = TemplateEnv.from_dict({"key": "WANDB_API_KEY", "value": "{{secret:WANDB_API_KEY}}", "isSecret": True,
                                 "secretRef": {"kind": "secret", "name": "WANDB_API_KEY", "missing": True}})
    assert (ref.value, ref.value_set, ref.secret_ref) == (
        "{{secret:WANDB_API_KEY}}", True, EnvSecretRef("secret", "WANDB_API_KEY", True))
    masked = TemplateEnv.from_dict({"key": "TOKEN", "value": "***", "isSecret": True})
    assert (masked.value, masked.value_set, masked.secret_ref) == (None, True, None)

    task = Task.from_dict({"id": "task_1", "name": "t", "status": "queued",
                           "env": {"WANDB_API_KEY": "{{secret:WANDB_API_KEY}}", "TOKEN": "***"},
                           "secretEnvKeys": ["WANDB_API_KEY", "TOKEN"],
                           "envSecretRefs": {"WANDB_API_KEY": {"kind": "secret", "name": "WANDB_API_KEY",
                                                               "missing": False}, "BAD": "x"}})
    assert task.env["WANDB_API_KEY"] == "{{secret:WANDB_API_KEY}}"
    assert task.env_secret_refs == {"WANDB_API_KEY": EnvSecretRef("secret", "WANDB_API_KEY", False)}
    assert Task.from_dict({"id": "task_2", "name": "t", "status": "queued"}).env_secret_refs is None


def test_async_mirrors_sync_and_exports():
    for name in NEW_METHODS:
        assert inspect.signature(getattr(meshive.Meshive, name)) == \
            inspect.signature(getattr(meshive.AsyncMeshive, name)), name
        assert inspect.iscoroutinefunction(getattr(meshive.AsyncMeshive, name)), name
    for name in NEW_NAMES:
        assert name in meshive.__all__ and hasattr(meshive, name), name


def test_async_calls():
    api = Api({("GET", f"{SDK}/secrets"): (200, SECRETS), ("GET", f"{SDK}/secrets/3/usage"): (200, USAGE),
               ("DELETE", f"{SDK}/secrets/3"): (200, {"title": "Success"}),
               ("GET", f"{SDK}/hf-tokens/7/references"): (200, REFERENCES)})

    async def run():
        async with async_client(api) as client:
            return (await client.list_secrets("ws"), await client.get_secret_usage(3, "ws"),
                    await client.delete_secret(3, "ws"), await client.get_hf_token_references(7, "ws"))
    secrets, usage, deleted, references = asyncio.run(run())
    assert secrets[0].name == "WANDB_API_KEY" and usage.templates[0].template_id == 51
    assert (deleted.resource, deleted.id, deleted.workspace) == ("credential", "3", "ws")
    assert references.models[0].registration_id == 77
