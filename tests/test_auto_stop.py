"""Pod auto-stop: a time stop and an idle stop that stop a pod the same way stop_pod does.

Covers the auto-stop state on pods, set_auto_stop and keep_pod_running (sync and async), auto-stop on a new pod
(including servers that predate it or have it turned off), and the CLI: pod-auto-stop, pod-keep-running, the
pod-create options and how pods and pod show it. Which values are allowed is the server's rule.
"""
import asyncio
import importlib
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import meshive
from meshive import (AutoStop, AutoStopResult, AutoStopUnavailableError, ConflictError, MeshiveAPIError,
                     NotFoundError, Pod)
from meshive.cli import _format as fmt
from meshive.cli import _write as write_cli
from tests.test_port_locks import ESTIMATE, Api
from tests.test_sdk import async_client, isolate_config_dir, slept, sync_client  # noqa: F401  (autouse fixtures)

cli = importlib.import_module("meshive.cli.main")  # meshive.cli exposes main(), which shadows the module

AUTO_STOP_PATH = "/v1/sdk/pods/p-0/auto-stop"
KEEP_PATH = "/v1/sdk/pods/p-0/auto-stop/keep-running"
CAPABILITIES = {"schemaVersion": 1, "assets": {}, "pods": {"endpointLock": True, "autoStop": True}}
SWITCHED_OFF = {"schemaVersion": 1, "assets": {}, "pods": {"endpointLock": True, "autoStop": False}}
OLD_CAPABILITIES = {"schemaVersion": 1, "assets": {}, "pods": {"endpointLock": True}}
TEMPLATE = {"id": 457, "name": "Ubuntu", "endpoints": []}
DISABLED = {"detail": {"title": "Not Found", "message": "Auto-stop is not available.", "code": "auto_stop_disabled"}}
TIMER_AT = "2026-12-18T01:00:00+00:00"
STATE = {"timerAt": TIMER_AT, "timerAfterMinutes": None, "idleMinutes": 30, "idleState": "idle",
         "idleSince": "2026-12-17T23:40:00Z", "idleStopAt": "2026-12-18T00:10:00Z",
         "idleCheckedAt": "2026-12-17T23:59:00Z",
         "idleSignals": {"gpu": False, "cpu": False, "disk": None, "network": False},
         "stopAt": "2026-12-18T00:10:00Z", "stopKind": "idle", "stopping": False}
SAVED = {"statefulsetName": "p", "autoStop": STATE}
POD = {"podName": "p-0", "namespaceName": "ws", "userAlias": "train", "status": "running", "rentalType": "demand",
       "pricePerHour": "0.5", "isMaintenance": False, "template": {"endpoints": []}}


def _json(request: httpx.Request) -> dict:
    return json.loads(request.content)


def test_new_names_are_exported():
    for name in ("AutoStop", "AutoStopResult", "AutoStopUnavailableError"):
        assert hasattr(meshive, name) and name in meshive.__all__


# --- The state on pods -------------------------------------------------------------------------------------------

def test_pod_reads_auto_stop():
    a = Pod.from_dict({**POD, "autoStop": STATE}).auto_stop
    assert isinstance(a, AutoStop)
    assert a.timer_at == datetime(2026, 12, 18, 1, 0, tzinfo=timezone.utc) and a.timer_after_minutes is None
    assert (a.idle_minutes, a.idle_state, a.stop_kind, a.stopping) == (30, "idle", "idle", False)
    assert a.idle_stop_at == a.stop_at == datetime(2026, 12, 18, 0, 10, tzinfo=timezone.utc)
    assert a.idle_signals == {"gpu": False, "cpu": False, "disk": None, "network": False}
    assert a.raw == STATE


def test_pod_without_auto_stop():
    """Nothing on (null), and a server without auto-stop (no key): None, never a made-up state."""
    assert Pod.from_dict({**POD, "autoStop": None}).auto_stop is None
    assert Pod.from_dict(POD).auto_stop is None


def test_auto_stop_parsing_is_tolerant():
    a = AutoStop.from_dict({"timerAfterMinutes": 120, "idleState": "sleepy", "stopKind": "later",
                            "idleSignals": {"gpu": "yes", "net": True}, "idleMinutes": "30"})
    assert a.timer_after_minutes == 120 and a.timer_at is None
    assert a.idle_state is None and a.stop_kind is None and a.idle_minutes is None
    assert a.idle_signals == {"gpu": None, "cpu": None, "disk": None, "network": None}
    assert a.stopping is None                       # not sent: unknown, not False
    assert AutoStop.from_dict({}).idle_signals is None


# --- set_auto_stop -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kwargs, body", [
    (dict(stop_after_minutes=120), {"timer": {"mode": "after", "minutes": 120}}),
    (dict(stop_at=datetime(2026, 12, 18, 1, 0, tzinfo=timezone(timedelta(hours=9)))),
     {"timer": {"mode": "at", "at": "2026-12-18T01:00:00+09:00"}}),
    (dict(stop_at="2026-12-18T01:00:00Z"), {"timer": {"mode": "at", "at": "2026-12-18T01:00:00+00:00"}}),
    (dict(stop_at=" 2026-12-18T01:00+09:00 "), {"timer": {"mode": "at", "at": "2026-12-18T01:00:00+09:00"}}),
    (dict(idle_stop_minutes=30), {"idleMinutes": 30}),
    (dict(stop_after_minutes=None), {"timer": {"mode": "off"}}),
    (dict(stop_at=None), {"timer": {"mode": "off"}}),
    (dict(stop_after_minutes=None, stop_at=None), {"timer": {"mode": "off"}}),
    (dict(idle_stop_minutes=None), {"idleMinutes": None}),
    (dict(stop_after_minutes=None, idle_stop_minutes=None), {"timer": {"mode": "off"}, "idleMinutes": None}),
    (dict(stop_after_minutes=90, idle_stop_minutes=20), {"timer": {"mode": "after", "minutes": 90},
                                                         "idleMinutes": 20}),
])
def test_set_auto_stop_sends_only_what_changes(kwargs, body):
    api = Api({("PUT", AUTO_STOP_PATH): (200, SAVED)})
    result = sync_client(api).set_auto_stop("p-0", "ws", idempotency_key="as-1", **kwargs)
    request = api.sent("PUT", AUTO_STOP_PATH)[0]
    assert _json(request) == body
    assert request.url.params["workspace"] == "ws" and request.headers["Idempotency-Key"] == "as-1"
    assert isinstance(result, AutoStopResult) and result.auto_stop.idle_minutes == 30 and result.replayed is False


def test_set_auto_stop_result_when_everything_is_off():
    api = Api({("PUT", AUTO_STOP_PATH): (200, {"statefulsetName": "p", "autoStop": None})})
    result = sync_client(api).set_auto_stop("p-0", "ws", stop_after_minutes=None, idle_stop_minutes=None)
    assert result.auto_stop is None


def test_set_auto_stop_reports_a_replayed_answer():
    api = Api({("PUT", AUTO_STOP_PATH): lambda r: httpx.Response(200, json=SAVED,
                                                                 headers={"Idempotent-Replayed": "true"})})
    assert sync_client(api).set_auto_stop("p-0", "ws", idle_stop_minutes=30).replayed is True


@pytest.mark.parametrize("kwargs", [
    dict(),                                                         # nothing to change
    dict(stop_after_minutes=60, stop_at="2026-12-18T01:00:00Z"),    # two time stops
    dict(stop_after_minutes=60, stop_at=None),                      # one on, one off
    dict(stop_at=datetime(2026, 12, 18, 1, 0)),                     # no time zone: not guessed
    dict(stop_at="2026-12-18T01:00:00"),
    dict(stop_at="tomorrow"),
    dict(stop_at=""),
    dict(stop_at=1766019600),
    dict(stop_after_minutes=0),
    dict(stop_after_minutes=True),
    dict(stop_after_minutes="60"),
    dict(idle_stop_minutes=-5),
    dict(idle_stop_minutes=30.0),
])
def test_set_auto_stop_checks_arguments_before_sending(kwargs):
    api = Api()
    with pytest.raises(ValueError):
        sync_client(api).set_auto_stop("p-0", "ws", **kwargs)
    assert not api.requests


def test_set_auto_stop_leaves_ranges_to_the_server():
    """A count the server refuses is sent, and its explanation comes back."""
    refused = {"detail": {"title": "Invalid Auto-stop", "message": "Idle stop must be between 10 minutes and 12 "
                                                                   "hours.", "code": "auto_stop_idle_range"}}
    api = Api({("PUT", AUTO_STOP_PATH): (400, refused)})
    with pytest.raises(MeshiveAPIError, match="between 10 minutes and 12 hours") as caught:
        sync_client(api).set_auto_stop("p-0", "ws", idle_stop_minutes=5)
    assert caught.value.status_code == 400 and caught.value.raw["detail"]["code"] == "auto_stop_idle_range"
    assert not isinstance(caught.value, AutoStopUnavailableError)


def test_set_auto_stop_on_a_stopped_pod_is_the_servers_conflict():
    stopped = {"detail": {"title": "Pod Is Stopped", "message": "A timer is for one run. Start the pod first, then "
                                                                "set the timer.", "code": "auto_stop_timer_pod_stopped"}}
    api = Api({("PUT", AUTO_STOP_PATH): (409, stopped)})
    with pytest.raises(ConflictError, match="Start the pod first"):
        sync_client(api).set_auto_stop("p-0", "ws", stop_after_minutes=60)


def test_set_auto_stop_when_the_platform_has_it_turned_off():
    api = Api({("PUT", AUTO_STOP_PATH): (404, DISABLED)})
    with pytest.raises(AutoStopUnavailableError, match="turned off on this Meshive server") as caught:
        sync_client(api).set_auto_stop("p-0", "ws", idle_stop_minutes=30, idempotency_key="as-2")
    assert caught.value.reason == "disabled" and isinstance(caught.value, NotFoundError)
    assert caught.value.idempotency_key == "as-2"


@pytest.mark.parametrize("status, body", [(404, {"detail": "Not Found"}), (405, {"detail": "Method Not Allowed"})])
def test_set_auto_stop_on_an_older_server(status, body):
    api = Api({("PUT", AUTO_STOP_PATH): (status, body), ("POST", KEEP_PATH): (status, body)})
    with pytest.raises(AutoStopUnavailableError, match="does not support auto-stop yet") as caught:
        sync_client(api).set_auto_stop("p-0", "ws", stop_after_minutes=60)
    assert caught.value.reason == "unsupported"
    with pytest.raises(AutoStopUnavailableError, match="does not support auto-stop yet"):
        sync_client(api).keep_pod_running("p-0", "ws")


def test_a_missing_pod_stays_not_found():
    missing = {"detail": {"title": "Pod Not Found", "message": "No pod named 'p-0' in workspace 'ws'."}}
    api = Api({("PUT", AUTO_STOP_PATH): (404, missing)})
    with pytest.raises(NotFoundError, match="No pod named") as caught:
        sync_client(api).set_auto_stop("p-0", "ws", stop_after_minutes=60)
    assert not isinstance(caught.value, AutoStopUnavailableError)


def test_set_auto_stop_async():
    api = Api({("PUT", AUTO_STOP_PATH): (200, SAVED)})
    result = asyncio.run(async_client(api).set_auto_stop("p-0", "ws", stop_after_minutes=120))
    assert result.auto_stop.stop_kind == "idle" and api.body("PUT", AUTO_STOP_PATH) == {
        "timer": {"mode": "after", "minutes": 120}}
    with pytest.raises(ValueError):
        asyncio.run(async_client(api).set_auto_stop("p-0", "ws", stop_at=datetime(2026, 12, 18, 1, 0)))
    api = Api({("PUT", AUTO_STOP_PATH): (404, DISABLED)})
    with pytest.raises(AutoStopUnavailableError):
        asyncio.run(async_client(api).set_auto_stop("p-0", "ws", idle_stop_minutes=30))


# --- keep_pod_running --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kwargs, body", [
    (dict(), {"minutes": 60}),
    (dict(minutes=120), {"minutes": 120}),
    (dict(minutes=30, kind="timer"), {"minutes": 30, "kind": "timer"}),
    (dict(kind="idle"), {"minutes": 60, "kind": "idle"}),
])
def test_keep_pod_running(kwargs, body):
    api = Api({("POST", KEEP_PATH): (200, SAVED)})
    result = sync_client(api).keep_pod_running("p-0", "ws", idempotency_key="kr-1", **kwargs)
    request = api.sent("POST", KEEP_PATH)[0]
    assert _json(request) == body and request.headers["Idempotency-Key"] == "kr-1"
    assert result.auto_stop.timer_at == datetime(2026, 12, 18, 1, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("kwargs", [dict(minutes=0), dict(minutes=True), dict(minutes="60"), dict(kind="both"),
                                    dict(kind="")])
def test_keep_pod_running_checks_arguments_before_sending(kwargs):
    api = Api()
    with pytest.raises(ValueError):
        sync_client(api).keep_pod_running("p-0", "ws", **kwargs)
    assert not api.requests


def test_keep_pod_running_needs_a_running_pod():
    refused = {"detail": {"title": "Pod Is Not Running", "message": "Keep running works while the pod is running.",
                          "code": "auto_stop_pod_state"}}
    api = Api({("POST", KEEP_PATH): (409, refused)})
    with pytest.raises(ConflictError, match="while the pod is running"):
        sync_client(api).keep_pod_running("p-0", "ws")


def test_keep_pod_running_async():
    api = Api({("POST", KEEP_PATH): (200, {"statefulsetName": "p", "autoStop": None})})
    result = asyncio.run(async_client(api).keep_pod_running("p-0", "ws", minutes=15, kind="timer"))
    assert result.auto_stop is None and api.body("POST", KEEP_PATH) == {"minutes": 15, "kind": "timer"}


# --- Auto-stop on a new pod --------------------------------------------------------------------------------------

def _create_api(capabilities=CAPABILITIES, routes=None):
    return Api(routes, template=TEMPLATE, capabilities=capabilities)


@pytest.mark.parametrize("kwargs, auto_stop", [
    (dict(stop_after_minutes=120), {"timer": {"mode": "after", "minutes": 120}}),
    (dict(stop_at="2026-12-18T01:00:00+09:00", idle_stop_minutes=30),
     {"timer": {"mode": "at", "at": "2026-12-18T01:00:00+09:00"}, "idleMinutes": 30}),
    (dict(idle_stop_minutes=30), {"idleMinutes": 30}),
])
def test_create_pod_sends_auto_stop(kwargs, auto_stop):
    api = _create_api()
    sync_client(api).create_pod("p", 457, workspace="ws", **kwargs)
    assert api.body("POST", "/v1/sdk/pods")["autoStop"] == auto_stop
    assert api.sent("GET", "/v1/capabilities")
    sync_client(api).estimate_pod("p", 457, workspace="ws", **kwargs)
    assert api.body("POST", "/v1/sdk/pods/estimate")["autoStop"] == auto_stop


def test_create_pod_without_auto_stop_sends_none_and_reads_nothing_more():
    """Without the auto-stop arguments the request is the same as before, so older servers see no change."""
    api = _create_api(capabilities=OLD_CAPABILITIES)
    sync_client(api).create_pod("p", 457, workspace="ws", stop_after_minutes=None, idle_stop_minutes=None)
    assert "autoStop" not in api.body("POST", "/v1/sdk/pods")
    assert not api.sent("GET", "/v1/capabilities")          # the template has no public port to lock either


@pytest.mark.parametrize("capabilities", [OLD_CAPABILITIES, {"schemaVersion": 1}])
def test_create_pod_refuses_auto_stop_a_server_would_drop(capabilities):
    """An older server would create the pod without auto-stop, so nothing is sent."""
    for method in ("create_pod", "estimate_pod"):
        api = _create_api(capabilities=capabilities)
        with pytest.raises(AutoStopUnavailableError, match="does not support auto-stop yet") as caught:
            getattr(sync_client(api), method)("p", 457, workspace="ws", stop_after_minutes=60)
        assert caught.value.reason == "unsupported"
        assert not api.sent("POST", "/v1/sdk/pods") and not api.sent("POST", "/v1/sdk/pods/estimate")


def test_create_pod_on_a_server_without_capabilities():
    api = _create_api()
    api.routes[("GET", "/v1/capabilities")] = (404, {"detail": "Not Found"})
    with pytest.raises(AutoStopUnavailableError, match="nothing was created"):
        sync_client(api).create_pod("p", 457, workspace="ws", idle_stop_minutes=30)
    assert not api.sent("POST", "/v1/sdk/pods")


def test_create_pod_while_auto_stop_is_switched_off():
    """A server that knows auto-stop decides itself (capabilities are cached for minutes); its 404 is explained."""
    api = _create_api(capabilities=SWITCHED_OFF, routes={("POST", "/v1/sdk/pods"): (404, DISABLED)})
    with pytest.raises(AutoStopUnavailableError, match="turned off on this Meshive server right now, so nothing "
                                                       "was created") as caught:
        sync_client(api).create_pod("p", 457, workspace="ws", stop_after_minutes=60)
    assert caught.value.reason == "disabled" and api.sent("POST", "/v1/sdk/pods")


@pytest.mark.parametrize("kwargs", [dict(stop_after_minutes=60, stop_at="2026-12-18T01:00:00Z"),
                                    dict(stop_at=datetime(2026, 12, 18, 1, 0)), dict(idle_stop_minutes=0)])
def test_create_pod_checks_auto_stop_before_sending(kwargs):
    api = _create_api()
    with pytest.raises(ValueError):
        sync_client(api).create_pod("p", 457, workspace="ws", **kwargs)
    assert not api.requests


def test_create_pod_async_checks_the_server():
    api = _create_api()
    asyncio.run(async_client(api).create_pod("p", 457, workspace="ws", stop_after_minutes=90))
    assert api.body("POST", "/v1/sdk/pods")["autoStop"] == {"timer": {"mode": "after", "minutes": 90}}
    api = _create_api(capabilities=OLD_CAPABILITIES)
    with pytest.raises(AutoStopUnavailableError):
        asyncio.run(async_client(api).estimate_pod("p", 457, workspace="ws", idle_stop_minutes=30))
    assert not api.sent("POST", "/v1/sdk/pods/estimate")


# --- CLI ---------------------------------------------------------------------------------------------------------

@pytest.fixture
def api(monkeypatch):
    """The CLI on top of the real client, with the HTTP layer answered by an Api."""
    handler = Api({("PUT", AUTO_STOP_PATH): (200, SAVED), ("POST", KEEP_PATH): (200, SAVED),
                   ("GET", "/v1/sdk/pods/p-0"): (200, {**POD, "autoStop": STATE}),
                   ("GET", "/v1/sdk/pods"): (200, {"pods": [POD]}),
                   ("GET", "/v1/sdk/transactions/8"): (200, {"transactionId": 8, "status": "done",
                                                             "transactionSteps": []})},
                  template=TEMPLATE, capabilities=CAPABILITIES)
    monkeypatch.setattr(cli, "Meshive", lambda *a, **kw: sync_client(handler))
    return handler


@pytest.mark.parametrize("argv, body", [
    (["--stop-after", "2h"], {"timer": {"mode": "after", "minutes": 120}}),
    (["--stop-after", "90"], {"timer": {"mode": "after", "minutes": 90}}),
    (["--stop-at", "2026-12-18T01:00+09:00"], {"timer": {"mode": "at", "at": "2026-12-18T01:00:00+09:00"}}),
    (["--idle-stop", "30m"], {"idleMinutes": 30}),
    (["--timer-off"], {"timer": {"mode": "off"}}),
    (["--idle-off"], {"idleMinutes": None}),
    (["--timer-off", "--idle-stop", "1h30m"], {"timer": {"mode": "off"}, "idleMinutes": 90}),
    (["--off"], {"timer": {"mode": "off"}, "idleMinutes": None}),
])
def test_cli_pod_auto_stop_sets_what_is_given(api, capsys, argv, body):
    assert cli.main(["pod-auto-stop", "ws", "p-0", *argv]) == 0
    assert api.body("PUT", AUTO_STOP_PATH) == body
    captured = capsys.readouterr()
    assert "auto-stop: " in captured.out and "idle stop after 30m" in captured.out
    assert "[y/N]" not in captured.err                      # like pod-stop, it doesn't ask


def test_cli_pod_auto_stop_reads_a_time_of_day_as_local_time(api):
    assert cli.main(["pod-auto-stop", "ws", "p-0", "--stop-at", "23:59"]) == 0
    sent = datetime.fromisoformat(api.body("PUT", AUTO_STOP_PATH)["timer"]["at"])
    local = sent.astimezone()
    assert sent.utcoffset() is not None and (local.hour, local.minute) == (23, 59)
    assert timedelta(0) < sent - datetime.now(timezone.utc) <= timedelta(days=1)


def test_cli_stop_at_time_of_day_rolls_to_tomorrow():
    now = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    assert write_cli._stop_at("13:30", now).astimezone().date() == now.date()
    assert write_cli._stop_at("11:00", now).astimezone().date() == now.date() + timedelta(days=1)
    assert write_cli._stop_at("12:00", now).astimezone().date() == now.date() + timedelta(days=1)
    assert write_cli._stop_at("2026-12-18 01:00").utcoffset() is not None      # no offset: this computer's zone
    assert write_cli._stop_at("2026-12-18T01:00Z").utcoffset() == timedelta(0)


@pytest.mark.parametrize("value, minutes", [("30m", 30), ("2h", 120), ("1h30m", 90), ("1d", 1440), ("45", 45),
                                            ("45min", 45), (" 2H ", 120), ("1d2h", 1560)])
def test_cli_durations(value, minutes):
    assert write_cli._duration_minutes(value, "--x") == minutes


@pytest.mark.parametrize("argv", [
    ["--stop-after", "soon"], ["--stop-after", "0"], ["--stop-after", "30s"], ["--idle-stop", ""],
    ["--stop-at", "25:00"], ["--stop-at", "tomorrow"], ["--off", "--idle-stop", "30m"], ["--off", "--timer-off"],
])
def test_cli_pod_auto_stop_refuses_bad_options(api, capsys, argv):
    assert cli.main(["pod-auto-stop", "ws", "p-0", *argv]) == 2
    assert "Error:" in capsys.readouterr().err and not api.sent("PUT", AUTO_STOP_PATH)


@pytest.mark.parametrize("argv", [["--stop-after", "1h", "--stop-at", "01:00"], ["--stop-after", "1h", "--timer-off"],
                                  ["--idle-stop", "30m", "--idle-off"]])
def test_cli_pod_auto_stop_options_that_exclude_each_other(api, argv):
    with pytest.raises(SystemExit) as caught:
        cli.main(["pod-auto-stop", "ws", "p-0", *argv])
    assert caught.value.code == 2 and not api.sent("PUT", AUTO_STOP_PATH)


def test_cli_pod_auto_stop_without_options_shows_it(api, capsys):
    assert cli.main(["pod-auto-stop", "ws", "p-0"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("auto-stop: time stop") and "idle now, stops" in out
    assert not api.sent("PUT", AUTO_STOP_PATH)
    assert cli.main(["pod-auto-stop", "ws", "p-0", "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == STATE
    api.routes[("GET", "/v1/sdk/pods/p-0")] = (200, POD)
    assert cli.main(["pod-auto-stop", "ws", "p-0"]) == 0
    assert capsys.readouterr().out.strip() == "Auto-stop is off."


def test_cli_pod_auto_stop_errors(api, capsys):
    api.routes[("PUT", AUTO_STOP_PATH)] = (404, DISABLED)
    assert cli.main(["pod-auto-stop", "ws", "p-0", "--idle-stop", "30m"]) == 1
    assert "Auto-stop is turned off on this Meshive server right now" in capsys.readouterr().err


def test_cli_pod_auto_stop_without_a_workspace_uses_the_personal_space(api, capsys):
    api.routes[("GET", "/v1/sdk/workspaces")] = (200, [{"namespaceName": "ws", "workspaceName": "Personal",
                                                         "isPersonal": True}])
    assert cli.main(["pod-auto-stop", "p-0", "--stop-after", "2h"]) == 0
    assert api.sent("PUT", AUTO_STOP_PATH)[0].url.params["workspace"] == "ws"
    assert "Using workspace" in capsys.readouterr().err


@pytest.mark.parametrize("argv, body", [([], {"minutes": 60}), (["--for", "2h"], {"minutes": 120}),
                                        (["--only", "idle"], {"minutes": 60, "kind": "idle"})])
def test_cli_pod_keep_running(api, capsys, argv, body):
    assert cli.main(["pod-keep-running", "ws", "p-0", *argv]) == 0
    assert api.body("POST", KEEP_PATH) == body
    assert "auto-stop: " in capsys.readouterr().out


def test_cli_pod_keep_running_refuses_bad_options(api, capsys):
    assert cli.main(["pod-keep-running", "ws", "p-0", "--for", "later"]) == 2
    with pytest.raises(SystemExit):
        cli.main(["pod-keep-running", "ws", "p-0", "--only", "both"])
    assert not api.sent("POST", KEEP_PATH)


def test_cli_pod_create_with_auto_stop(api, capsys):
    assert cli.main(["pod-create", "ws", "train", "--template", "457", "--stop-after", "2h", "--idle-stop", "30m",
                     "--yes"]) == 0
    assert api.body("POST", "/v1/sdk/pods")["autoStop"] == {"timer": {"mode": "after", "minutes": 120},
                                                            "idleMinutes": 30}
    assert api.body("POST", "/v1/sdk/pods/estimate")["autoStop"] == {"timer": {"mode": "after", "minutes": 120},
                                                                     "idleMinutes": 30}
    out = capsys.readouterr().out
    assert "auto-stop: 2h after it starts running, or after 30m with no GPU, CPU, disk or network use" in out


def test_cli_pod_create_estimate_says_the_auto_stop(api, capsys):
    assert cli.main(["pod-create", "ws", "train", "--template", "457", "--stop-at", "2026-12-18T01:00+09:00",
                     "--estimate"]) == 0
    # The time is printed in this computer's zone: compare the instant, not the clock face.
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("auto-stop: at "))
    assert datetime.fromisoformat(line.removeprefix("auto-stop: at ")) == datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc)
    assert not api.sent("POST", "/v1/sdk/pods")
    with pytest.raises(SystemExit):
        cli.main(["pod-create", "ws", "train", "--template", "457", "--stop-after", "1h", "--stop-at", "01:00"])


def test_cli_pod_create_on_an_older_server(api, capsys):
    api.routes[("GET", "/v1/capabilities")] = (200, OLD_CAPABILITIES)
    assert cli.main(["pod-create", "ws", "train", "--template", "457", "--idle-stop", "30m", "--yes"]) == 1
    assert "does not support auto-stop yet" in capsys.readouterr().err
    assert not api.sent("POST", "/v1/sdk/pods")


def test_cli_pods_shows_an_auto_stop_column_only_when_a_pod_has_one(api, capsys):
    assert cli.main(["pods", "ws"]) == 0
    header = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("NAME"))
    assert "AUTO-STOP" not in header
    soon = (datetime.now(timezone.utc) + timedelta(hours=2, minutes=1)).isoformat()
    api.routes[("GET", "/v1/sdk/pods")] = (200, {"pods": [
        POD, {**POD, "podName": "q-0", "userAlias": "eval", "autoStop": {"timerAt": soon, "idleMinutes": 30}}]})
    assert cli.main(["pods", "ws"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert next(line for line in lines if line.startswith("NAME")).split()[-1] == "AUTO-STOP"
    assert next(line for line in lines if line.startswith("eval")).endswith("in 2h1m, 30m idle")


def test_cli_pod_shows_auto_stop(api, capsys):
    assert cli.main(["pod", "ws", "p-0"]) == 0
    out = capsys.readouterr().out
    assert "auto-stop: time stop" in out and "           idle stop after 30m" in out
    api.routes[("GET", "/v1/sdk/pods/p-0")] = (200, POD)
    assert cli.main(["pod", "ws", "p-0"]) == 0
    assert "auto-stop" not in capsys.readouterr().out


# --- Formatting --------------------------------------------------------------------------------------------------

def test_auto_stop_cell_and_lines():
    later = datetime.now(timezone.utc) + timedelta(hours=1, minutes=1)
    assert fmt.auto_stop_cell(None) == "-" and fmt.auto_stop_lines(None) == []
    pending = AutoStop(timer_after_minutes=90)
    assert fmt.auto_stop_cell(pending) == "1h30m after start"
    assert fmt.auto_stop_lines(pending) == ["auto-stop: time stop 1h30m after the pod starts running"]
    active = AutoStop(timer_at=later, idle_minutes=720, idle_state="active",
                      idle_signals={"gpu": True, "cpu": None, "disk": False, "network": True})
    assert fmt.auto_stop_cell(active) == "in 1h1m, 12h idle"
    assert fmt.auto_stop_lines(active)[1].endswith("; in use now (gpu, network)")
    assert fmt.auto_stop_lines(AutoStop(idle_minutes=10, idle_state="unknown"))[0].endswith("can't be read now")
    assert fmt.auto_stop_cell(AutoStop(idle_minutes=10, stopping=True)) == "stopping"
    assert fmt.minutes(1500) == "1d1h" and fmt.minutes(10080) == "7d"


def test_auto_stop_time_left_is_rounded_to_the_minute():
    """A stop just set or postponed to 2 hours is a hair under 2 hours away when it is shown: it reads 'in 2h', not
    'in 1 hour' (found on a dev server: pod-keep-running moved the stop to 2 hours and printed 'in 1 hour')."""
    now = datetime(2026, 12, 17, 3, 10, tzinfo=timezone.utc)
    assert fmt.until(now + timedelta(hours=2, seconds=-1), now=now) == "in 2h"
    assert fmt.until(now + timedelta(minutes=90, seconds=20), now=now) == "in 1h30m"
    assert fmt.until(now + timedelta(minutes=4, seconds=50), now=now) == "in 5m"
    assert fmt.until(now + timedelta(seconds=20), now=now) == "now"
    assert fmt.until(now - timedelta(minutes=3), now=now) == "now"
    assert fmt.until(now + timedelta(days=2, minutes=1), now=now) == "in 2d1m"
    soon = datetime.now(timezone.utc) + timedelta(hours=2, seconds=-1)
    assert fmt.auto_stop_cell(AutoStop(timer_at=soon, idle_minutes=15)) == "in 2h, 15m idle"
    assert fmt.auto_stop_lines(AutoStop(timer_at=soon))[0].startswith("auto-stop: time stop in 2h (")


def test_cli_pod_says_auto_stop_stopped_it(api, capsys):
    """Auto-stop is the user's own setting: the pod isn't shown as stopped by the system."""
    api.routes[("GET", "/v1/sdk/pods/p-0")] = (200, {**POD, "status": "stopped", "stopReasonCode": "auto_stop_idle",
                                                     "stopReasonDetail": "Stopped by auto-stop after the pod was idle "
                                                                         "for 30 minutes"})
    assert cli.main(["pod", "ws", "p-0"]) == 0
    out = capsys.readouterr().out
    assert "stopped by its auto-stop (Stopped by auto-stop after the pod was idle for 30 minutes)" in out
    assert "stopped by the system" not in out


def test_unsupported_set_says_what_to_do_instead():
    api = Api({("PUT", AUTO_STOP_PATH): (404, {"detail": "Not Found"})})
    with pytest.raises(AutoStopUnavailableError, match="Stop the pod with stop_pod"):
        sync_client(api).set_auto_stop("p-0", "ws", idle_stop_minutes=30)


def test_both_time_stops_message():
    with pytest.raises(ValueError, match="not both$"):
        meshive._write.auto_stop_body(stop_after_minutes=60, stop_at="2026-12-18T01:00:00Z")
    with pytest.raises(ValueError, match="pass it alone"):
        meshive._write.auto_stop_body(stop_after_minutes=60, stop_at=None)
