"""Monthly spending limit: get / set / remove on both clients, the models, the SpendingLimitError mapping and the
`meshive limits` command."""
import asyncio
import importlib
import inspect
import io
import json

import pytest

import meshive
from meshive import (
    AccountSpendingLimit,
    InsufficientCreditError,
    MeshiveAPIError,
    NotFoundError,
    PermissionDeniedError,
    SpendingLimitError,
    WorkspaceSpendingLimit,
)
from tests.test_port_locks import Api
from tests.test_sdk import async_client, isolate_config_dir, slept, sync_client  # noqa: F401  (autouse fixtures)

cli = importlib.import_module("meshive.cli.main")

PATH = "/v1/sdk/spending-limit"
NEW_METHODS = ("get_spending_limit", "set_spending_limit", "remove_spending_limit")

ACCOUNT = {"enabled": True, "limit": {"monthlyLimit": "300.00", "stopAtLimit": True, "updatedBy": "me@example.com"},
           "spentThisMonth": "186.40", "percent": 62, "reached": False, "blocked": False,
           "monthStart": "2026-12-01T00:00:00Z", "resetsAt": "2027-01-01T00:00:00Z",
           "byWorkspace": [{"namespaceName": "ns-1", "workspaceName": "Personal", "isPersonal": True, "spent": "100.00"},
                           {"namespaceName": "ns-2", "workspaceName": "research", "isPersonal": False,
                            "spent": "86.40"}]}
ACCOUNT_NONE = {**ACCOUNT, "limit": None, "percent": None, "byWorkspace": []}
SPACE = {"enabled": True, "namespaceName": "ns-2", "workspaceName": "research", "billingUser": "me@example.com",
         "canEdit": True, "limit": {"monthlyLimit": "100.00", "stopAtLimit": False, "updatedBy": "me@example.com"},
         "spentThisMonth": "86.40", "percent": 86, "reached": False, "monthStart": "2026-12-01T00:00:00Z",
         "resetsAt": "2027-01-01T00:00:00Z",
         "account": {"monthlyLimit": "300.00", "stopAtLimit": True, "spentThisMonth": "186.40", "percent": 62,
                     "reached": False},
         "blocked": {"scope": "account", "monthlyLimit": "300.00", "spent": "300.00"}}
REACHED = {"detail": {"title": "Spending Limit Reached", "message": "Your monthly spending limit is reached.",
                      "code": "spending_limit_reached", "scope": "workspace"}}


def test_get_without_a_workspace_is_the_account_limit():
    api = Api({("GET", PATH): (200, ACCOUNT)})
    state = sync_client(api).get_spending_limit()
    request = api.sent("GET", PATH)[0]
    assert "workspace" not in request.url.params              # no Personal space is filled in
    assert isinstance(state, AccountSpendingLimit)
    assert (state.limit.monthly_limit, state.limit.stop_at_limit, state.limit.updated_by) == (
        "300.00", True, "me@example.com")
    assert (state.spent_this_month, state.percent, state.reached, state.blocked) == ("186.40", 62, False, False)
    assert state.resets_at.year == 2027 and state.resets_at.utcoffset().total_seconds() == 0
    assert [(w.workspace_name, w.is_personal, w.spent) for w in state.by_workspace] == [
        ("Personal", True, "100.00"), ("research", False, "86.40")]


def test_get_with_a_workspace_is_that_spaces_limit():
    api = Api({("GET", PATH): (200, SPACE)})
    state = sync_client(api).get_spending_limit("research")
    assert api.sent("GET", PATH)[0].url.params["workspace"] == "research"
    assert isinstance(state, WorkspaceSpendingLimit)
    assert (state.namespace_name, state.billing_user, state.can_edit) == ("ns-2", "me@example.com", True)
    assert state.limit.stop_at_limit is False
    assert (state.account.monthly_limit, state.account.percent) == ("300.00", 62)
    assert (state.blocked.scope, state.blocked.spent) == ("account", "300.00")


def test_a_space_without_a_limit_or_account_summary_parses():
    state = WorkspaceSpendingLimit.from_dict({**SPACE, "limit": None, "account": None, "blocked": None, "percent": None})
    assert (state.limit, state.account, state.blocked, state.percent) == (None, None, None, None)
    off = AccountSpendingLimit.from_dict({"enabled": False, "limit": None})
    assert (off.enabled, off.limit, off.by_workspace, off.percent) == (False, None, [], None)


def test_set_sends_the_amount_as_a_decimal_string():
    api = Api({("PUT", PATH): (200, ACCOUNT)})
    state = sync_client(api).set_spending_limit(300, idempotency_key="k-1")
    request = api.sent("PUT", PATH)[0]
    assert api.body("PUT", PATH) == {"monthlyLimit": "300", "stopAtLimit": True}
    assert request.headers["Idempotency-Key"] == "k-1" and "workspace" not in request.url.params
    assert isinstance(state, AccountSpendingLimit)


def test_set_for_a_space_and_email_only():
    api = Api({("PUT", PATH): (200, SPACE)})
    state = sync_client(api).set_spending_limit("100.50", stop_at_limit=False, workspace="research")
    assert api.body("PUT", PATH) == {"monthlyLimit": "100.50", "stopAtLimit": False}
    assert api.sent("PUT", PATH)[0].url.params["workspace"] == "research"
    assert isinstance(state, WorkspaceSpendingLimit)
    api = Api({("PUT", PATH): (200, ACCOUNT)})
    sync_client(api).set_spending_limit(0.1 + 0.2)               # no float noise on the wire
    assert api.body("PUT", PATH)["monthlyLimit"] == "0.30000000000000004"


@pytest.mark.parametrize("bad", [True, None, "", "abc", float("nan"), float("inf"), [1]])
def test_set_refuses_what_is_not_an_amount(bad):
    api = Api()
    with pytest.raises(ValueError):
        sync_client(api).set_spending_limit(bad)
    assert api.requests == []


def test_set_refuses_a_stop_that_is_not_a_bool():
    with pytest.raises(ValueError):
        sync_client(Api()).set_spending_limit(100, stop_at_limit="yes")


def test_the_server_decides_the_range():
    too_big = {"detail": {"title": "Invalid Limit", "message": "Between 1 and 1,000,000."}}
    api = Api({("PUT", PATH): (400, too_big)})
    with pytest.raises(MeshiveAPIError, match="Between 1"):
        sync_client(api).set_spending_limit(5_000_000)
    assert len(api.sent("PUT", PATH)) == 1                         # sent as it was, not refused first


def test_remove():
    api = Api({("DELETE", PATH): (200, ACCOUNT_NONE)})
    state = sync_client(api).remove_spending_limit(idempotency_key="r-1")
    request = api.sent("DELETE", PATH)[0]
    assert request.headers["Idempotency-Key"] == "r-1" and "workspace" not in request.url.params
    assert state.limit is None
    api = Api({("DELETE", PATH): (200, {**SPACE, "limit": None})})
    sync_client(api).remove_spending_limit("research")
    assert api.sent("DELETE", PATH)[0].url.params["workspace"] == "research"


def test_only_the_billing_user_can_change_a_space_limit():
    denied = {"detail": {"title": "Forbidden", "message": "Only the billing user can change this limit."}}
    with pytest.raises(PermissionDeniedError, match="billing user"):
        sync_client(Api({("PUT", PATH): (403, denied)})).set_spending_limit(100, workspace="research")


def test_a_switched_off_server_and_an_old_server():
    off = {"detail": {"title": "Not Found", "message": "Spending limits are off.", "code": "spending_limit_disabled"}}
    with pytest.raises(NotFoundError, match="are off"):
        sync_client(Api({("GET", PATH): (404, off)})).get_spending_limit()
    with pytest.raises(NotFoundError, match="does not support spending limits"):
        sync_client(Api({("GET", PATH): (404, {"detail": "Not Found"})})).get_spending_limit()


def test_the_limit_error_is_an_insufficient_credit_error_with_its_scope():
    err = SpendingLimitError(402, "m", scope="account")
    assert isinstance(err, InsufficientCreditError) and err.scope == "account"
    api = Api({("POST", "/v1/sdk/pods"): (402, REACHED)})
    with pytest.raises(SpendingLimitError) as caught:
        sync_client(api).create_pod("p", 457, workspace="ws")
    assert caught.value.scope == "workspace" and caught.value.status_code == 402
    assert caught.value.title == "Spending Limit Reached" and "monthly spending limit" in caught.value.message
    assert isinstance(caught.value, InsufficientCreditError)


def test_an_ordinary_402_stays_an_insufficient_credit_error():
    for body in ({"detail": {"title": "Insufficient Credit", "message": "Add credit."}},
                 {"detail": {"title": "x", "message": "y", "code": "other"}}, {"detail": "Payment required"}):
        api = Api({("POST", "/v1/sdk/pods"): (402, body)})
        with pytest.raises(InsufficientCreditError) as caught:
            sync_client(api).create_pod("p", 457, workspace="ws")
        assert not isinstance(caught.value, SpendingLimitError)


def test_a_limit_error_without_a_scope():
    body = {"detail": {"title": "Spending Limit Reached", "message": "m", "code": "spending_limit_reached"}}
    with pytest.raises(SpendingLimitError) as caught:
        sync_client(Api({("POST", "/v1/sdk/pods"): (402, body)})).create_pod("p", 457, workspace="ws")
    assert caught.value.scope is None


def test_async_mirrors_sync_and_exports():
    for name in NEW_METHODS:
        sync, asynchronous = getattr(meshive.Meshive, name), getattr(meshive.AsyncMeshive, name)
        assert list(inspect.signature(sync).parameters) == list(inspect.signature(asynchronous).parameters), name
        assert inspect.iscoroutinefunction(asynchronous), name
    for name in ("AccountSpendingLimit", "WorkspaceSpendingLimit", "SpendingLimitSetting", "SpendingLimitError",
                 "SpendingLimitWorkspaceSpend", "SpendingLimitAccountSummary", "SpendingLimitBlock"):
        assert name in meshive.__all__ and hasattr(meshive, name), name


def test_async_calls_and_error():
    api = Api({("GET", PATH): (200, ACCOUNT), ("PUT", PATH): (200, SPACE), ("DELETE", PATH): (200, ACCOUNT_NONE),
               ("POST", "/v1/sdk/pods"): (402, REACHED)})

    async def run():
        async with async_client(api) as client:
            got = await client.get_spending_limit()
            put = await client.set_spending_limit(100, stop_at_limit=False, workspace="research")
            gone = await client.remove_spending_limit()
            try:
                await client.create_pod("p", 457, workspace="ws")
            except SpendingLimitError as err:
                return got, put, gone, err
    got, put, gone, err = asyncio.run(run())
    assert isinstance(got, AccountSpendingLimit) and isinstance(put, WorkspaceSpendingLimit) and gone.limit is None
    assert err.scope == "workspace"
    assert api.body("PUT", PATH) == {"monthlyLimit": "100", "stopAtLimit": False}


# --- CLI -------------------------------------------------------------------------------------------------------

class FakeClient:
    instances: list["FakeClient"] = []
    ACCOUNT = AccountSpendingLimit.from_dict(ACCOUNT)

    def __init__(self, *a, **kw):
        self.calls: list[tuple[str, tuple, dict]] = []
        self.current = None
        FakeClient.instances.append(self)

    def get_spending_limit(self, workspace=None):
        self.calls.append(("get", (workspace,), {}))
        if self.current is not None:
            return self.current
        return WorkspaceSpendingLimit.from_dict(SPACE) if workspace else AccountSpendingLimit.from_dict(ACCOUNT)

    def set_spending_limit(self, monthly_limit, **kw):
        self.calls.append(("set", (monthly_limit,), kw))
        return WorkspaceSpendingLimit.from_dict(SPACE) if kw.get("workspace") else AccountSpendingLimit.from_dict(ACCOUNT)

    def remove_spending_limit(self, workspace=None, **kw):
        self.calls.append(("remove", (workspace,), kw))
        return AccountSpendingLimit.from_dict(ACCOUNT_NONE)

    def close(self):
        pass


class _Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture(autouse=True)
def patch_client(monkeypatch):
    FakeClient.instances.clear()
    monkeypatch.setattr(cli, "Meshive", FakeClient)


def _names():
    return [c[0] for c in FakeClient.instances[-1].calls]


def test_limits_shows_the_account_limit_and_the_split(capsys):
    assert cli.main(["limits"]) == 0
    out = capsys.readouterr().out
    assert "$300.00 a month, stops at the limit" in out and "$186.40 (62%)" in out
    assert "2027-01-01 00:00 UTC" in out and "Personal (Personal)" in out and "research" in out and "$86.40" in out
    assert FakeClient.instances[-1].calls == [("get", (None,), {})]      # no Personal space filled in


def test_limits_for_a_workspace(capsys):
    assert cli.main(["limits", "show", "-w", "research"]) == 0
    out = capsys.readouterr().out
    assert "research (ns-2)" in out and "emails only" in out and "account limit:" in out and "blocked:" in out
    assert FakeClient.instances[-1].calls == [("get", ("research",), {})]


def test_limits_json_and_name(capsys):
    assert cli.main(["limits", "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["spentThisMonth"] == "186.40"
    assert cli.main(["limits", "-o", "name"]) == 0
    assert capsys.readouterr().out == "300.00\n"


def test_limits_set_sends_the_amount(capsys, monkeypatch):
    assert cli.main(["limits", "set", "--monthly", "300"]) == 0
    assert _names() == ["get", "set"]
    assert FakeClient.instances[-1].calls[-1] == ("set", ("300",), {"stop_at_limit": True, "workspace": None})
    assert "$300.00 a month" in capsys.readouterr().out
    assert cli.main(["limits", "set", "--monthly", "100", "--email-only", "-w", "research"]) == 0
    assert FakeClient.instances[-1].calls[-1] == ("set", ("100",), {"stop_at_limit": False, "workspace": "research"})


def test_limits_set_needs_an_amount_and_refuses_a_bad_one(capsys):
    assert cli.main(["limits", "set"]) == 2
    assert "--monthly" in capsys.readouterr().err
    assert cli.main(["limits", "set", "--monthly", "lots"]) == 2
    assert "monthly_limit" in capsys.readouterr().err
    assert cli.main(["limits", "--monthly", "5"]) == 2
    assert "belong to" in capsys.readouterr().err
    assert all(name not in ("set", "remove") for call in FakeClient.instances for name in [c[0] for c in call.calls])


def test_limits_set_asks_only_when_it_would_stop_work_at_once(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cli.main(["limits", "set", "--monthly", "100"]) == 2                  # 186.40 spent already
    captured = capsys.readouterr()
    assert "already at or over" in captured.err and "--yes" in captured.err
    assert "set" not in _names()
    assert cli.main(["limits", "set", "--monthly", "100", "--yes"]) == 0
    assert "set" in _names()
    assert cli.main(["limits", "set", "--monthly", "100", "--email-only"]) == 0   # nothing would stop
    assert cli.main(["limits", "set", "--monthly", "500"]) == 0                   # not over yet


def test_limits_remove_asks_first(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cli.main(["limits", "remove"]) == 2
    assert "--yes" in capsys.readouterr().err and "remove" not in _names()
    assert cli.main(["limits", "remove", "--yes"]) == 0
    assert FakeClient.instances[-1].calls[-1] == ("remove", (None,), {})
    monkeypatch.setattr("sys.stdin", _Tty("n\n"))
    assert cli.main(["limits", "remove"]) == 2
    assert "remove" not in _names()


def test_limits_remove_with_no_limit_does_nothing(capsys, monkeypatch):
    monkeypatch.setattr(FakeClient, "get_spending_limit",
                        lambda self, workspace=None: AccountSpendingLimit.from_dict(ACCOUNT_NONE))
    assert cli.main(["limits", "remove"]) == 0
    assert "No limit is set." in capsys.readouterr().out and FakeClient.instances[-1].calls == []


def test_limits_says_when_the_feature_is_off(capsys, monkeypatch):
    monkeypatch.setattr(FakeClient, "get_spending_limit", lambda self, workspace=None: AccountSpendingLimit.from_dict(
        {"enabled": False, "limit": None, "spentThisMonth": "0.00"}))
    assert cli.main(["limits"]) == 0
    assert "turned off" in capsys.readouterr().out
