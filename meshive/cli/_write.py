"""CLI write commands: workspace-create/update/delete, pod-create/update/stop/start/restart/delete, storage-create/update/connect/delete,
serving-deploy/scale/pause/resume/delete, task-submit/stop, logs, task-logs.
Also models, hf-tokens, model-detect, model-register, model-delete (model registration for serving), asset-import, civitai-keys.
Pods: pod-exec runs a command in a running pod (pod-exec-status reads a background one); asset-upload uploads a
local file or folder as an asset. pod-auto-stop shows, sets or turns off a pod's auto-stop (its time stop and idle
stop), and pod-keep-running postpones a coming one; pod-create takes the same --stop-after, --stop-at and
--idle-stop. pod-assets lists a pod's input assets, or removes and adds some (it asks first).
SSH: ssh runs ssh with the account's key when the pod takes it (else prints a one-time password); cp copies files to
or from a pod with scp over that key; ssh-key lists, adds and removes the account's public keys; ssh-config writes
Host blocks for a pod (see _ssh.py).
Port locks: port-lock / port-unlock switch one public port's lock; port-preflight lets CORS preflight requests to a
locked port through without a key; port-keys, port-key-create, port-key-roll and port-key-revoke manage the port's
access keys; pod-browser-sessions-revoke signs out the browser sessions on a pod's locked ports, and
workspace-browser-sessions-revoke those on every pod of a workspace. port-forward (in _forward.py) reaches a locked
port through 127.0.0.1.
Hosting: maintenance-schedule/update/end/extend/cancel, machine-list-for-rent, machine-unlist/retry/delete,
host-message-send, host-messages-mark-read, machine-credentials, host-install. feedback sends a report to the
Meshive team (it asks first). The names machine-list and
host-messages-read still work and print a note on stderr (see _RENAMED); they are removed in 2.0.

Spending limit: `limits` shows the monthly limit (account, or a space's with --workspace), `limits set --monthly USD
[--email-only]` sets it and `limits remove` removes it. Setting asks only when this month's spend is already over the new limit
(running work would stop at once); removing asks, because it lifts the protection.

Rule: commands that cost money or can't be undone (create/start/deploy/submit/delete, plus serving-scale and
serving-resume, which can raise cost) first show an estimate or summary and ask for confirmation without `--yes` (exit 2 if not a TTY).
workspace-create, model-register and asset-import cost nothing and don't ask. workspace-update is free but asks, because
every member of the workspace sees the new name.
`--estimate` shows the estimate and stops. `pod-create --wait` exits 1 if the pod isn't ready in time or its creation fails
(the accepted transaction is printed, and a failure's reason). `workspace-create --wait` waits for `running` and exits 1
if that doesn't happen in time. `workspace-delete` checks first: a workspace that isn't empty exits 1 without asking, and
`--check` stops after the check (exit 0 if it can be deleted, 1 if not).
Hosting commands that reach other users (maintenance, unlisting, removal, messages) or reveal a secret (machine
credentials, install commands) ask first; machine-delete asks for the machine ID to be typed.
machine-list-for-rent, machine-retry and host-messages-mark-read change only your own machine's state and don't ask,
as in the console.
Opening a port asks first: port-unlock, `port-preflight … on`, and pod-create / pod-update (which always ask) say
which ports would be open, and which would be locked, before the question. port-key-revoke, port-key-roll,
pod-browser-sessions-revoke and workspace-browser-sessions-revoke ask too, because clients or members using the
port lose access. port-lock, `port-preflight … off` and port-key-create only add protection and don't ask. A new key's value is printed once.
pod-auto-stop and pod-keep-running don't ask, like pod-stop: an auto-stop stops the pod as pod-stop does, and
turning it off or postponing it leaves a running pod running.
port-lock and port-unlock wait until the choice is in effect and exit 1 when it isn't confirmed within 60 seconds.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import stat
import sys
import time
import warnings
from datetime import datetime, time as clock_time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

import httpx

from . import _format as fmt
from . import _ssh as ssh_cli
from .. import _credentials, _write as _write_body
from .._client import LONG_RUNNING_READ_TIMEOUT, _NOT_STARTED_EXCEPTIONS, Meshive
from ..exceptions import (ConflictError, EndpointLockUnavailableError, MeshiveAPIError, MeshiveError, NotFoundError,
                          PodCreationFailedError, PortNotLockedError, WaitTimeoutError)
from ..models import (AccessKey, AccessKeyCreated, AutoStop, ListingResult, Logs, MachineClients, MachineDeleteCheck,
                      MachineDeleted, MaintenanceAction,
                      MaintenanceEstimate, Pod, PodAssets, PodEstimate, PodInputAsset, PodUpdated, PodUpdateEstimate, PortLock, PreviousRun,
                      ResourceAction, SshConnection,
                      StorageConnection, StorageEstimate, StorageUpdateEstimate, TaskEstimate, WatchedFolder, WorkspaceDeleteCheck,
                      WorkspaceEstimate, WorkspaceSpendingLimit, WorkspaceUpdateEstimate)
from ..pod_notes import (pod_deletion_notes, pod_move_notes, pod_stop_notes, removed_folders_note, saved_folders_note)

Handler = Callable[[Meshive, argparse.Namespace, str, bool], int]


def _emit(output: str, raw: object, ids: list[str], show: Callable[[], None]) -> None:
    if output == "json":
        print(json.dumps(raw, indent=2, ensure_ascii=False))
    elif output == "name":
        for value in ids:
            print(fmt.clean(value))
    else:
        show()


def _emit_estimate(output: str, estimate: (PodEstimate | StorageEstimate | TaskEstimate | PodUpdateEstimate
                                           | StorageUpdateEstimate | WorkspaceEstimate),
                   show: Callable[[], None]) -> None:
    """`--estimate` output. json is the server payload only, table is the estimate table, name is one headline number
    like credit and asset-storage — the hourly estimate with the table's rounding (3 decimals), without `$` or thousands separators. Not printed when the unit price is unknown (CPU-preset tasks)."""
    ids: list[str] = []
    if output == "name":
        price = fmt.money_hourly(estimate.price_per_hour)
        if price != "-":
            ids.append(price.replace("$", "").replace(",", ""))
    _emit(output, estimate.raw, ids, show)


def _confirm(args: argparse.Namespace, question: str) -> bool:
    """Passes with --yes. Otherwise asks on a TTY; non-interactive runs print a hint and decline."""
    if getattr(args, "yes", False):
        return True
    if not sys.stdin.isatty():
        print("Error: this command needs confirmation. Re-run with --yes to confirm.", file=sys.stderr)
        return False
    # Ask on stderr — when stdout isn't a terminal, input() writes the prompt to stdout, so with `-o json > out.json`, `| jq`
    # or `id=$(… -o name)` the prompt ends up in the result and the person never sees it. Flush stdout before asking, as input() does —
    # in a pipe it's block-buffered and the estimate table printed earlier would land after the prompt (flush errors are ignored like input() does). EOF without an answer declines.
    try:
        sys.stdout.flush()
    except OSError:
        pass
    print(f"{question} [y/N] ", end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() in ("y", "yes")


def _kv(pairs: list[tuple[str, str]]) -> None:
    width = max(len(k) for k, _ in pairs)
    for key, value in pairs:
        print(f"{key + ':':<{width + 2}}{fmt.clean(str(value))}")


def _parse_env(values: list[str] | None) -> dict[str, str]:
    env: dict[str, str] = {}
    for item in values or []:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"--env expects KEY=VALUE, got {item!r}")
        env[key.strip()] = value
    return env


def _parse_volumes(values: list[str] | None) -> list[tuple[str, str]]:
    out = []
    for item in values or []:
        storage, sep, mount = item.partition(":/")          # a name may hold a ":" of its own
        if not sep or not storage.strip():
            raise ValueError(f"--volume expects STORAGE:/mount/path, got {item!r}")
        out.append((storage.strip(), "/" + mount))
    return out


def _local_volume_size(text: str) -> dict[str, Any] | None:
    """SIZE_GB → {"size_gb"}; "flexible" or "flexible/MAX_GB" → a flexible volume (starts small, grows as it fills,
    up to MAX_GB when given). None when it is neither."""
    text = text.strip()
    mode, sep, max_text = text.partition("/")
    if mode.lower() == "flexible":
        if not sep:
            return {"size_mode": "flexible"}
        try:
            return {"size_mode": "flexible", "max_size_gb": int(max_text)}
        except ValueError:
            return None
    try:
        return {"size_gb": int(text)}
    except ValueError:
        return None


def _parse_local_volumes(values: list[str] | None) -> list[dict[str, Any]]:
    """NAME:/PATH:SIZE_GB[:encrypted] — new local storage created with the pod. SIZE_GB may be "flexible" (starts
    small and grows as it fills) or "flexible/MAX_GB". Limits (such as the minimum size) are the server's."""
    out = []
    for item in values or []:
        parts = item.split(":")
        flag = parts[3].strip().lower() if len(parts) == 4 else ""
        valid = len(parts) in (3, 4) and parts[0].strip() and parts[1].startswith("/") and flag in ("", "encrypted")
        size = _local_volume_size(parts[2]) if valid else None
        if size is None:
            raise ValueError(f"--local-volume expects NAME:/PATH:SIZE_GB[:encrypted] (SIZE_GB may be flexible or "
                             f"flexible/MAX_GB), got {item!r}")
        entry: dict[str, Any] = {"name": parts[0].strip(), "mount_path": parts[1], **size}
        if flag:
            entry["encrypted"] = True
        out.append(entry)
    return out


def _deprecated_flag(flag: str, value: Any, why: str) -> None:
    """A flag that is still accepted but no longer does anything — say so instead of silently dropping it."""
    if value:
        print(f"Warning: {flag} is deprecated and ignored ({why}); it will be removed in 2.0.", file=sys.stderr)


def _parse_ports(values: list[str] | None) -> list[dict[str, Any]]:
    """8888 | 8888:jupyter | 8888:jupyter:internal"""
    out = []
    for item in values or []:
        parts = item.split(":")
        try:
            port = int(parts[0])
        except ValueError:
            raise ValueError(f"--port expects PORT[:NAME[:internal]], got {item!r}") from None
        entry: dict[str, Any] = {"port": port, "external": not (len(parts) > 2 and parts[2] == "internal")}
        if len(parts) > 1 and parts[1]:
            entry["name"] = parts[1]
        out.append(entry)
    return out


_TEMPLATE_PORT_USAGE = ("--template-port expects PORT[:NAME][:NEW_PORT][:internal|external], "
                        "e.g. 8080:ide, 8080::8443 or 8080:::internal")


def _parse_template_ports(values: list[str] | None) -> list[dict[str, Any]]:
    """PORT[:NAME][:NEW_PORT][:internal|external] — change a port the template opens. The fields are positional and an
    empty one keeps what the template has: 8080:ide renames, 8080::8443 renumbers, 8080:::internal hides,
    8080:ide:8443:external does all three. A NAME of only digits, or internal/external, is refused: it would read as
    another field, so the error shows where that field goes."""
    out = []
    for item in values or []:
        parts = [part.strip() for part in item.split(":")]
        if len(parts) > 4:
            raise ValueError(f"{_TEMPLATE_PORT_USAGE}; got {item!r}")
        port_text, name, new_port_text, visibility = parts + [""] * (4 - len(parts))
        try:
            entry: dict[str, Any] = {"port": int(port_text)}
            new_port = int(new_port_text) if new_port_text else None
        except ValueError:
            raise ValueError(f"{_TEMPLATE_PORT_USAGE}; got {item!r}") from None
        if name.isdigit():
            raise ValueError(f"--template-port {item!r} would rename the port to {name!r}; "
                             f"to give it the number {name}, write {port_text}::{name}")
        if name.lower() in ("internal", "external"):
            raise ValueError(f"--template-port {item!r} would rename the port to {name!r}; "
                             f"to make it {name.lower()}, write {port_text}:::{name.lower()}")
        if visibility.lower() not in ("", "internal", "external"):
            raise ValueError(f"{_TEMPLATE_PORT_USAGE}; got {item!r}")
        if name:
            entry["name"] = name
        if new_port is not None:
            entry["new_port"] = new_port
        if visibility:
            entry["external"] = visibility.lower() == "external"
        out.append(entry)
    return out


def _apply_port_locks(ports: list[dict[str, Any]], template_ports: list[dict[str, Any]],
                      lock: list[int] | None, unlock: list[int] | None) -> list[dict[str, Any]]:
    """--lock-port PORT / --unlock-port PORT → `locked` on that port's entry: a port from --port, a port named by
    --template-port (by its current or its new number), or otherwise a new template_ports entry for a port the
    template (or, in pod-update, the pod) already has. Returns the template_ports list."""
    both = sorted(set(lock or []) & set(unlock or []))
    if both:
        raise ValueError(f"--lock-port and --unlock-port both name port {both[0]}")
    template_ports = list(template_ports)
    for locked, numbers in ((True, lock), (False, unlock)):
        for port in numbers or []:
            entry = (next((e for e in ports if e["port"] == port), None)
                     or next((e for e in template_ports if port in (e["port"], e.get("new_port"))), None))
            if entry is None:
                entry = {"port": port}
                template_ports.append(entry)
            entry["locked"] = locked
    return template_ports


def _port_lock_cell(port_locks: dict[int, bool]) -> str:
    return ", ".join(f"{port} {'locked' if locked else 'unlocked'}" for port, locked in sorted(port_locks.items()))


def _warn_open_ports(ports: list[int]) -> None:
    """Said on stderr before the question, so opening a port to everyone is never confirmed unseen."""
    if ports:
        listed = ", ".join(str(port) for port in sorted(ports))
        print(f"Port {listed} will be open to anyone with the URL (not locked).", file=sys.stderr)


def _say_port_locks(port_locks: dict[int, bool]) -> None:
    """Before the question of a pod-update: which ports the change locks (a new public port is locked unless
    --no-lock or --unlock-port says otherwise), and which it leaves or makes open to everyone."""
    locked = sorted(port for port, value in port_locks.items() if value)
    if locked:
        print(f"Port {', '.join(str(port) for port in locked)} will be locked: only workspace members signed in to "
              "the console and programs with an access key (`meshive port-key-create`) get through.", file=sys.stderr)
    _warn_open_ports([port for port, value in port_locks.items() if not value])


def _lock_unavailable(err: EndpointLockUnavailableError, done: str, way_out: str) -> int:
    """The server can't lock ports: nothing was done. Say so in the CLI's own flags (the SDK's message names Python
    arguments). The command never falls back to open ports by itself."""
    why = ("port locking is turned off on this Meshive server right now" if err.reason == "disabled"
           else "this Meshive server doesn't support locking ports yet")
    print(fmt.clean(f"Error: {why}, so nothing was {done}. {way_out} Otherwise try again later."), file=sys.stderr)
    return 1


def _usage_warning(value: str | bool | None) -> dict[str, Any]:
    """storage-create --usage-warning [PERCENT] → create_storage arguments. The bare flag (True) turns the warning on
    at the server's default threshold (90%); PERCENT (1-100, as the console shows it) becomes the 0-1 threshold."""
    if value is None:
        return {}
    if value is True:
        return {"usage_warning": True}
    try:
        percent = int(value.strip().rstrip("%"))
    except ValueError:
        percent = 0
    if not 1 <= percent <= 100:
        raise ValueError(f"--usage-warning expects a whole percentage from 1 to 100 (e.g. 90), got {value!r}")
    return {"usage_warning": True, "usage_warning_threshold": percent / 100}


def _parse_input_assets(values: list[str] | None) -> list[dict[str, Any]]:
    out = []
    for item in values or []:
        asset, sep, _ = item.partition(":")
        if sep:
            # ASSET_ID:VERSION, accepted by earlier releases — assets have no versions and the server ignored it. Only warn so scripts don't break.
            print(f"Warning: {item!r}: assets no longer have versions; using {asset.strip()!r}.", file=sys.stderr)
        out.append({"asset": asset.strip()})
    return out


# =============================================================================
# Output
# =============================================================================

def _print_pod_estimate(est: PodEstimate, color: bool) -> None:
    res = est.resources
    hw = (f"{res.get('gpu_count')}× {res.get('gpu_model')} ({res.get('vram_gb')} GB)" if res.get("gpu_model")
          else f"CPU ({res.get('cpu_model', '-')})")
    _kv([("estimate", fmt.paint(f"{fmt.money_hourly(est.price_per_hour)}/hr", "green", color)),
         ("hardware", hw),
         ("vcpu / ram", f"{res.get('vcpu')} vCPU / {res.get('ram_gb')} GiB"),
         ("disk", f"{res.get('disk_gb')} GiB"),
         ("rental", str(res.get("rental_type", "-"))),
         ("template", f"{est.template.get('name', '-')} (#{est.template.get('id', '-')})"),
         ("breakdown", ", ".join(f"{k}={fmt.money_hourly(v)}" for k, v in est.breakdown.items()) or "-"),
         ("available", str(est.availability.get("available_gpus", est.availability.get("machine_count", "-"))))])
    if est.volumes:
        print(fmt.clean("volumes:   " + ", ".join(_volume_cell(v) for v in est.volumes if isinstance(v, dict))))
    if est.model_set:
        print(fmt.clean(f"model set: {_model_set_cell(est.model_set)}"))
    if est.port_locks:
        print(fmt.clean(f"ports:     {_port_lock_cell(est.port_locks)}"))
    print(fmt.paint(est.note, "dim", color))
    if any(est.port_locks.values()):
        print(fmt.paint("Locked ports let in only workspace members signed in to the console and programs with an "
                        "access key (`meshive port-key-create`).", "dim", color))
    _print_warnings(est, color)


def _print_warnings(est: PodEstimate | PodUpdateEstimate, color: bool, file: Any = None) -> None:
    """The estimate's warnings that apply to this request, one line each."""
    for warning in getattr(est, "warnings", None) or []:
        print(fmt.paint(fmt.clean(f"warning: {warning.get('message', '')}"), "yellow", color), file=file)


def _model_set_cell(model_set: dict[str, Any]) -> str:
    """'SDXL basics (sdxl-basics): 3 files, 9.50 GiB, min VRAM ~12 GB' from the estimate's modelSet."""
    label = str(model_set.get("name") or model_set.get("slug") or "-")
    if model_set.get("slug") and model_set.get("name"):
        label += f" ({model_set['slug']})"
    parts = []
    if model_set.get("file_count") is not None:
        parts.append(f"{model_set['file_count']} files")
    if model_set.get("total_size_bytes") is not None:
        parts.append(fmt.bytes_human(model_set["total_size_bytes"]))
    if model_set.get("min_vram_gb") is not None:
        parts.append(f"min VRAM {_vram_gb(model_set['min_vram_gb'], model_set.get('min_vram_estimated'))}")
    return f"{label}: {', '.join(parts)}" if parts else label


def _vram_gb(value: Any, estimated: Any = None) -> str:
    """A minimum VRAM in GB, '~' in front when it is an estimate."""
    try:
        number = f"{float(value):g}"
    except (TypeError, ValueError):
        return "-"
    return f"{'~' if estimated else ''}{number} GB"


def _volume_cell(volume: dict[str, Any]) -> str:
    """An attached storage as 'pv→/mount'; a local volume created with the pod as 'name (new local, 20 GiB)→/mount'."""
    if volume.get("new"):
        extra = ", encrypted" if volume.get("encrypted") else ""
        size = f"{volume.get('size_gb')} GiB"
        if volume.get("size_mode") == "flexible":
            cap = volume.get("flexible_max_size_gb")
            size += f", flexible up to {cap} GiB" if cap else ", flexible"
        return f"{volume.get('name')} (new local, {size}{extra})→{volume.get('mount_path')}"
    if not volume.get("storage"):      # an edit's new local volume has no storage id yet
        return f"{volume.get('name') or '-'} (new local)→{volume.get('mount_path')}"
    return f"{volume.get('storage')}→{volume.get('mount_path')}"


def _print_action(action: ResourceAction, color: bool) -> None:
    pairs = [(action.resource, action.id), ("action", action.action)]
    if action.placement:       # pod-start: the placement used, which the server picks when none was given
        pairs.append(("placement", action.placement))
    _kv(pairs + [("accepted", fmt.yes_no(action.accepted)),
                 ("result", json.dumps(action.result) if action.result not in (None, "") else "-")])
    if action.placement and action.placement.lower().startswith("wait_"):
        print(fmt.paint("The pod waits until a node has room for it, then starts.", "dim", color))


def _previous_run_header(run: PreviousRun) -> str:
    """'--- previous run (ended 02:01:35Z, exit 1: The GPU ran out of memory.) ---'"""
    ended = []
    if run.ended_at is not None:
        at = run.ended_at if run.ended_at.tzinfo else run.ended_at.replace(tzinfo=timezone.utc)
        ended.append(f"ended {at.astimezone(timezone.utc).strftime('%H:%M:%SZ')}")
    if run.exit_code is not None:
        ended.append(f"exit {run.exit_code}")
    head = ", ".join(ended)
    summary = run.summary + {"empty": " It printed nothing.", "unreadable": " Its log couldn't be read."}.get(
        run.log_state or "", "")
    inside = f"{head}: {summary}" if head and summary else head or summary.strip()
    return f"--- previous run ({inside}) ---" if inside else "--- previous run ---"


def _print_logs(logs: Logs, color: bool) -> None:
    if logs.previous is not None:
        # The main container's last run that ended, before the current run's lines. Its lines are the program's own.
        print(fmt.paint(fmt.clean(_previous_run_header(logs.previous)), "dim", color))
        for item in logs.previous.lines:
            print(fmt.clean(item.line))
        if logs.lines:
            print(fmt.paint("--- current run ---", "dim", color))
    if not logs.lines:
        print(fmt.paint(logs.note or "No logs.", "dim", color))
        return
    for item in logs.lines:
        print(fmt.clean(item.line))
    footer = f"— {logs.count} line(s), source={logs.source}"
    if logs.truncated:
        footer += ", truncated"
    if logs.finished:
        footer += ", finished"
    print(fmt.paint(footer, "dim", color), file=sys.stderr)


# =============================================================================
# Workspaces
# =============================================================================

def _print_workspace_estimate(est: WorkspaceEstimate, color: bool) -> None:
    _kv([("estimate", fmt.paint(f"{fmt.money_hourly(est.price_per_hour)}/hr", "green", color)),
         ("name", est.name or "(generated when created)")])
    if est.note:
        print(fmt.paint(est.note, "dim", color))


def cmd_workspace_create(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # An empty workspace costs nothing (what runs in it is billed as usual) → no confirmation, like asset-import.
    if args.estimate:
        estimate = client.estimate_workspace(args.name)
        _emit_estimate(output, estimate, lambda: _print_workspace_estimate(estimate, color))
        return 0
    created = client.create_workspace(args.name)
    ready = None
    if args.wait:
        # On stderr first: if the wait fails, the workspace still exists and this is the only place its ID is printed.
        print(f"Workspace {created.workspace} accepted; waiting for it to be running.", file=sys.stderr)
        ready = client.wait_for_workspace(created.workspace, timeout=args.wait_timeout)

    def show() -> None:
        _kv([("accepted", "yes"), ("name", created.name), ("workspace id", created.workspace),
             ("transaction", str(created.transaction_id))] + ([("status", ready.status)] if ready else []))
        if ready:
            print(fmt.paint("Running: you can create pods, storage and tasks in it.", "dim", color))
        else:
            print(fmt.paint("Setting up in the background. Wait until `meshive workspaces` shows it as running before "
                            "you create anything in it.", "dim", color))

    _emit(output, created.raw, [created.workspace], show)
    return 0


def _print_workspace_update_estimate(est: WorkspaceUpdateEstimate) -> None:
    _kv([("workspace id", est.workspace), ("current name", est.current_name), ("new name", est.name)])


def cmd_workspace_update(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    estimate = client.estimate_workspace_update(args.workspace, name=args.name)
    if args.estimate:
        _emit(output, estimate.raw, [estimate.workspace], lambda: _print_workspace_update_estimate(estimate))
        return 0
    if output == "table":
        _print_workspace_update_estimate(estimate)
    question = f"Rename workspace '{estimate.current_name}' to '{estimate.name}'? Scripts that use the old name " \
               "will stop with an error, other members' too."
    if not _confirm(args, fmt.clean(question)):
        return 2
    updated = client.update_workspace(args.workspace, name=args.name)
    _emit(output, updated.raw, [updated.workspace], lambda: _kv([("workspace id", updated.workspace),
                                                                 ("name", updated.name)]))
    return 0


# Kinds that go away without the user doing anything. Any other kind, including one a newer server adds, needs clearing.
_CLEARS_BY_ITSELF = frozenset({"operations_in_progress", "task_outputs", "pending_payouts"})
_CLEARS_BY_ITSELF_HINT = (
    "Operations in progress clear on their own, usually within minutes, at most about 30 minutes. Task outputs clear "
    "on their own, about 30 minutes after the task ended or when its upload finishes; if they are still there after "
    "that, look at the task in the console or contact support. Pending payouts clear once the earnings are paid out, "
    "usually within a day; earnings on hold, or a failed payout, can take longer, so contact support. Deleting the "
    "workspace in the console before that loses them.")


def _blocker_lines(check: WorkspaceDeleteCheck) -> list[str]:
    return [fmt.clean(f"  {kind.replace('_', ' ')}: {count}") for kind, count in check.blockers.items()]


def _print_workspace_delete_check(check: WorkspaceDeleteCheck, color: bool) -> None:
    _kv([("workspace id", check.workspace), ("name", check.name), ("can delete", fmt.yes_no(bool(check.deletable)))])
    if not check.deletable:
        print(fmt.paint("Still in it:", "dim", color))
        print("\n".join(_blocker_lines(check)))


def _print_workspace_deleted(action: ResourceAction, color: bool) -> None:
    _print_action(action, color)
    print(fmt.paint("Deleting in the background. It leaves `meshive workspaces` within a moment; its name stays taken "
                    "for a while.", "dim", color))


def cmd_workspace_delete(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    check = client.check_workspace_delete(args.workspace)
    if args.check:
        _emit(output, check.raw, [check.workspace], lambda: _print_workspace_delete_check(check, color))
        return 0 if check.deletable else 1
    if not check.deletable:
        # Before any question: --yes can't get past this, and the server would refuse anyway.
        print(fmt.clean(f"Error: workspace '{check.name}' can't be deleted yet. Still in it:"), file=sys.stderr)
        print("\n".join(_blocker_lines(check)), file=sys.stderr)
        waits = check.blockers.keys() & _CLEARS_BY_ITSELF
        if waits:
            print(_CLEARS_BY_ITSELF_HINT, file=sys.stderr)
        if check.blockers.keys() - _CLEARS_BY_ITSELF:
            print(f"Clear {'the others' if waits else 'these'} first, or delete the workspace in the console, which "
                  "removes what's in it for good.", file=sys.stderr)
        return 1
    if not _confirm(args, fmt.clean(f"Delete workspace '{check.name}' ({check.workspace})? This can't be undone.")):
        return 2
    action = client.delete_workspace(args.workspace)
    _emit(output, action.raw, [action.id], lambda: _print_workspace_deleted(action, color))
    return 0


# =============================================================================
# Pods
# =============================================================================

def _pod_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    # --region is accepted but not passed on: the server ignores it (cmd_pod_create prints the deprecation note).
    ports = _parse_ports(args.port)
    template_ports = _apply_port_locks(ports, _parse_template_ports(args.template_port), args.lock_port,
                                       args.unlock_port)
    # Ports are created locked unless --no-lock is given; the argument is passed only then (the SDK's default locks).
    lock = {"lock_public_ports": False} if args.no_lock else {}
    cuda = {"min_cuda": args.min_cuda} if getattr(args, "min_cuda", None) else {}
    return dict(
        **lock, **cuda,
        gpu_model=args.gpu, gpu_count=args.gpu_count, gpu_vram_gb=args.vram,
        rental_type="spot" if args.spot else "demand", vcpu=args.vcpu, ram_gb=args.ram, cpu_line=args.cpu_line,
        volumes=_parse_volumes(args.volume), local_volumes=_parse_local_volumes(args.local_volume) or None,
        env=_parse_env(args.env), secret_keys=args.secret or [],
        ports=ports, template_ports=template_ports or None,
        command=args.overwrite_command, internet_premium=args.internet_premium,
        uptime_premium=args.uptime_premium, cpu_premium=args.cpu_premium,
        max_price_per_hour=args.max_price,
        input_assets=[_pod_input_asset(v) for v in args.pod_input_asset or []] or None,
        watched_folders=args.watch or None, model_set=args.model_set,
        watched_template_folders=_template_folder_settings(args.watch_off, args.watch_move) or None,
        hf_token_id=args.hf_token, **_new_pod_auto_stop(args),
    )


def _template_folder_settings(watch_off: list[str] | None, watch_move: list[str] | None) -> dict[str, Any]:
    """--watch-off PATH and --watch-move PATH=NEW_PATH → watched_template_folders."""
    settings: dict[str, Any] = {path: {"enabled": False} for path in watch_off or []}
    for value in watch_move or []:
        old, sep, new = value.partition("=")
        if not sep or not old.strip() or not new.strip():
            raise ValueError(f"--watch-move expects TEMPLATE_PATH=NEW_PATH, got {value!r}")
        settings.setdefault(old.strip(), {})["path"] = new.strip()
    return settings


def _pod_input_asset(value: str) -> Any:
    """ASSET_ID or ASSET_ID=/target/dir."""
    asset, sep, target = value.partition("=")
    return {"asset": asset.strip(), "target_dir": target.strip()} if sep and target.strip() else asset.strip()


def _key_access_problem(connection: SshConnection) -> str | None:
    """Why the pod can't be reached with the account's key right now, or None when it can."""
    access = connection.key_access
    if connection.handle is None:
        return "This pod can't be reached with an SSH key."
    if access is None or not access.enabled:
        return "SSH key access isn't available for this pod."
    if not access.node_ready:
        return "This pod's machine doesn't take SSH keys yet."
    if not access.user_key_count:
        return "Your account has no SSH key (add one with `meshive ssh-key add`)."
    return None


# Printed under a one-time command and password. On a machine this computer hasn't connected to, ssh asks about the host
# before it asks for the password.
_PASSWORD_HINT = ("One-time password — run the command, answer yes if ssh asks whether to trust the host, then paste the "
                  "password.")

# A pod in these states has no running container: neither the key nor a password can log in, so `meshive ssh` says
# what has to happen first instead of issuing a password.
_NO_LOGIN = {
    "stopped": "The pod is stopped, so no one can log in to it. Start it with `meshive pod-start {ws} {pod}`, then "
               "try again.",
    "waiting": "The pod is waiting for a machine, so no one can log in to it yet. Try again once `meshive pods {ws}` "
               "shows it running.",
}


def _no_login_reason(client: Meshive, args: argparse.Namespace) -> str | None:
    """Why no one can log in to the pod right now, or None. A failed read is None: the login steps that follow report
    a missing pod or an unreachable server themselves."""
    try:
        status = client.get_pod(args.pod_name, args.workspace).status
    except Exception:  # noqa: BLE001
        return None
    reason = _NO_LOGIN.get(status)
    return reason.format(ws=shlex.quote(args.workspace), pod=shlex.quote(args.pod_name)) if reason else None


def _refuse_changed_paths(words: list[str]) -> None:
    """Git Bash on Windows replaces paths such as /workspace before a command line gets here."""
    changed = ssh_cli.changed_by_git_bash(words)
    if changed:
        raise ValueError(f"Git Bash changed a path before it got here: {changed}. Put MSYS_NO_PATHCONV=1 in front of the "
                         "command; nothing was run.")


def _ssh_with_key(client: Meshive, args: argparse.Namespace) -> tuple[int | None, str | None]:
    """Connects with the account's key when the pod is ready for it: (ssh's exit code, None). Otherwise (None, why
    not). It never retries: repeated failed logins get this computer's address refused for a while."""
    try:
        connection = client.get_ssh_connection(args.pod_name, args.workspace)
    except NotFoundError as err:
        if err.title is None:   # a server without key access; a missing pod is reported by the password path too
            return None, "This server doesn't offer SSH key access yet."
        raise
    problem = _key_access_problem(connection)
    if problem:
        return None, problem
    try:
        target = ssh_cli.check(connection)
    except ValueError:
        return None, "The server sent connection details this version of meshive doesn't accept."
    ssh = ssh_cli.find_ssh()
    if ssh is None:
        return None, ssh_cli.NO_SSH
    trust = ssh_cli.trust_host_keys(connection, target, Path.home(), _credentials.config_dir())
    if trust.note:
        print(fmt.clean(f"Note: {trust.note}"), file=sys.stderr)
    if sys.stderr.isatty():
        print(fmt.clean(f"Connecting as {target.handle}@{target.host} with your SSH key. If the key is refused, "
                        "`meshive ssh-key list` shows the registered keys; `meshive ssh --password` gives a one-time "
                        "password instead."), file=sys.stderr)
    return ssh_cli.run(ssh_cli.ssh_argv(ssh, target, args.cmd, trust.options)), None


def _stdin_is_a_file() -> bool:
    """`< file`, as opposed to a terminal, a pipe or /dev/null, which programs often leave there."""
    try:
        return stat.S_ISREG(os.fstat(sys.stdin.fileno()).st_mode)
    except (AttributeError, OSError, ValueError):
        return False


def cmd_ssh(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """With a command, or on a terminal with table output: connects with the account's SSH key when the pod is ready
    for it, and exits with ssh's exit code. Otherwise (and with --password) prints the connect command and a one-time
    password — it does not run ssh with a password."""
    args.cmd = list(getattr(args, "cmd", None) or [])
    if args.password and args.cmd:
        print("Error: a command needs an SSH key; --password only prints a one-time password.", file=sys.stderr)
        return 2
    _refuse_changed_paths(args.cmd)
    if not args.cmd and not args.password and output == "table" and _stdin_is_a_file():
        raise ValueError("a script on standard input needs a command that reads it: `meshive ssh "
                         f"{shlex.quote(args.workspace)} {shlex.quote(args.pod_name)} -- bash -s < script.sh`. Nothing "
                         "was run.")
    reason = _no_login_reason(client, args)
    if reason:
        print(fmt.clean(f"Error: {reason}"), file=sys.stderr)
        return 1
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and output == "table"
    if not args.password and (args.cmd or interactive):
        code, problem = _ssh_with_key(client, args)
        if code is not None:
            return code
        if args.cmd:
            print(fmt.clean(f"Error: {problem} The command was not run."), file=sys.stderr)
            return 1
        print(fmt.clean(f"{problem} Using a one-time password."), file=sys.stderr)
    access = client.ssh_access(args.pod_name, args.workspace)

    def show() -> None:
        _kv([("command", access.command), ("password", access.password),
             ("expires", fmt.relative_time(access.expires_at) if access.expires_at else "-")])
        print(fmt.paint(_PASSWORD_HINT, "dim", color))

    _emit(output, access.raw, [access.command], show)
    return 0


_DEFAULT_PUBLIC_KEYS = ("id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub")


def _read_public_key(source: str | None) -> tuple[str, str]:
    """(the key's text, where it came from). `-` reads standard input; no source takes the first of
    ~/.ssh/id_ed25519.pub, id_ecdsa.pub and id_rsa.pub. A private key is refused before anything is sent."""
    if source == "-":
        text, origin = sys.stdin.read(), "standard input"
    else:
        if source is None:
            ssh_dir = Path.home() / ".ssh"
            path = next((ssh_dir / name for name in _DEFAULT_PUBLIC_KEYS if (ssh_dir / name).is_file()), None)
            if path is None:
                raise ValueError(f"no public key found in {ssh_dir} ({', '.join(_DEFAULT_PUBLIC_KEYS)}); pass the "
                                 "file, or make a key with `ssh-keygen -t ed25519`")
        else:
            path = Path(ssh_cli.local_path(source))
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as err:
            raise ValueError(f"can't read {path}: {err.strerror or err}") from None
        origin = str(path)
    if _write_body.looks_like_private_key(text):
        raise ValueError(f"{origin} holds a private key, which must never leave this computer; pass the public key "
                         "(the .pub file next to it) instead")
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    if len(lines) != 1:
        raise ValueError(f"{origin} must hold exactly one public key line (found {len(lines)})")
    return lines[0], origin


def cmd_ssh_key(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """list | add [FILE|-] | remove ID — the public keys on the account. A registered key opens a shell in every pod
    the account can open one in, so add and remove ask first."""
    if args.action == "list":
        if args.target is not None:
            raise ValueError("`ssh-key list` takes no argument")
        keys = client.list_ssh_keys()

        def show() -> None:
            if not keys:
                print("No SSH keys. Add one with `meshive ssh-key add` (it reads ~/.ssh/id_ed25519.pub).")
                return
            rows = [[str(k.id), k.name or "-", k.key_type or "-", k.fingerprint or "-",
                     fmt.utc_time(k.created_at) if k.created_at else "-"] for k in keys]
            fmt.render_table(["ID", "NAME", "TYPE", "FINGERPRINT", "ADDED"], rows, aligns=["r", "l", "l", "l", "l"],
                             enabled=color)

        _emit(output, [k.raw for k in keys], [str(k.id) for k in keys], show)
        return 0
    if args.action == "remove":
        if args.target is None:
            raise ValueError("`ssh-key remove` needs the key ID, as `meshive ssh-key list` shows it")
        if not _confirm(args, f"Remove SSH key {fmt.clean(args.target)}? New connections with it will be refused."):
            return 2
        result = client.delete_ssh_key(args.target)

        def show_removed() -> None:
            print(f"SSH key {result.id} removed. Open sessions stay open; new ones are refused within a few minutes.")

        _emit(output, result.raw, [result.id], show_removed)
        return 0
    key, origin = _read_public_key(args.target)
    shown = key if len(key) <= 48 else key[:48] + "…"
    print(fmt.clean(f"Adding the public key from {origin}: {shown}"), file=sys.stderr)
    if not _confirm(args, "Add this key? It opens a shell in every pod your account can open one in."):
        return 2
    added = client.add_ssh_key(key, args.name)

    def show_added() -> None:
        _kv([("id", str(added.id)), ("name", added.name or "-"), ("type", added.key_type or "-"),
             ("fingerprint", added.fingerprint or "-")])
        print(fmt.paint("Pods take the key within a few minutes. The account owner gets an email about it.", "dim",
                        color))

    _emit(output, added.raw, [str(added.id)], show_added)
    return 0


def cmd_ssh_config(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Writes the pod's Host blocks into ~/.ssh/meshive_config and makes ~/.ssh/config include that file."""
    connection = client.get_ssh_connection(args.pod_name, args.workspace)
    if connection.handle is None:
        print("Error: this pod can't be reached with an SSH key, so there is nothing to write.", file=sys.stderr)
        return 1
    try:
        target = ssh_cli.check(connection)
    except ValueError:
        print("Error: the server sent connection details this version of meshive doesn't accept; nothing was "
              "written.", file=sys.stderr)
        return 1
    try:
        plan = ssh_cli.plan_config(Path.home())
    except OSError as err:
        print(fmt.clean(f"Error: couldn't read {err.filename}: {err.strerror or err}."), file=sys.stderr)
        return 1
    add_include = plan.needs_include and not plan.config_is_link
    if add_include and plan.config_path.exists():
        print(f"{plan.config_path} gets one line at the top: `{ssh_cli.INCLUDE_LINE}`. Nothing else in it changes.",
              file=sys.stderr)
        if not _confirm(args, f"Add the line to {plan.config_path}?"):
            return 2
    proxy = ssh_cli.proxy_ssh(found=ssh_cli.find_ssh())
    trust = ssh_cli.trust_host_keys(connection, target, Path.home(), _credentials.config_dir())
    try:
        alias = ssh_cli.write_config(plan, target, proxy, add_include=add_include, known_hosts=trust.file_value)
    except OSError as err:
        print(fmt.clean(f"Error: couldn't write the SSH config files in {plan.ssh_dir}: {err.strerror or err}."),
              file=sys.stderr)
        return 1
    except ValueError as err:
        print(fmt.clean(f"Error: {err}. The SSH config files were not changed."), file=sys.stderr)
        return 1
    raw = {**connection.raw, "hostAlias": alias, "configFile": str(plan.managed_path)}
    if trust.path is not None:
        raw["knownHostsFile"] = str(trust.path)

    def show() -> None:
        rows = [("host", alias), ("vs code host", f"{alias}-vscode"), ("address", target.host),
                ("file", str(plan.managed_path))]
        if trust.path is not None:
            rows.append(("host keys", str(trust.path)))
        _kv(rows)
        if trust.note:
            print(fmt.clean(f"Note: {trust.note}"))
        if plan.needs_include and plan.config_is_link:
            print(f"{plan.config_path} is a symbolic link, so it was left alone. Add `{ssh_cli.INCLUDE_LINE}` at its "
                  "top yourself.")
        print(fmt.paint(f"Connect with `ssh {alias}`; in VS Code, Remote-SSH: Connect to Host… {alias}-vscode. Run "
                        "this again if the pod moves to another machine.", "dim", color))
        problem = _no_login_reason(client, args) or _key_access_problem(connection)
        if problem:
            print(fmt.clean(f"Note: {problem}"))
        elif connection.tools is False:
            print("Note: this pod was started before scp, sftp and VS Code were supported. Restart it once to use "
                  f"{alias}-vscode.")

    _emit(output, raw, [alias], show)
    return 0


_GLOB = re.compile(r"[*?]")


def _cp_locations(paths: list[str]) -> tuple[list[str], list[ssh_cli.PodPath], bool]:
    """(local paths, pod paths, whether it uploads) for `meshive cp SOURCE... DESTINATION`. One side is this computer
    and the other is one pod: uploading, every source is local; downloading, every source is on the same pod."""
    if len(paths) < 2:
        raise ValueError("`cp` needs a source and a destination: meshive cp [-r] SOURCE... DESTINATION")
    parsed = [(path, ssh_cli.parse_location(path)) for path in paths]
    *sources, (dest_text, dest) = parsed
    if dest is not None:
        if any(pod is not None for _, pod in sources):
            raise ValueError("copying from one pod to another isn't supported; copy to this computer first (a local "
                             "path with a `:` is written ./name)")
        return [text for text, _ in sources], [dest], True
    pods = [pod for _, pod in sources]
    if any(pod is None for pod in pods):
        raise ValueError("one side must be a pod, written POD:PATH or WORKSPACE/POD:PATH (a local path with a `:` "
                         "is written ./name)")
    if len({(pod.workspace, pod.pod) for pod in pods}) > 1:
        raise ValueError("every source must be on the same pod")
    return [dest_text], pods, False


def _cp_local_problem(sources: list[str], recursive: bool) -> str | None:
    """A local source that scp would refuse, said before anything is read from the server. Paths with wildcards are
    left to scp."""
    for source in sources:
        if _GLOB.search(source):
            continue
        path = Path(source)
        if not path.exists():
            return f"{source}: no such file or folder."
        if path.is_dir() and not recursive:
            return f"{source} is a folder. Add -r to copy it with everything in it."
    return None


def cmd_cp(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Copies files between this computer and a pod with scp (sftp when this computer's scp is older than OpenSSH 8.7)
    over the account's SSH key, and exits with its exit code. It never asks for or issues a password."""
    _refuse_changed_paths([path for path in args.paths if ";" in path])      # ws/pod:/x came as `ws\\pod;C:\\...\\x`
    local, pods, upload = _cp_locations(args.paths)
    local = [ssh_cli.local_path(path) for path in local]
    if upload:
        problem = _cp_local_problem(local, args.recursive)
        if problem:
            print(fmt.clean(f"Error: {problem} Nothing was copied."), file=sys.stderr)
            return 1
    pod = pods[0]
    workspace = client._workspace_or_default(pod.workspace)
    where = argparse.Namespace(pod_name=pod.pod, workspace=workspace)
    reason = _no_login_reason(client, where)
    if reason:
        print(fmt.clean(f"Error: {reason}"), file=sys.stderr)
        return 1
    try:
        connection = client.get_ssh_connection(pod.pod, workspace)
    except NotFoundError as err:
        if err.title is None:
            print("Error: this server doesn't offer SSH key access yet, which `meshive cp` needs.", file=sys.stderr)
            return 1
        raise
    problem = _key_access_problem(connection)
    if problem:
        if connection.key_access is not None and connection.key_access.enabled and not connection.key_access.node_ready:
            problem += " Try again in a few minutes."
        print(fmt.clean(f"Error: {problem} `meshive cp` copies with your SSH key; nothing was copied."),
              file=sys.stderr)
        return 1
    if connection.tools is False:
        print(fmt.clean("Error: this pod was started before scp and sftp were supported. Restart it once "
                        f"(`meshive pod-restart {shlex.quote(workspace)} {shlex.quote(pod.pod)}`), then try again."),
              file=sys.stderr)
        return 1
    try:
        target = ssh_cli.check(connection)
    except ValueError:
        print("Error: the server sent connection details this version of meshive doesn't accept; nothing was copied.",
              file=sys.stderr)
        return 1
    scp = ssh_cli.find_program("scp")
    if scp is None:
        print(ssh_cli.NO_SCP, file=sys.stderr)
        return 1
    method = ssh_cli.copy_method(ssh_cli.openssh_version(ssh_cli.sibling(scp, "ssh")))
    remote = [p.path for p in pods]
    batch = None
    sftp = None
    if method == "sftp":
        sftp = ssh_cli.find_program("sftp")
        if sftp is None:
            print(ssh_cli.NO_SCP, file=sys.stderr)
            return 1
        batch = ssh_cli.sftp_batch(local, remote, upload=upload, recursive=args.recursive,
                                   progress=sys.stdout.isatty() and not args.dry_run)
    # Also with --dry-run: the printed command names the file, and works as printed.
    trust = ssh_cli.trust_host_keys(connection, target, Path.home(), _credentials.config_dir())
    if trust.note:
        print(fmt.clean(f"Note: {trust.note}"), file=sys.stderr)
    options = ssh_cli.typed_options(trust, Path.home()) if args.dry_run else trust.options
    if sftp is not None:
        argv = ssh_cli.sftp_argv(sftp, target, options)
    else:
        argv = ssh_cli.scp_argv(scp, target, local, remote, upload=upload, recursive=args.recursive, method=method,
                                options=options)
    if args.dry_run:
        print(ssh_cli.shown(argv) if batch is None else ssh_cli.shown_with_input(argv, batch))
        return 0
    if sys.stderr.isatty():
        links = "; links inside folders are skipped" if args.recursive else ""
        note = f" with sftp (this computer's scp is older than OpenSSH 8.7{links})" if method == "sftp" else ""
        print(fmt.clean(f"Copying as {target.handle}@{target.host} with your SSH key{note}."), file=sys.stderr)
    if batch is not None:
        return ssh_cli.run_with_input(argv, batch)
    return ssh_cli.run(argv, sources=local if upload else ())


def cmd_pod_watch(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Show or change watched folders — read the current settings, edit them, then replace everything at that version (409 if changed elsewhere)."""
    current = client.get_watched_folders(args.pod_name, args.workspace)
    changing = args.add or args.remove or args.on or args.off
    stays = None
    if changing:
        if current.folders is None or current.revision is None:
            print(f"Error: this pod's watched folders can't be changed now ({current.editable_reason or 'unknown'}).",
                  file=sys.stderr)
            return 1
        if current.editable_reason == "no_sidecar" and (args.add or args.on):
            hint = (f"run `meshive pod-update {fmt.arg(args.workspace)} {fmt.arg(args.pod_name)} --enable-folder-saving` first "
                    "(the pod restarts once)" if current.can_enable_saving
                    else "attach storage with `meshive pod-update --volume` or `--local-volume` first")
            print(f"Error: this pod has no uploader to watch folders — {hint}.", file=sys.stderr)
            return 1
        template = {f.path: {"enabled": f.enabled, "include": f.include_override}
                    for f in current.folders if f.origin == "template"}
        user = [{"path": f.path, "include": f.include_override, "enabled": f.enabled}
                for f in current.folders if f.origin == "user"]
        for path in args.on or []:
            _toggle(template, user, path, True)
        for path in args.off or []:
            _toggle(template, user, path, False)
        user = [u for u in user if u["path"] not in set(args.remove or [])]
        for path in args.add or []:
            user.append({"path": path, "include": args.include or None, "include_existing": args.existing})
        cost = saved_folders_note(current, (args.add or []) + [u["path"] for u in user if u["path"] in (args.on or [])])
        if cost:                   # also with --yes, which skips the question
            print(fmt.clean(cost), file=sys.stderr)
        if (args.add or args.on) and not _confirm(args, f"Watch more folders on {args.pod_name}? "
                                                        "New files there are uploaded as assets (managed storage is billed)."):
            return 2
        stays = fmt.clean(removed_folders_note(current, args.remove or []))
        current = client.set_watched_folders(args.pod_name, args.workspace, expected_version=current.revision,
                                             template=template, user=user)

    def show() -> None:
        if current.folders is None:
            print(f"Watched folders can't be read now ({current.editable_reason or 'unknown'}).")
            return
        if not current.folders:
            print("No watched folders.")
        else:
            fmt.render_table(
                ["FOLDER", "FROM", "STATE", "FILES"],
                [[f.path, f.origin, _folder_state(f),
                  ", ".join(f.include_override if f.include_override is not None else f.include) or "all"]
                 for f in current.folders], enabled=color)
            for f in current.folders:
                for problem in (f.problems or []) if f.enabled else []:
                    print(fmt.paint(fmt.clean(f"{f.path}: {problem['message'] or problem['code']}"), "yellow", color))
        if current.paused:
            print(fmt.paint(fmt.clean(_UPLOADS_PAUSED.get(current.paused) or f"Uploads are paused ({current.paused})."),
                            "yellow", color))
        if current.last_error:
            # The uploader's own line: untrusted text.
            print(fmt.paint(fmt.clean(f"The uploader reported an error: {current.last_error}"), "dim", color))
        if current.cleared_on_stop:
            print(fmt.paint(fmt.clean(f"Stopping the pod now empties {', '.join(current.cleared_on_stop)}; files already "
                                      "saved stay in Assets."), "yellow", color))
        if current.restart_hint:
            print(fmt.paint("Restart the pod to apply the change.", "yellow", color))
        elif not current.editable and current.editable_reason:
            print(fmt.paint(f"Can't be changed now: {current.editable_reason.replace('_', ' ')}.", "dim", color))

    _emit(output, current.raw, [f.path for f in current.folders or []], show)
    if stays:
        print(stays, file=None if output == "table" else sys.stderr)
    return 0


_UPLOADS_PAUSED = {
    "credit_blocked": "Uploads are paused until the unpaid storage balance is settled. New files wait in the pod.",
    "storage_cap": "Uploads are paused: the workspace reached its asset storage limit. New files wait in the pod.",
}
_FOLDER_STATES = {"deferred": "catching up", "unavailable": "on, unavailable", "rejected": "on, skipped"}


def _folder_state(f: WatchedFolder) -> str:
    """The STATE cell: on or off, and what the uploader last said about a folder that is on."""
    if f.blocked_reason:
        return _blocked_label(f.blocked_reason)
    if not f.enabled:
        return "off"
    counts = [f"{count} {word}" for count, word in ((f.pending, "waiting"), (f.failed, "failed")) if count]
    return ", ".join([_FOLDER_STATES.get(f.status or "", "on"), *counts])


def _blocked_label(reason: str) -> str:
    """A watched folder that is never watched, by the server's reason."""
    return "blocked (your volume)" if reason == "nested_volume" else "blocked (network storage)"


def _toggle(template: dict[str, Any], user: list[dict[str, Any]], path: str, enabled: bool) -> None:
    if path in template:
        template[path]["enabled"] = enabled
        return
    for folder in user:
        if folder["path"] == path:
            folder["enabled"] = enabled
            return
    raise ValueError(f"{path} is not a watched folder of this pod (use --add for a new one)")


_REMOVALS = {"live": "while it runs", "restart": "with a restart (--restart)", "next_start": "at the next start"}


def cmd_pod_assets(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """List a pod's input assets, or remove and add some. Everything asked for in one run is one change."""
    if (args.role or args.restart) and not (args.add or args.remove):
        raise ValueError("--role goes with --add, and --restart with --add or --remove")
    if args.role and not args.add:
        raise ValueError("--role goes with --add")
    current = client.get_pod_assets(args.pod_name, args.workspace)
    if not (args.add or args.remove):
        _emit(output, current.raw, [str(row.connection_id) for row in current.inputs],
              lambda: _print_pod_assets(current, color))
        return 0

    leaving = list({row.connection_id: row for row in (_pod_asset_row(current, given)
                                                       for given in args.remove or [])}.values())
    adding = [_pod_asset_to_add(current, given, args.role) for given in args.add or []]
    needs_restart = [row for row in leaving if row.removal == "restart"]
    if needs_restart and not args.restart:
        print(fmt.clean(f"Error: {_names(needs_restart)} can't be removed while the pod runs. Add --restart to restart "
                        "the pod once for this change, or stop the pod first."), file=sys.stderr)
        return 1
    what = " and ".join(part for part in (
        f"remove {_names(leaving)}" if leaving else "",
        f"add {', '.join(item['asset'] for item in adding)}" if adding else "") if part)
    used = [row for row in leaving if row.start_command_uses]
    if used:
        print(fmt.clean(f"Warning: the pod's start command names the folder of {_names(used)}; without it the pod may not start."),
              file=sys.stderr)
    question = f"{what[0].upper()}{what[1:]} on {args.pod_name}?"
    if args.restart:
        question += " A running pod restarts once."
    if adding:
        question += " The input volume may grow to fit and is billed by size."
    if not _confirm(args, fmt.clean(question)):
        return 2

    if adding and not leaving and len(adding) == 1 and not args.restart:
        added = client.add_pod_asset(args.pod_name, args.workspace, adding[0]["asset"], role=adding[0]["role"],
                                     target_dir=adding[0].get("target_dir"))
        raw, ids = added.raw, [added.connection_id]
        mode, transaction = ("next_start" if added.scheduled else "live"), None
    elif leaving and not adding and len(leaving) == 1:
        removed = client.remove_pod_asset(args.pod_name, args.workspace, leaving[0].connection_id,
                                          restart=args.restart)
        raw, ids = removed.raw, [removed.connection_id]
        mode, transaction = leaving[0].removal or "live", removed.transaction_id
    else:
        changed = client.change_pod_assets(args.pod_name, args.workspace, remove=[row.connection_id for row in leaving],
                                           add=adding, restart=args.restart)
        raw, ids = changed.raw, [item.connection_id for item in (*changed.removed, *changed.added)]
        mode, transaction = changed.mode, changed.transaction_id

    def show() -> None:
        if transaction is not None:
            print(f"Accepted: the pod restarts to make the change (transaction {transaction}).")
        elif mode == "next_start":
            print("Accepted: the change is made when the pod starts.")
        elif all(row.status == "failed" for row in leaving) and not adding:
            print("Cleared.")
        else:
            print("Accepted: the change is made while the pod runs.")
        print(fmt.paint(f"Follow it with `meshive pod-assets {fmt.arg(args.workspace)} {fmt.arg(args.pod_name)}`.",
                        "dim", color))

    _emit(output, raw, [str(value) for value in ids], show)
    return 0


def _names(rows: list[PodInputAsset]) -> str:
    return ", ".join(row.name or row.asset_id for row in rows)


def _removal_cell(row: PodInputAsset) -> str:
    if row.status == "failed":
        return "yes (clears the row)"
    if row.status == "pending" and row.origin == "injection" and row.reference_mode == "external":
        return "yes (stops the download)"
    return _REMOVALS.get(row.removal or "", "-")


def _pod_asset_row(current: PodAssets, given: str) -> PodInputAsset:
    """The input asset `--remove` names: its ID in the list, or the asset's name or ID when only one row has it."""
    rows = [row for row in current.inputs if str(row.connection_id) == given]
    rows = rows or [row for row in current.inputs if given in (row.asset_id, row.name)]
    if not rows:
        raise ValueError(f"the pod has no input asset {given!r}; list them by leaving out --remove")
    if len(rows) > 1:
        ids = ", ".join(str(row.connection_id) for row in rows)
        raise ValueError(f"{given!r} is placed {len(rows)} times in the pod; pass one of the IDs {ids}")
    return rows[0]


def _pod_asset_to_add(current: PodAssets, given: str, role: str | None) -> dict[str, Any]:
    """`--add ASSET[=DIR]` as an input_assets item. Without --role, the slot DIR is in, else the pod's only slot."""
    item = _pod_input_asset(given)
    item = {"asset": item} if isinstance(item, str) else item
    if role is None:
        slot = current.slot_for(target_dir=item.get("target_dir"))
        if slot is None:
            roles = ", ".join(f"{s.role} ({s.path})" for s in current.input_slots)
            raise ValueError(f"pass --role with one of the pod's input folders: {roles}" if roles else
                             "this pod's template has no input folder that takes assets")
        role = slot.role
    return {**item, "role": role}


def _print_pod_assets(current: PodAssets, color: bool) -> None:
    if current.inputs:
        fmt.render_table(
            ["ID", "ASSET", "ROLE", "FOLDER", "SIZE", "STATUS", "CAN BE REMOVED"],
            [[str(row.connection_id), row.name or row.asset_id, row.role or "-", row.target_dir or "-",
              fmt.bytes_human(row.size_bytes), "active, files missing" if row.files_missing else row.status,
              _removal_cell(row)]
             for row in current.inputs], enabled=color)
        for row in current.inputs:
            # failure_reason is the source's own text.
            reason = (row.failure_reason or "").rstrip(". ") if row.status == "failed" else ""
            why = " ".join(filter(None, (f"{reason}." if reason else None, row.failure_help)))
            if why:
                print(fmt.paint(fmt.clean(f"{row.name or row.asset_id}: {why}"), "yellow", color))
    else:
        print("No input assets.")
    if current.input_slots:
        print(fmt.paint(fmt.clean("Takes assets as: " + ", ".join(f"{s.role} ({s.path})" for s in current.input_slots)),
                        "dim", color))


_MODEL_SET_ERRORS = ("Model Set Not For Template", "Model Set Unavailable")
# A gated model set (Hugging Face license) refused at create: the token is missing, its account hasn't accepted the
# license (or isn't approved yet), or the token itself was rejected.
_HF_TOKEN_ERRORS = ("Hugging Face token required", "License not accepted", "Access not approved",
                    "Hugging Face token rejected", "Token Not Found", "Model Set Needs a Token")


def _error_detail(err: MeshiveAPIError) -> dict[str, Any]:
    detail = err.raw.get("detail") if isinstance(err.raw, dict) else None
    return detail if isinstance(detail, dict) else {}


def _explain_model_set_error(err: MeshiveAPIError, args: argparse.Namespace) -> bool:
    """A refused model set: the server's error plus what it names — the sets the template offers, or the files that
    couldn't be fetched. False for other errors."""
    if err.title in _HF_TOKEN_ERRORS:
        print(fmt.clean(f"Error: {err}"), file=sys.stderr)
        print(f"Accept the model's license on Hugging Face with the account the token belongs to, then pass "
              f"`--hf-token ID` (see `meshive hf-tokens {args.workspace}`).", file=sys.stderr)
        return True
    if err.title not in _MODEL_SET_ERRORS:
        return False
    detail = _error_detail(err)
    print(fmt.clean(f"Error: {err}"), file=sys.stderr)
    if err.title == "Model Set Not For Template":
        slugs = [str(a.get("slug") if isinstance(a, dict) else a) for a in detail.get("available") or [] if a]
        if slugs:
            print(fmt.clean(f"This template's model sets: {', '.join(slugs)}."), file=sys.stderr)
        print(f"See `meshive model-sets {args.workspace} --template {args.template}`.", file=sys.stderr)
    else:
        for item in detail.get("failed") or []:
            if isinstance(item, dict):
                print(fmt.clean(f"  {item.get('name') or item.get('slug') or '?'}: {item.get('error') or 'failed'}"),
                      file=sys.stderr)
        print("The pod was not created. Files already fetched stay in the workspace and are reused next time.",
              file=sys.stderr)
    return True


def cmd_pod_create(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    try:
        return _pod_create(client, args, output, color)
    except EndpointLockUnavailableError as err:
        return _lock_unavailable(err, "created", "Re-run with --no-lock to create the pod with its public ports open "
                                                 "to anyone with the URL (or --unlock-port PORT for one port).")
    except MeshiveAPIError as err:
        if not _explain_model_set_error(err, args):
            raise
        return 1


def _pod_create(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    kwargs = _pod_kwargs(args)
    _deprecated_flag("--region", args.region, "pods are placed without a region")
    estimate = client.estimate_pod(args.name, args.template, workspace=args.workspace, **kwargs)
    auto_stop = _auto_stop_request(kwargs)

    def show_estimate() -> None:
        _print_pod_estimate(estimate, color)
        if auto_stop:
            print(fmt.clean(auto_stop))

    if args.estimate:
        _emit_estimate(output, estimate, show_estimate)
        return 0
    if output == "table":      # show the estimate before asking — not mixed into json/name output
        show_estimate()
    else:
        _print_warnings(estimate, color, sys.stderr)
    _warn_open_ports([port for port, locked in estimate.port_locks.items() if not locked])
    if not _confirm(args, f"Create pod '{args.name}' at {fmt.money_hourly(estimate.price_per_hour)}/hr?"):
        return 2
    fetches_set = bool(args.model_set or args.hf_token is not None)
    if fetches_set:
        print("Checking and linking the model set's files first; this can take several minutes. They are downloaded when "
              "the pod starts, and the pod is billed while they download.", file=sys.stderr)
    try:
        created = client.create_pod(args.name, args.template, workspace=args.workspace, **kwargs)
    except httpx.TimeoutException:
        if not fetches_set:
            raise
        # The SDK doesn't resend this create after a timeout: the server may still be fetching files for it.
        waited = max(args.timeout, LONG_RUNNING_READ_TIMEOUT)
        print(fmt.clean(f"Error: no answer within {waited:g}s while the server fetched the model set's files. The pod "
                        f"may still be created: check `meshive pods {args.workspace}` and "
                        f"`meshive transactions {args.workspace}` before trying again."), file=sys.stderr)
        return 1
    pod_name, timed_out, failed, not_locked = None, None, None, None
    if args.wait:
        try:
            # With the transaction id a failed creation ends the wait at once, with the server's reason. An id that
            # isn't a number can't be looked up, so the wait then watches the pod only (rather than failing after the create).
            txn = created.transaction_id if str(created.transaction_id).isdigit() else None
            # port_locks: the new pod's ports are checked against the locks that were asked for.
            pod_name = client.wait_for_new_pod(args.name, args.workspace, until=args.wait, timeout=args.wait_timeout,
                                               transaction_id=txn, port_locks=created.port_locks,
                                               pod_name=created.pod_name).pod_name
        except WaitTimeoutError as exc:
            timed_out = exc
        except PodCreationFailedError as exc:
            failed = exc
        except PortNotLockedError as exc:
            pod_name, not_locked = exc.pod_name, exc
    pairs = [("accepted", fmt.yes_no(created.accepted)), ("name", created.name),
             ("pod", pod_name or ("(not created)" if failed
                                  else created.pod_name or "(assigned shortly — see `meshive pods`)")),
             ("transaction", str(created.transaction_id))]
    if created.port_locks:
        pairs.append(("ports", _port_lock_cell(created.port_locks)))
    _emit(output, created.raw, [pod_name or str(created.transaction_id)], lambda: _kv(pairs))
    if not_locked:
        # The pod is up, but a port that should be locked is open: automation must not read this as success.
        ports = ", ".join(str(port) for port in not_locked.ports)
        print(fmt.clean(f"Error: port {ports} of pod {pod_name} is exposed without the lock that was asked for: "
                        f"anyone with the URL gets through. Lock it with `meshive port-lock {args.workspace} "
                        f"{pod_name} PORT`, or delete the pod."), file=sys.stderr)
        return 1
    if failed:
        print(fmt.clean(f"Error: {str(failed).rstrip('.')}. "
                        f"See `meshive transaction {args.workspace} {created.transaction_id}`."),
              file=sys.stderr)
        return 1
    if timed_out:
        # Accepted, but the pod didn't show up or get ready in time — automation must not mistake this for `--wait running` success.
        print(fmt.clean(f"Error: {timed_out} The create was accepted (transaction {created.transaction_id}); "
                        f"check `meshive pods {args.workspace}`."), file=sys.stderr)
        return 1
    return 0


# Placements that may start the pod on another node, which deletes the disks Meshive made for it: its scratch disks
# and its template's folders (outputs, inputs, models...).
_MOVING_PLACEMENTS = ("any_node", "wait_any_node")
_MOVING = "Moving this pod deletes"
_IF_SERVER_MOVES = "If the server moves this pod, it deletes"
_IF_MOVED = "If this pod moves to another machine, it deletes"


def _move_warning(scratch: Any, folders: list[str] | None = None, *, lead: str = _MOVING, unlisted: bool = False,
                  pod: Pod | None = None) -> str:
    """What a move to another node deletes, naming every path: the scratch disks at `scratch` (a pod's scratch_disks,
    or the 409's scratchDiskPaths) and the disks at `folders`. A scratch disk is named without a path when `unlisted`
    (the pod has one, but the server doesn't say where) or when there is no path at all. With `pod`, what else to know
    before this pod leaves its machine follows: its local storage, stopped uploads, and how to take the disks along."""
    names = [str(p.get("path") if isinstance(p, dict) else p) for p in scratch or []]
    said = [f"{lead} its scratch disk and its files."] if unlisted or not (names or folders) else []
    if names and not folders and lead == _MOVING:
        said.append(f"{lead} its scratch disk at {', '.join(names)} and its files.")
    elif names or folders:
        *first, last = dict.fromkeys([*names, *(folders or [])])
        said.append(f"{'It also deletes' if said else lead} the files at "
                    f"{', '.join(first)}{' and ' if first else ''}{last}.")
    return fmt.clean(" ".join(said + (pod_move_notes(pod) if pod is not None else [])))


def _start_move_warning(pod: Pod, lead: str) -> str | None:
    """What starting the pod on another node deletes. None when the pod has nothing to lose."""
    at_risk = pod.has_unpreserved_workspace is not False
    if not (at_risk or pod.folder_disks):
        return None
    return _move_warning(pod.scratch_disks, pod.folder_disks, lead=lead, unlisted=at_risk and not pod.scratch_disks,
                         pod=pod)


def _update_move_warning(pod: Pod, est: PodUpdateEstimate) -> str | None:
    """What a move that applies a change deletes, leaving out a scratch disk the estimate says the change itself
    deletes. None when that is nothing, and for a stopped or waiting pod: its change is only saved."""
    if pod.status in ("stopped", "waiting"):
        return None
    deleted = [str(w.get("message")) for w in est.warnings if w.get("code") == "deletes_scratch_disk"]
    scratch = []
    for path in (str(d.get("path")) for d in pod.scratch_disks or []):
        shown = path if len(path) <= 28 else "…" + path[-27:]           # as the server's warnings write a long path
        if f"Deletes the scratch disk at {shown} and its files." not in deleted:
            scratch.append(path)
    # An older server: the flag, no paths.
    unlisted = pod.scratch_disks is None and bool(pod.has_unpreserved_workspace) and not deleted
    if not (scratch or pod.folder_disks or unlisted):
        return None
    return _move_warning(scratch, pod.folder_disks, lead=_IF_MOVED, unlisted=unlisted)


def _consent_warning(err: MeshiveAPIError, client: Meshive | None, args: argparse.Namespace | None) -> str:
    """What the move deletes, for a 409 that lists scratch and folder disks together: the pod is read to tell whether
    they are all scratch disks and whether it has local storage. When it can't be read, they are just files."""
    paths = _consent_paths(err)
    if client is None or args is None:
        return _move_warning(None, paths)
    try:
        pod = client.get_pod(args.pod_name, args.workspace)
    except MeshiveAPIError:
        return _move_warning(None, paths)
    scratch, folders = (None, paths) if pod.folder_disks else (paths, None)
    return _move_warning(scratch, folders, pod=pod)


def _migration_notes(client: Meshive | None, args: argparse.Namespace | None) -> list[str]:
    """What a move would cost this pod, for a 'Node Migration Required' refusal (whose 409 says nothing about it):
    the scratch and folder disks only when the pod has any, the local-storage sentence only when it has local storage.
    Nothing when the pod can't be read."""
    if client is None or args is None:
        return []
    try:
        pod = client.get_pod(args.pod_name, args.workspace)
    except MeshiveAPIError:
        return []
    unlisted = pod.scratch_disks is None and bool(pod.has_unpreserved_workspace)     # older server: the flag, no paths
    if pod.scratch_disks or pod.folder_disks or unlisted:
        return [_move_warning(pod.scratch_disks, pod.folder_disks, unlisted=unlisted, pod=pod)]
    return [fmt.clean(note) for note in pod_move_notes(pod)]


def _consent_paths(err: MeshiveAPIError) -> list[str]:
    paths = _error_detail(err).get("scratchDiskPaths")
    return [str(p) for p in paths] if isinstance(paths, list) else []
_CONSENT_REQUIRED = "Data Loss Consent Required"    # the server's 409 title for a move without consent


def _start_placement(args: argparse.Namespace) -> str | None:
    """--placement as given (the server decides which exist), any_node for --any-node, or "" when neither is given
    (the server then picks what the console would). None after a usage error."""
    placement = (args.placement or "").strip()
    if args.any_node and placement and placement.lower() != "any_node":
        print("Error: --any-node is short for --placement any_node; pass one or the other.", file=sys.stderr)
        return None
    return placement or ("any_node" if args.any_node else "")


def _start_refused_for_consent(err: ConflictError, given: str, client: Meshive, args: argparse.Namespace) -> int:
    """The server refused a start that may move the pod because the move deletes files. Without
    --placement the CLI couldn't know in advance, so name the placement the server chose and how to consent to it."""
    detail = err.raw.get("detail") if isinstance(err.raw, dict) else None
    chosen = str((detail.get("placement") if isinstance(detail, dict) else None) or given or "PLACEMENT")
    print(_consent_warning(err, client, args), file=sys.stderr)
    if given:
        print("Error: separate data-loss consent is required: --allow-data-loss (in addition to --yes).", file=sys.stderr)
    else:
        print(fmt.clean(f"Error: the server would start this pod with placement {chosen}, which may move it to another "
                        f"node. To consent, re-run with --placement {chosen} --allow-data-loss (in addition to --yes)."),
              file=sys.stderr)
    return 2


def _deletion_notes(client: Meshive, args: argparse.Namespace) -> list[str]:
    """What deleting the pod loses, for the question. Nothing when the pod can't be read: the delete may still work."""
    try:
        pod = client.get_pod(args.pod_name, args.workspace)
    except MeshiveAPIError:
        return []
    watched = None
    if pod.status == "running":
        try:
            watched = client.get_watched_folders(args.pod_name, args.workspace)
        except MeshiveAPIError:
            pass                    # an older server; only the count of files still uploading is missing
    return pod_deletion_notes(pod, watched, delete_local_storages=args.delete_local_storage or [])


def _print_stop_notes(client: Meshive, args: argparse.Namespace, restart: bool, color: bool) -> None:
    """Under the result of pod-stop and pod-restart, which don't ask first."""
    try:
        pod = client.get_pod(args.pod_name, args.workspace)
    except MeshiveAPIError:
        return
    for note in pod_stop_notes(pod, restart=restart):
        print(fmt.paint(fmt.clean(note), "yellow", color))


def _pod_action(method: str, needs_confirm: bool, question: str):
    def handler(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
        placement = _start_placement(args) if method == "start_pod" else ""
        if placement is None:
            return 2
        moving = placement.lower() in _MOVING_PLACEMENTS
        consented = method == "start_pod" and bool(args.allow_data_loss)
        if consented and (moving or not placement):
            # The consent keeps the server from naming what a move deletes, so say it here, before the only question.
            try:
                warning = _start_move_warning(client.get_pod(args.pod_name, args.workspace),
                                              _MOVING if moving else _IF_SERVER_MOVES)
            except MeshiveAPIError:
                if moving:
                    raise
                # The server may still start a pod it can't show, on its own machine; say it without the paths.
                warning = f"{_IF_SERVER_MOVES} the files on the disks Meshive made for it (scratch disk, template folders)."
            if warning:
                print(warning, file=sys.stderr)
        if method == "delete_pod" and not args.yes and sys.stdin.isatty():
            for note in _deletion_notes(client, args):
                print(fmt.clean(note), file=sys.stderr)
        if needs_confirm and not _confirm(args, question.format(pod=args.pod_name)):
            return 2
        extra: dict[str, Any] = {}
        if method == "start_pod":
            if placement:          # otherwise no placement is sent and the server picks what the console would
                extra["placement"] = placement
            extra["allow_data_loss"] = consented
            if moving and not consented:
                current = client.get_pod(args.pod_name, args.workspace)
                warning = _start_move_warning(current, _MOVING)
                if warning:
                    print(warning, file=sys.stderr)
                    if not sys.stdin.isatty():
                        print("Error: separate data-loss consent is required: --allow-data-loss (in addition to --yes).",
                              file=sys.stderr)
                        return 2
                    lost = "these files" if current.folder_disks else "the scratch disk"
                    if not _confirm(argparse.Namespace(yes=False),
                                    f"Permanently lose {lost} of {args.workspace}/{args.pod_name} if it moves?"):
                        return 2
                    extra["allow_data_loss"] = True
        if method == "delete_pod":
            extra["delete_local_storages"] = args.delete_local_storage or []
        try:
            action: ResourceAction = getattr(client, method)(args.pod_name, args.workspace, **extra)
        except ConflictError as err:
            if method != "start_pod" or err.title != _CONSENT_REQUIRED:
                raise
            return _start_refused_for_consent(err, placement, client, args)
        _emit(output, action.raw, [action.id], lambda: _print_action(action, color))
        if method in ("stop_pod", "restart_pod") and output == "table":
            _print_stop_notes(client, args, method == "restart_pod", color)
        return 0
    return handler


# =============================================================================
# Auto-stop
# =============================================================================

_DURATION = re.compile(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m(?:in)?)?")


def _duration_minutes(value: str, flag: str) -> int:
    """A duration option (--stop-after 2h, --idle-stop 30m, ...) in minutes: 30m, 2h, 1h30m, 1d, or a bare number
    of minutes. Which lengths are allowed is the server's rule."""
    text = value.strip().lower().replace(" ", "")
    if text.isdigit():
        total = int(text)
    else:
        found = _DURATION.fullmatch(text)
        if not text or found is None or not any(found.groups()):
            raise ValueError(f"{flag} expects a duration such as 30m, 2h, 1h30m or 1d (a bare number is minutes), "
                             f"got {value!r}")
        days, hours, mins = (int(part or 0) for part in found.groups())
        total = days * 1440 + hours * 60 + mins
    if total < 1:
        raise ValueError(f"{flag} must be at least 1 minute")
    return total


def _stop_at(value: str, now: datetime | None = None) -> datetime:
    """--stop-at: HH:MM is the next time this computer's clock shows it (today, or tomorrow once it has passed). A
    date and time without an offset is this computer's local time too; one with an offset (or Z) is taken as it is."""
    text = value.strip()
    found = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if found:
        hour, minute = int(found[1]), int(found[2])
        if hour > 23 or minute > 59:
            raise ValueError(f"--stop-at expects a time of day from 00:00 to 23:59, got {value!r}")
        now = (now or datetime.now(timezone.utc)).astimezone()
        # A naive datetime's astimezone() reads it as this computer's local time, daylight saving included.
        at = datetime.combine(now.date(), clock_time(hour, minute)).astimezone()
        if at <= now:
            at = datetime.combine(now.date() + timedelta(days=1), clock_time(hour, minute)).astimezone()
        return at
    try:
        at = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1:] in ("Z", "z") else text)
    except ValueError:
        raise ValueError("--stop-at expects HH:MM (this computer's local time) or a date and time such as "
                         f"2026-12-18T01:00 or 2026-12-18T01:00+09:00, got {value!r}") from None
    return at if at.tzinfo is not None else at.astimezone()


def _new_pod_auto_stop(args: argparse.Namespace) -> dict[str, Any]:
    """pod-create's auto-stop options as create_pod's arguments (only the ones given)."""
    kwargs: dict[str, Any] = {}
    if args.stop_after is not None:
        kwargs["stop_after_minutes"] = _duration_minutes(args.stop_after, "--stop-after")
    if args.stop_at is not None:
        kwargs["stop_at"] = _stop_at(args.stop_at)
    if args.idle_stop is not None:
        kwargs["idle_stop_minutes"] = _duration_minutes(args.idle_stop, "--idle-stop")
    return kwargs


def _auto_stop_request(kwargs: dict[str, Any]) -> str | None:
    """The auto-stop a new pod is created with, in words, or None without one."""
    parts = []
    if kwargs.get("stop_after_minutes"):
        parts.append(f"{fmt.minutes(kwargs['stop_after_minutes'])} after it starts running")
    if kwargs.get("stop_at"):
        parts.append(f"at {fmt.local_time(kwargs['stop_at'])}")
    if kwargs.get("idle_stop_minutes"):
        parts.append(f"after {fmt.minutes(kwargs['idle_stop_minutes'])} with no GPU, CPU, disk or network use")
    return f"auto-stop: {', or '.join(parts)}" if parts else None


def _auto_stop_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    """pod-auto-stop's options as set_auto_stop's arguments. What is left out stays as it is; {} changes nothing."""
    given = [args.stop_after is not None, args.stop_at is not None, args.timer_off, args.idle_stop is not None,
             args.idle_off]
    if args.off:
        if any(given):
            raise ValueError("--off turns both stops off; leave the other auto-stop options out")
        return {"stop_after_minutes": None, "idle_stop_minutes": None}
    kwargs: dict[str, Any] = {}
    if args.stop_after is not None:
        kwargs["stop_after_minutes"] = _duration_minutes(args.stop_after, "--stop-after")
    elif args.stop_at is not None:
        kwargs["stop_at"] = _stop_at(args.stop_at)
    elif args.timer_off:
        kwargs["stop_after_minutes"] = None
    if args.idle_stop is not None:
        kwargs["idle_stop_minutes"] = _duration_minutes(args.idle_stop, "--idle-stop")
    elif args.idle_off:
        kwargs["idle_stop_minutes"] = None
    return kwargs


def _print_auto_stop(auto_stop: AutoStop | None) -> None:
    lines = fmt.auto_stop_lines(auto_stop)
    for line in lines or ["Auto-stop is off."]:
        print(fmt.clean(line))


def cmd_pod_auto_stop(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Set, change or turn off a pod's auto-stop, or show it when no option is given."""
    kwargs = _auto_stop_kwargs(args)
    if not kwargs:
        pod = client.get_pod(args.pod_name, args.workspace)
        _emit(output, pod.raw.get("autoStop"), [pod.pod_name], lambda: _print_auto_stop(pod.auto_stop))
        return 0
    result = client.set_auto_stop(args.pod_name, args.workspace, **kwargs)
    _emit(output, result.raw, [args.pod_name], lambda: _print_auto_stop(result.auto_stop))
    return 0


def cmd_pod_keep_running(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Postpone a running pod's auto-stop, as the console's Keep running button does."""
    minutes = _duration_minutes(args.postpone, "--for")
    result = client.keep_pod_running(args.pod_name, args.workspace, minutes=minutes, kind=args.only)
    _emit(output, result.raw, [args.pod_name], lambda: _print_auto_stop(result.auto_stop))
    return 0


# =============================================================================
# Storage / serving / tasks
# =============================================================================

def _flexible_size_cell(start_gb: Any, cap_gb: int | None) -> str:
    cap = f"up to {cap_gb} GiB" if cap_gb else "no max size"
    return f"starts at {start_gb} GiB, grows as it fills ({cap}), billed at its current size"


def _print_storage_estimate(est: StorageEstimate, color: bool) -> None:
    flexible = est.size_mode == "flexible"
    size = _flexible_size_cell(est.size_gb, est.flexible_max_size_gb) if flexible else f"{est.size_gb} GiB"
    _kv([("estimate", fmt.paint(f"{fmt.money_hourly(est.price_per_hour)}/hr" + (" to start" if flexible else ""),
                                "green", color)),
         ("per GiB·month", fmt.money_per_gib(est.price_per_gb_month)), ("size", size),
         ("type", f"{est.storage_type} / {est.disk_type}"), ("node space", f"{est.max_size_gb} GiB")])
    print(fmt.paint(est.note, "dim", color))


def cmd_storage_create(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # --disk and --region are accepted but not passed on: the server ignores both (storage is always NVMe).
    _deprecated_flag("--disk", args.disk, "storage is always NVMe")
    _deprecated_flag("--region", args.region, "storage is created without a region")
    if args.flexible == (args.size is not None):
        print("Error: pass either --size GiB or --flexible.", file=sys.stderr)
        return 2
    if args.max_size is not None and not args.flexible:
        print("Error: --max-size applies only with --flexible.", file=sys.stderr)
        return 2
    kwargs = dict(storage_type=args.type, encrypted=args.encrypted, max_price_per_hour=args.max_price,
                  **_usage_warning(args.usage_warning))
    if args.no_usage_warning:
        kwargs["usage_warning"] = False
    if args.flexible:
        kwargs.update(size_mode="flexible", max_size_gb=args.max_size)
    estimate = client.estimate_storage(args.name, args.size, workspace=args.workspace, **kwargs)
    if args.estimate:
        _emit_estimate(output, estimate, lambda: _print_storage_estimate(estimate, color))
        return 0
    if output == "table":
        _print_storage_estimate(estimate, color)
    if args.flexible:
        question = (f"Create flexible {estimate.storage_type} storage '{args.name}' starting at {estimate.size_gb} GiB "
                    f"({fmt.money_hourly(estimate.price_per_hour)}/hr to start; billed at its current size as it "
                    "grows)?")
    else:
        question = (f"Create {args.size} GiB {estimate.storage_type} storage '{args.name}' "
                    f"at {fmt.money_hourly(estimate.price_per_hour)}/hr?")
    if not _confirm(args, question):
        return 2
    created = client.create_storage(args.name, args.size, workspace=args.workspace, **kwargs)
    _emit(output, created.raw, [str(created.transaction_id)], lambda: _kv([
        ("accepted", "yes"), ("name", created.name), ("transaction", str(created.transaction_id)),
        ("storage id", "(assigned shortly — see `meshive storages`)")]))
    return 0


def cmd_storage_delete(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    if not _confirm(args, f"Delete storage '{args.storage_name}' and its data?"):
        return 2
    action = client.delete_storage(args.storage_name, args.workspace)
    _emit(output, action.raw, [action.id], lambda: _print_action(action, color))
    return 0


def _usage_warning_cell(on: bool | None, threshold: float | None) -> str:
    if on is None:
        return "-"
    if not on:
        return "off"
    return f"on, above {threshold * 100:.0f}%" if threshold is not None else "on"


def _price_change(new: str | None, current: str | None) -> str:
    """'$0.120/hr (now $0.068/hr)', or just the new price when the current one is unknown or the same."""
    price = f"{fmt.money_hourly(new)}/hr"
    if current is not None and fmt.money_hourly(current) != fmt.money_hourly(new):
        price += f" (now {fmt.money_hourly(current)}/hr)"
    return price


def _print_storage_update_estimate(est: StorageUpdateEstimate, color: bool) -> None:
    size = f"{est.size_gb} GiB" if est.size_gb is not None else "-"
    if est.current_size_gb is not None and est.current_size_gb != est.size_gb:
        size += f" (now {est.current_size_gb} GiB)"
    if est.size_mode == "flexible":
        size += ", grows as it fills (" + (f"up to {est.flexible_max_size_gb} GiB" if est.flexible_max_size_gb
                                            else "no max size") + ")"
    _kv([("estimate", fmt.paint(_price_change(est.price_per_hour, est.current_price_per_hour), "green", color)),
         ("storage", f"{est.name} ({est.pv_name})" if est.name else est.pv_name or "-"), ("size", size),
         ("usage warning", _usage_warning_cell(est.usage_warning, est.usage_warning_threshold))])
    if est.note:
        print(fmt.paint(est.note, "dim", color))


def _storage_update_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if args.name is not None:
        kwargs["name"] = args.name
    if args.size is not None:
        kwargs["size_gb"] = args.size
    if args.flexible:
        kwargs["size_mode"] = "flexible"
    elif args.fixed:
        kwargs["size_mode"] = "fixed"
    if args.max_size is not None:
        kwargs["max_size_gb"] = args.max_size
    elif args.no_max_size:
        kwargs["max_size_gb"] = None
    if args.no_usage_warning:
        kwargs["usage_warning"] = False
    else:
        kwargs.update(_usage_warning(args.usage_warning))
    return kwargs


def cmd_storage_update(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    kwargs = _storage_update_kwargs(args)
    if not kwargs:
        print("Error: nothing to change. Pass --name, --size, --flexible, --fixed, --max-size, --no-max-size, "
              "--usage-warning or --no-usage-warning.", file=sys.stderr)
        return 2
    estimate = client.estimate_storage_update(args.storage_name, args.workspace, **kwargs)
    if args.estimate:
        _emit_estimate(output, estimate, lambda: _print_storage_update_estimate(estimate, color))
        return 0
    if output == "table":
        _print_storage_update_estimate(estimate, color)
    if "size_gb" in kwargs:
        question = (f"Grow storage '{args.storage_name}' to {args.size} GiB at "
                    f"{fmt.money_hourly(estimate.price_per_hour)}/hr? Storage can't shrink later.")
    else:
        question = f"Update storage '{args.storage_name}'?"
    if not _confirm(args, question):
        return 2
    updated = client.update_storage(args.storage_name, args.workspace, **kwargs)
    pv_name = updated.pv_name or args.storage_name
    transaction = "-" if updated.transaction_id is None else str(updated.transaction_id)
    _emit(output, updated.raw, [pv_name], lambda: _kv([
        ("accepted", fmt.yes_no(updated.accepted)), ("storage", pv_name), ("transaction", transaction)]))
    return 0


def _lock_note(connection: StorageConnection) -> str:
    if connection.remaining_seconds is not None:
        when = f"in about {max(1, round(connection.remaining_seconds / 60))} min"
    elif connection.auto_lock_minutes is not None:
        when = f"after {connection.auto_lock_minutes} min"
    else:
        when = "after a while"
    return f"Encrypted storage: it is unlocked for this access and locks again automatically {when}."


def cmd_storage_connect(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Prints only the connect command and one-time password, like `ssh` — does not run ssh for you."""
    connection = client.connect_storage(args.storage_name, args.workspace, wait=not args.no_wait,
                                        timeout=args.wait_timeout)
    access = connection.ssh
    raw = {**connection.raw, "ssh": access.raw} if access else connection.raw

    def show() -> None:
        pairs = [("storage", connection.pv_name or args.storage_name), ("phase", connection.phase or "-")]
        if connection.pod_name:
            pairs.append(("access pod", connection.pod_name))
        if access:
            pairs += [("command", access.command), ("password", access.password),
                      ("expires", fmt.relative_time(access.expires_at) if access.expires_at else "-")]
        _kv(pairs)
        if access:
            print(fmt.clean(connection.files_note))
            print(fmt.paint(_PASSWORD_HINT, "dim", color))
        else:
            print(fmt.paint(f"Not ready yet. Run `meshive storage-connect {args.workspace} {args.storage_name}` "
                            "again for the SSH command.", "dim", color))
        if connection.encrypted:
            print(fmt.paint(_lock_note(connection), "yellow", color))

    _emit(output, raw, [access.command if access else connection.phase], show)
    return 0


# Pod edit arguments that only qualify a change (consents and the price cap) — on their own they change nothing.
_POD_UPDATE_QUALIFIERS = frozenset({"allow_node_migration", "allow_data_loss", "drop_watched_folders",
                                    "max_price_per_hour", "lock_public_ports"})


def _pod_update_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    """update_pod arguments for the flags given — nothing else is sent, so the rest of the pod stays as it is.
    A port the change newly makes public is locked unless --no-lock is given (passed only then: the SDK's default
    locks); a port that is public already changes its lock only when --lock-port or --unlock-port names it."""
    ports = _parse_ports(args.port)
    template_ports = _apply_port_locks(ports, _parse_template_ports(args.template_port), args.lock_port,
                                       args.unlock_port)
    kwargs = dict(
        name=args.name, template_id=args.template, rental_type=args.rental, gpu_model=args.gpu,
        gpu_count=args.gpu_count, gpu_vram_gb=args.vram, vcpu=args.vcpu, ram_gb=args.ram, cpu_line=args.cpu_line,
        env=_parse_env(args.env) or None, secret_keys=args.secret or None, remove_env=args.remove_env or None,
        ports=ports or None, template_ports=template_ports or None,
        lock_public_ports=False if args.no_lock else None,
        remove_ports=args.remove_port or None, command=args.overwrite_command,
        volumes=_parse_volumes(args.volume) or None, local_volumes=_parse_local_volumes(args.local_volume) or None,
        detach_storages=args.detach or None, max_price_per_hour=args.max_price,
        allow_node_migration=True if args.allow_node_migration else None,
        allow_data_loss=True if args.allow_data_loss else None,
        drop_watched_folders=args.drop_watched_folder or None,
        enable_folder_saving=True if args.enable_folder_saving else None,
    )
    return {k: v for k, v in kwargs.items() if v is not None}


def _print_pod_update_estimate(est: PodUpdateEstimate, color: bool) -> None:
    restarts = {True: "yes, the running pod restarts to apply the change", False: "no"}.get(est.restarts, "-")
    pairs = [("estimate", fmt.paint(_price_change(est.price_per_hour, est.current_price_per_hour), "green", color)),
             ("pod", f"{est.name} ({est.pod_name})" if est.name else est.pod_name or "-"),
             ("restarts", restarts)]
    if est.breakdown:
        pairs.append(("breakdown", ", ".join(f"{k}={fmt.money_hourly(v)}" for k, v in est.breakdown.items())))
    _kv(pairs)
    print("changes:" if est.changes else "changes:   none")
    for change in est.changes:
        print(fmt.clean(f"  - {change}"))
    if est.volumes:
        print(fmt.clean("volumes:   " + ", ".join(_volume_cell(v) for v in est.volumes if isinstance(v, dict))))
    if est.port_locks:
        print(fmt.clean(f"ports:     {_port_lock_cell(est.port_locks)}"))
    if est.note:
        print(fmt.paint(est.note, "dim", color))
    _print_warnings(est, color)


def _pod_update_refused(err: MeshiveAPIError, client: Meshive | None = None,
                        args: argparse.Namespace | None = None) -> int | None:
    """A change the server holds back until it gets consent: say what to rerun with (exit 2, like pod-start's
    consent paths). None for any other error."""
    detail = _error_detail(err)
    if detail.get("code") == "harvest_roots_orphaned":
        paths = [str(p) for p in detail.get("paths") or []]
        print(fmt.clean(f"Error: this change removes watched folders of the pod: {', '.join(paths) or '-'}. New files "
                        "there would no longer be uploaded as assets."), file=sys.stderr)
        flags = " ".join(f"--drop-watched-folder {shlex.quote(p)}" for p in paths) or "--drop-watched-folder PATH"
        print(fmt.clean(f"To go ahead, re-run with {flags} (in addition to --yes)."), file=sys.stderr)
        return 2
    if err.title == "Node Migration Required":
        print(fmt.clean(f"Error: {err}"), file=sys.stderr)
        for note in _migration_notes(client, args):
            print(note, file=sys.stderr)
        print("To let the pod move to another machine, re-run with --allow-node-migration (in addition to --yes); "
              "if it then asks, add --allow-data-loss.", file=sys.stderr)
        return 2
    if err.title == _CONSENT_REQUIRED:
        print(_consent_warning(err, client, args), file=sys.stderr)
        print("Error: separate data-loss consent is required: re-run with --allow-data-loss "
              "(in addition to --allow-node-migration and --yes).", file=sys.stderr)
        return 2
    if err.title == "Resource values need confirmation":
        print(fmt.clean(f"Error: {err}"), file=sys.stderr)
        print("Re-run with --ram GiB (and --vcpu N) to confirm the values this pod should have.", file=sys.stderr)
        return 2
    return None


def cmd_pod_update(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    kwargs = _pod_update_kwargs(args)
    if not set(kwargs) - _POD_UPDATE_QUALIFIERS:
        print("Error: nothing to change. Pass what to change, such as --name, --gpu, --env or --port "
              "(see `meshive pod-update --help`).", file=sys.stderr)
        return 2
    try:
        estimate = client.estimate_pod_update(args.pod_name, args.workspace, **kwargs)
        move_warning = None
        if args.allow_node_migration and args.allow_data_loss and set(kwargs) - _POD_UPDATE_QUALIFIERS != {"name"}:
            # With both consents the server doesn't say what a move deletes. (A rename alone never moves the pod.)
            move_warning = _update_move_warning(client.get_pod(args.pod_name, args.workspace), estimate)
        if args.estimate:
            _emit_estimate(output, estimate, lambda: _print_pod_update_estimate(estimate, color))
        elif output == "table":
            _print_pod_update_estimate(estimate, color)
        else:
            _print_warnings(estimate, color, sys.stderr)
        if move_warning:
            print(fmt.paint(f"warning: {move_warning}", "yellow", color), file=None if output == "table" else sys.stderr)
        if args.estimate:
            return 0
        price = f"{fmt.money_hourly(estimate.price_per_hour)}/hr"
        restart = " It restarts to apply the change." if estimate.restarts else ""
        _say_port_locks(estimate.port_locks)
        if not _confirm(args, f"Update pod {args.pod_name} (then {price})?{restart}"):
            return 2
        updated = client.update_pod(args.pod_name, args.workspace, **kwargs)
    except EndpointLockUnavailableError as err:
        return _lock_unavailable(err, "changed", "Re-run with --no-lock to make the change with the ports it opens "
                                                 "open to anyone with the URL (or --unlock-port PORT for one port).")
    except MeshiveAPIError as err:
        code = _pod_update_refused(err, client, args)
        if code is None:
            raise
        return code
    _emit(output, updated.raw, [updated.pod_name or args.pod_name], lambda: _print_pod_updated(updated, args, color))
    return 0


def _print_pod_updated(updated: PodUpdated, args: argparse.Namespace, color: bool) -> None:
    transaction = updated.transaction_id
    _kv([("accepted", fmt.yes_no(updated.accepted)), ("pod", updated.pod_name or args.pod_name),
         ("transaction", "-" if transaction is None else str(transaction))])
    if updated.renamed_only:
        print(fmt.paint("Renamed in place; the pod did not restart.", "dim", color))
    elif transaction is not None:
        print(fmt.paint(f"Follow it with `meshive transaction {args.workspace} {transaction}`.", "dim", color))


# =============================================================================
# Port locks and access keys
# =============================================================================

_KEY_USE = ("Send it as `Authorization: Bearer <key>`, or as `X-Meshive-Key: <key>` when the app uses Authorization "
            "itself.")
_OVERLAPS = {"now": 0, "1h": 3600, "24h": 86400, "7d": 604800}
_OVERLAP_WORDS = {0: "at once", 3600: "in 1 hour", 86400: "in 24 hours", 604800: "in 7 days"}


_LOCK_WAIT_SECONDS = 60.0
_STATE_LABELS = {"locked": "Locked", "unlocked": "Unlocked", "locking": "Locking…", "unlocking": "Unlocking…"}


def _lock_access(state: str | None, locked: bool, args: argparse.Namespace) -> str:
    """The `access` line of port-lock / port-unlock. A choice that isn't in effect yet says so, and what to do."""
    if state in ("locking", "unlocking"):
        meaning = "the port may still be open" if state == "locking" else "requests may still be refused"
        return (f"{_STATE_LABELS[state]} (not confirmed yet; {meaning} — check again with "
                f"`meshive pod {fmt.arg(args.workspace)} {fmt.arg(args.pod_name)}`)")
    return _STATE_LABELS.get(state) or ("Locked" if locked else "Unlocked")


def _print_port_lock(result: PortLock, args: argparse.Namespace, color: bool, state: str | None = None) -> None:
    state = state or result.state
    _kv([("pod", args.pod_name), ("port", str(result.port or args.port)),
         ("access", _lock_access(state, result.locked, args))])
    pending = state in ("locking", "unlocking")
    if result.locked:
        print(fmt.paint("Only workspace members signed in to the console and programs with an access key get "
                        f"through{' once it takes effect' if pending else ''}. Create a key with `meshive "
                        f"port-key-create {fmt.arg(args.workspace)} {fmt.arg(args.pod_name)} {args.port} --name NAME`.", "dim", color))
    elif pending:
        print(fmt.paint("Anyone with the URL gets through once it takes effect. The port's access keys are kept and "
                        "work again when it is locked again.", "dim", color))
    else:
        print(fmt.paint("Anyone with the URL gets through now. The port's access keys are kept and work again when "
                        "it is locked again.", "dim", color))


def _set_port_lock(client: Meshive, args: argparse.Namespace, locked: bool, output: str, color: bool) -> int:
    """Exit code 0 once the choice is in effect (or with --no-wait, or on a server that applies it at once); 1 when
    the wait ran out, or the check failed, before it was confirmed."""
    result = client.set_port_lock(args.pod_name, args.workspace, args.port, locked)
    state = result.state
    confirmed = True
    # A server that reports no state has its choice in effect at once. Otherwise wait until it is confirmed, so a
    # script that runs next can rely on the lock.
    if state in ("locking", "unlocking") and not args.no_wait:
        print(f"Waiting for the port to {'lock' if locked else 'open'} (up to {int(_LOCK_WAIT_SECONDS)} seconds)…",
              file=sys.stderr)
        try:
            state = client.wait_for_port_lock(args.pod_name, args.workspace, args.port,
                                              timeout=_LOCK_WAIT_SECONDS).lock_state or state
        except WaitTimeoutError as exc:
            confirmed = False
            last = getattr(exc.last, "lock_state", None)
            state = last if last in ("locking", "unlocking") else state
        except (MeshiveAPIError, httpx.RequestError) as exc:
            confirmed = False
            print(fmt.clean(f"Could not check whether it took effect: {exc}"), file=sys.stderr)
    raw = dict(result.raw)
    if state:
        raw["state"] = state
    _emit(output, raw, [str(result.port or args.port)], lambda: _print_port_lock(result, args, color, state))
    return 0 if confirmed else 1


def cmd_port_lock(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # Locking only adds protection, so it doesn't ask. Programs calling the port without a key get 401 from now on.
    return _set_port_lock(client, args, True, output, color)


def cmd_port_unlock(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    print(fmt.clean(f"Unlocking opens port {args.port} of pod {args.pod_name} to anyone with its URL."),
          file=sys.stderr)
    if not _confirm(args, f"Unlock port {args.port} of pod {args.pod_name}?"):
        return 2
    return _set_port_lock(client, args, False, output, color)


def cmd_port_preflight(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    allow = args.setting == "on"
    if allow:
        # Turning it on opens a way past the lock (for OPTIONS only), so it asks; turning it off only closes it.
        print(fmt.clean(f"Preflight (OPTIONS) requests to port {args.port} of pod {args.pod_name} will reach the app "
                        "without a key; other requests still need one, and the app's CORS settings decide which "
                        "sites may call it. A key in a web page is visible to its visitors: give that page its own "
                        "key, and roll it if it leaks."), file=sys.stderr)
        if not _confirm(args, f"Allow preflight requests on port {args.port} of pod {args.pod_name}?"):
            return 2
    result = client.set_port_preflight(args.pod_name, args.workspace, args.port, allow)
    port = str(result.port or args.port)

    def show() -> None:
        _kv([("pod", args.pod_name), ("port", port),
             ("preflight", "allowed without a key" if result.allow_preflight else "needs a key, like other requests")])
        print(fmt.paint("This takes effect within a few seconds. It applies while the port is locked.", "dim", color))

    _emit(output, result.raw, [port], show)
    return 0


def cmd_pod_browser_sessions_revoke(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    print(fmt.clean(f"Workspace members who opened a locked port of pod {args.pod_name} in a browser will have to "
                    "enter again through the console. Access keys keep working, and connections that are already "
                    "open stay open. This can't be undone."), file=sys.stderr)
    if not _confirm(args, f"Sign out all browser sessions of pod {args.pod_name}?"):
        return 2
    result = client.revoke_browser_sessions(args.pod_name, args.workspace)

    def show() -> None:
        _kv([("pod", result.pod_name or args.pod_name), ("public ports", str(result.endpoint_count)),
             ("signed out", fmt.utc_time(result.revoked_at) if result.revoked_at else "-")])
        print(fmt.paint("Browser sessions signed out. This takes a few seconds to apply.", "dim", color))

    _emit(output, result.raw, [result.pod_name or args.pod_name], show)
    return 0


def cmd_workspace_browser_sessions_revoke(client: Meshive, args: argparse.Namespace, output: str,
                                          color: bool) -> int:
    print(fmt.clean(f"Workspace members who opened a locked port of any pod in workspace {args.workspace} in a "
                    "browser will have to enter again through the console. Access keys keep working, and "
                    "connections that are already open stay open. This can't be undone."), file=sys.stderr)
    if not _confirm(args, f"Sign out all browser sessions in workspace {args.workspace}?"):
        return 2
    result = client.revoke_workspace_browser_sessions(args.workspace)

    def show() -> None:
        _kv([("workspace", args.workspace), ("public ports", str(result.endpoint_count)),
             ("signed out", fmt.utc_time(result.revoked_at) if result.revoked_at else "-")])
        print(fmt.paint("Browser sessions signed out. This takes a few seconds to apply.", "dim", color))

    _emit(output, result.raw, [args.workspace], show)
    return 0


def _key_expiry(key: AccessKey) -> str:
    if key.expires_at is None:
        return "never"
    if key.expired:
        return f"expired {fmt.relative_time(key.expires_at)} ({fmt.utc_time(key.expires_at)})"
    return f"{fmt.relative_time(key.expires_at)} ({fmt.utc_time(key.expires_at)})"


def cmd_port_keys(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Lists the port's keys: names and first characters only. A key's value is never listed."""
    keys = client.list_access_keys(args.pod_name, args.workspace, args.port)

    def show() -> None:
        if not keys:
            print(f"No access keys for port {args.port}. Create one with `meshive port-key-create "
                  f"{fmt.arg(args.workspace)} {fmt.arg(args.pod_name)} {args.port} --name NAME`.")
            return
        # LAST USED appears only when the server reports it (an older server has no such field on any key).
        last_used = any("lastUsedAt" in k.raw for k in keys)
        headers = ["ID", "NAME", "KEY", "EXPIRES", *(["LAST USED"] if last_used else []), "ISSUED BY",
                   "OLD VALUE WORKS UNTIL"]
        rows = [[str(k.id), k.name or "-", f"{k.prefix}…" if k.prefix else "-", _key_expiry(k),
                 *([fmt.relative_time(k.last_used_at) if k.last_used_at else "never"] if last_used else []),
                 k.created_by or "-",
                 fmt.utc_time(k.previous_value_valid_until) if k.previous_value_valid_until else "-"] for k in keys]
        fmt.render_table(headers, rows, aligns=["r"] + ["l"] * (len(headers) - 1), enabled=color)

    _emit(output, [k.raw for k in keys], [str(k.id) for k in keys], show)
    return 0


def _emit_new_key(output: str, key: AccessKeyCreated, color: bool) -> None:
    """Prints a new key's value, once. json carries it as accessKey, as the server's answer does; name prints only
    the value, for `KEY=$(meshive port-key-create … -o name)`."""
    def show() -> None:
        pairs = [("key", key.access_key), ("id", str(key.id)), ("name", key.name or "-"),
                 ("port", "-" if key.port is None else str(key.port)), ("expires", _key_expiry(key))]
        if key.previous_value_valid_until:
            pairs.append(("old value", f"works until {fmt.utc_time(key.previous_value_valid_until)}"))
        _kv(pairs)
        print(fmt.paint(f"This value is shown only now and can't be read again: store it somewhere safe. {_KEY_USE}",
                        "dim", color))

    _emit(output, {**key.raw, "accessKey": key.access_key}, [key.access_key], show)


def _key_outcome_unknown(args: argparse.Namespace, what: str, exc: httpx.RequestError) -> int:
    """No answer to a request that issues a key value (a timeout, or the connection broke). It isn't sent again: a
    second request would issue a second value. The first may have gone through, and its value can't be read any
    more. A request that never reached the server is not this case, and is reported as any connection error."""
    if isinstance(exc, _NOT_STARTED_EXCEPTIONS):
        raise exc
    print(fmt.clean(f"Error: no answer from the server, so it isn't known whether the key was {what}. It was not "
                    f"sent again. Check `meshive port-keys {fmt.arg(args.workspace)} {fmt.arg(args.pod_name)} {args.port}`; a key whose "
                    "value you don't have can be revoked with `meshive port-key-revoke`."), file=sys.stderr)
    return 1


def _expiry_days(value: str) -> int:
    """--expires DAYS → expires_in_days. Which lifetimes exist is the server's rule; a key that never expires is made
    only in the web console, so none is offered here."""
    text = value.strip().lower()
    if not text.isdigit() or int(text) == 0:
        hint = " A key that never expires can only be made in the web console." if text in ("never", "0") else ""
        raise ValueError(f"--expires expects a number of days (30, 90 or 365), got {value!r}.{hint}")
    return int(text)


def _overlap_seconds(value: str) -> int:
    """--overlap now|1h|24h|7d (or a number of seconds) → overlap_seconds."""
    text = value.strip().lower()
    if text in _OVERLAPS:
        return _OVERLAPS[text]
    if not text.isdigit():
        raise ValueError(f"--overlap expects now, 1h, 24h or 7d, got {value!r}")
    return int(text)


def cmd_port_key_create(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    days = _expiry_days(args.expires)
    try:
        key = client.create_access_key(args.pod_name, args.workspace, args.port, args.name, expires_in_days=days)
    except httpx.RequestError as exc:
        return _key_outcome_unknown(args, "created", exc)
    _emit_new_key(output, key, color)
    return 0


def _key_to_roll(client: Meshive, args: argparse.Namespace) -> str | None:
    """How the key being rolled stands, read from the port's key list: "active", "expired", "missing" (not on the
    list: revoked, or expired more than 30 days ago), or None when the list can't be read (the roll itself then
    reports a missing key)."""
    try:
        keys = client.list_access_keys(args.pod_name, args.workspace, args.port)
    except (MeshiveAPIError, httpx.RequestError):
        return None
    key = next((k for k in keys if k.id == args.key_id or _same_name(k.name, args.key_id)), None)
    if key is None:
        return "missing"
    return "expired" if key.expired else "active"


def cmd_port_key_roll(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    overlap = _overlap_seconds(args.overlap)
    state = _key_to_roll(client, args)
    if state == "missing":
        # Said before anything else, so no line about the roll reads as if it is about to happen.
        print(fmt.clean(f"Error: port {args.port} of pod {args.pod_name} has no access key {args.key_id}. A revoked "
                        "key, or one that expired more than 30 days ago, can't be rolled: create a new one with "
                        f"`meshive port-key-create {fmt.arg(args.workspace)} {fmt.arg(args.pod_name)} {args.port} --name NAME`."),
              file=sys.stderr)
        return 1
    if state == "expired":
        # An expired key's old value stopped working already, so there is nothing to overlap.
        overlap = 0
        print(fmt.clean(f"Key {args.key_id} has expired; rolling issues a new value."), file=sys.stderr)
    else:
        when = _OVERLAP_WORDS.get(overlap, f"in {overlap} seconds")
        print(fmt.clean(f"Rolling issues a new value for key {args.key_id}; its current value stops working {when}. "
                        "Clients must be moved to the new value by then."), file=sys.stderr)
    if not _confirm(args, f"Roll access key {args.key_id} of port {args.port} on pod {args.pod_name}?"):
        return 2
    try:
        key = client.roll_access_key(args.pod_name, args.workspace, args.port, args.key_id, overlap_seconds=overlap)
    except httpx.RequestError as exc:
        return _key_outcome_unknown(args, "rolled", exc)
    _emit_new_key(output, key, color)
    return 0


def cmd_port_key_revoke(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    print("A revoked key stops working within seconds, along with an old value still working after a roll. "
          "This can't be undone.", file=sys.stderr)
    if not _confirm(args, f"Revoke access key {args.key_id} of port {args.port} on pod {args.pod_name}?"):
        return 2
    action = client.revoke_access_key(args.pod_name, args.workspace, args.port, args.key_id)
    _emit(output, action.raw, [action.id], lambda: _kv([
        ("pod", args.pod_name), ("port", str(args.port)), ("revoked key", action.id)]))
    return 0


def cmd_serving_deploy(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    cap = fmt.money_hourly(args.price_cap)
    if not _confirm(args, f"Deploy model registration #{args.model_id} with up to {args.max_replicas} replica(s) "
                          f"at ≤{cap}/hr of GPU time each? Model storage is billed on top, and billing starts when the "
                          "model begins downloading, also if it then fails to start."):
        return 2
    action = client.deploy_serving(args.model_id, workspace=args.workspace, price_cap_per_hour=args.price_cap,
                                   min_replicas=args.min_replicas, max_replicas=args.max_replicas,
                                   autoscale=not args.no_autoscale, max_context_tokens=args.max_context,
                                   share_idle_capacity=args.share_idle)
    _emit(output, action.raw, [action.id], lambda: _print_action(action, color))
    return 0


def cmd_serving_scale(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    autoscale = None
    if args.autoscale:
        autoscale = True
    elif args.no_autoscale:
        autoscale = False
    # Confirm only changes that can raise cost (wider range, turning on autoscale, higher cap) — reductions apply immediately.
    current = client.get_serving(args.serving_id, **_where(args))
    if current.scale_raises_cost(min_replicas=args.min_replicas, max_replicas=args.max_replicas, autoscale=autoscale,
                                 price_cap_per_hour=args.price_cap):
        if not _confirm(args, f"Scale serving #{args.serving_id} ({current.min_replicas}-{current.max_replicas} replicas, "
                              f"cap {fmt.money_hourly(current.price_cap_per_hour) if current.price_cap_per_hour else 'none'}/hr)? "
                              "Its possible hourly cost goes up."):
            return 2
    action = client.scale_serving(args.serving_id, **_where(args), min_replicas=args.min_replicas, max_replicas=args.max_replicas,
                                  autoscale=autoscale, price_cap_per_hour=args.price_cap)
    _emit(output, action.raw, [action.id], lambda: _print_action(action, color))
    return 0


def _serving_simple(method: str, question: str | None = None, **fixed: Any):
    def handler(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
        if question and not _confirm(args, question.format(id=args.serving_id)):
            return 2
        action = getattr(client, method)(args.serving_id, **fixed)
        _emit(output, action.raw, [action.id], lambda: _print_action(action, color))
        return 0
    return handler


def cmd_models(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    items = client.list_models(args.workspace)

    def show() -> None:
        if not items:
            print("No registered models. Register one with `meshive model-register`.")
            return
        fmt.render_table(["NAME", "ID", "REPO", "FRAMEWORK", "API MODEL"],
                         [[m.name or "-", str(m.registration_id), m.huggingface_repo or "-", m.framework or "-",
                           m.api_model_id or "-"] for m in items], aligns=["l", "r", "l", "l", "l"], enabled=color)

    _emit(output, [m.raw for m in items], [str(m.registration_id) for m in items], show)
    return 0


def cmd_hf_tokens(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    tokens = client.list_hf_tokens(args.workspace)

    def show() -> None:
        if not tokens:
            print("No Hugging Face tokens. Add one in the console to register private models.")
            return
        fmt.render_table(["NAME", "ID", "ASSETS", "CREATED"],
                         [[t.label or "-", str(t.token_id), str(t.used_by_asset_count), fmt.relative_time(t.created_at)]
                          for t in tokens], aligns=["l", "r", "r", "l"], enabled=color)

    _emit(output, [{"id": t.token_id, "label": t.label} for t in tokens], [str(t.token_id) for t in tokens], show)
    return 0


def cmd_model_detect(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    d = client.detect_model(args.repo, workspace=args.workspace, hf_token_id=args.hf_token)

    def show() -> None:
        pairs = [("status", fmt.paint(d.status, "green" if d.ok else "red", color))]
        if d.output:
            pairs.append(("output", d.output + (" (takes images)" if d.takes_image else "")))
        for key, value in (("framework", d.framework), ("architecture", d.architecture)):
            if value:
                pairs.append((key, value))
        if d.context_length:
            pairs.append(("context", f"{d.context_length:,} tokens"))
        if d.file_size_bytes:
            pairs.append(("size", fmt.bytes_human(d.file_size_bytes)))
        if d.detail:
            pairs.append(("detail", d.detail))
        if d.suggested_repo:
            pairs.append(("try instead", d.suggested_repo))
        _kv(pairs)

    _emit(output, d.raw, [d.status], show)
    return 0 if d.ok else 1


def cmd_model_register(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # No cost (just a registration; the download happens at deploy) → no confirmation.
    action = client.register_model(args.repo, workspace=args.workspace, name=args.name, framework=args.framework,
                                   hf_token_id=args.hf_token, context_length=args.context)
    result = action.result if isinstance(action.result, dict) else {}

    def show() -> None:
        verb = "Already registered" if result.get("title") == "Already Registered" else "Registered"
        print(f"{verb}: model #{fmt.clean(action.id)} (API model {fmt.clean(str(result.get('apiModelId') or '-'))})")
        print(fmt.paint(f"Deploy it: meshive serving-deploy {args.workspace} {action.id} --price-cap USD", "dim", color))

    _emit(output, action.raw, [action.id], show)
    return 0


def _print_task_estimate(est: TaskEstimate, color: bool) -> None:
    price = f"{fmt.money_hourly(est.price_per_hour)}/hr" if est.price_per_hour is not None else "depends on machine"
    if est.max_cost is None and est.runtime_cost is not None:
        full = ("full run", f"{fmt.money(est.runtime_cost)} of compute if it runs all {fmt.minutes(est.max_duration // 60)}")
    else:
        full = ("max cost", f"{fmt.money(est.max_cost) if est.max_cost is not None else '-'} (for {est.max_duration}s)")
    disks = ([("disks", f"{fmt.money_hourly(est.disk_price_per_hour)}/hr on top, more if they grow")]
             if est.disk_price_per_hour is not None else [])
    if est.disk_limit_gb is not None:
        disks.append(("system disk", f"{est.disk_limit_gb} GiB for installed packages and files outside /outputs and /tmp; "
                                     "the task fails when it is full"))
    _kv([("estimate", fmt.paint(price, "green", color)), full, *disks,
         ("resources", json.dumps(est.resources))])
    print(fmt.paint(est.note, "dim", color))


def _read_text(path: str | None, label: str) -> str | None:
    if not path:
        return None
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as err:
        raise ValueError(f"cannot read {label} file {path!r}: {err}") from None


def cmd_asset_import(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # Registering a link costs nothing (no storage charge; bytes come from the source when used) → no confirmation.
    a = client.import_asset(args.target, workspace=args.workspace, name=args.name, asset_type=args.type,
                            revision=args.revision, paths=args.path, hf_token_id=args.hf_token,
                            civitai_key_id=args.civitai_key)

    def show() -> None:
        _kv([("asset", f"{a.name} ({a.asset_id})"), ("status", a.status), ("source", a.ingest_source),
             ("files", f"{a.file_count} ({fmt.bytes_human(a.total_bytes)})")] +
            ([("commit", a.resolved_commit)] if a.resolved_commit else []))
        note = "Linked, not copied: pods and tasks download it from the source when they start."
        if a.is_gated:
            note += " The source needs its saved token or key at that time too."
        print(fmt.paint(note, "dim", color))

    _emit(output, a.raw, [a.asset_id], show)
    return 0


def _command_text(parts: list[str]) -> str:
    """One argument is used as written (so pipes and quotes stay); several are quoted and joined like a shell would."""
    if parts and parts[0] == "--":
        parts = parts[1:]
    if not parts:
        raise ValueError("give the command to run, e.g. meshive pod-exec WORKSPACE POD -- nvidia-smi")
    return parts[0] if len(parts) == 1 else shlex.join(parts)


def _exec_options(args: argparse.Namespace) -> tuple[str, bool, int]:
    """The command and its options. argparse hands everything after the pod name to the command (REMAINDER), so
    --background and --max-seconds written there, before `--`, are taken out here."""
    parts, background, seconds = list(args.cmd), args.background, args.max_seconds
    while parts and parts[0] != "--":
        if parts[0] == "--background":
            background = True
            parts.pop(0)
        elif parts[0] == "--max-seconds" and len(parts) > 1:
            seconds = int(parts[1])
            del parts[:2]
        elif parts[0].startswith("--max-seconds="):
            seconds = int(parts[0].split("=", 1)[1])
            parts.pop(0)
        elif parts[0].startswith("-") and "--" in parts:
            # Any other option before `--` (-o, --json, --base-url, --api-key, --timeout) would otherwise be sent to
            # the pod as part of the command, and the client is already set up without it.
            raise ValueError(f"put {parts[0]} before the workspace (meshive pod-exec {parts[0]} ... WORKSPACE POD -- "
                             "COMMAND); only --background and --max-seconds may follow the pod name")
        else:
            break
    _refuse_changed_paths(parts)
    return _command_text(parts), background, seconds


def cmd_pod_exec(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Run a command in a running pod. Exits with the command's exit code (124 when it timed out)."""
    command, background, seconds = _exec_options(args)
    args.max_seconds = seconds
    result = client.run_command(args.pod_name, args.workspace, command, timeout=seconds, background=background)
    if result.mode == "background":
        def show() -> None:
            _kv([("run", result.run_id or "-"), ("output", result.log_path or "-")])
            print(fmt.paint(f"Started in the background. Check it with `meshive pod-exec-status {args.workspace} "
                            f"{args.pod_name} {result.run_id}`.", "dim", color))
            if result.stop_command:
                print(fmt.paint(f"To stop it: meshive pod-exec {fmt.arg(args.workspace)} {fmt.arg(args.pod_name)} -- "
                                f"{shlex.quote(result.stop_command)}", "dim", color))
        _emit(output, result.raw, [result.run_id or ""], show)
        return 0

    def show_run() -> None:
        if result.stdout:
            sys.stdout.write(result.stdout if result.stdout.endswith("\n") else result.stdout + "\n")
        if result.stderr:
            sys.stderr.write(result.stderr if result.stderr.endswith("\n") else result.stderr + "\n")
        if result.truncated:
            print("[output cut at 64 KiB, so its exit code wasn't read - send big output to a file in the pod and "
                  "read parts of it, or use --background]", file=sys.stderr)
        if result.timed_out:
            print(f"[stopped after {args.max_seconds}s - use --background for longer work]", file=sys.stderr)
    _emit(output, result.raw, [result.stdout], show_run)
    if result.timed_out:
        return 124
    return result.exit_code if result.exit_code is not None else 1


def cmd_pod_exec_status(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Show a background command. --wait checks every few seconds until it ends, then exits with its exit code."""
    run = client.get_command_run(args.pod_name, args.workspace, args.run_id, tail=args.tail)
    while args.wait and not run.finished:
        time.sleep(args.interval)
        run = client.get_command_run(args.pod_name, args.workspace, args.run_id, tail=args.tail)

    def show() -> None:
        state = run.state + (f" (exit {run.exit_code})" if run.exit_code is not None else "")
        _kv([("run", run.run_id), ("state", state), ("output", f"{run.log_path} ({fmt.bytes_human(run.log_bytes)})")])
        if run.output:
            print(run.output)
        if run.state == "running" and run.stop_command:
            print(fmt.paint(f"To stop it: meshive pod-exec {fmt.arg(args.workspace)} {fmt.arg(args.pod_name)} -- "
                            f"{shlex.quote(run.stop_command)}", "dim", color))
    _emit(output, run.raw, [run.state], show)
    if run.state == "exited":
        return run.exit_code or 0
    return 1 if run.state in ("lost", "unknown") else 0


UPLOAD_PROGRESS_SECONDS = 30


def _upload_progress(every: float = UPLOAD_PROGRESS_SECONDS) -> Callable[[int, int], None]:
    """A progress callback that writes 'Uploaded 2.10 of 6.80 GiB (30%), 7.8 MiB/s' to stderr at most every
    `every` seconds and once at the end, so a long upload in a script or a log shows where it is."""
    start = last = time.monotonic()

    def report(sent: int, total: int) -> None:
        nonlocal last
        now = time.monotonic()
        if sent < total and now - last < every:
            return
        last = now
        percent = sent * 100 // total if total else 100
        rate = fmt.bytes_human(sent / max(now - start, 1e-3))
        print(f"Uploaded {fmt.bytes_of(sent, total)} ({percent}%), {rate}/s", file=sys.stderr, flush=True)
    return report


def cmd_asset_upload(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # Like an upload in the console: no confirmation. Storage is billed per GiB-month (meshive asset-storage).
    a = client.upload_asset(args.path, workspace=args.workspace, name=args.name, asset_type=args.type,
                            progress=_upload_progress())

    def show() -> None:
        _kv([("asset", f"{a.name} ({a.asset_id})"), ("status", a.status),
             ("files", f"{a.file_count} ({fmt.bytes_human(a.total_size_bytes)})")])
        if a.skipped_empty_files:
            print(fmt.paint(f"Skipped {a.skipped_empty_files} empty file(s).", "dim", color))
        if a.skipped_env_files:
            print(fmt.paint(f"Left out {a.skipped_env_files} .env file(s): assets aren't encrypted and every member can read "
                            "them. Pass secrets as environment variables instead.", "yellow", color))
        if a.tool_folders:
            print(fmt.paint(fmt.clean(f"Uploaded {', '.join(a.tool_folders)} too (git history or a virtual environment). "
                                      "Delete the asset and upload again without them if that wasn't intended."),
                            "yellow", color))
        print(fmt.paint("Uploaded. Use the asset id as an input asset of a pod or task.", "dim", color))
    _emit(output, a.raw, [a.asset_id], show)
    return 0


def cmd_civitai_keys(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    keys = client.list_civitai_keys(args.workspace)

    def show() -> None:
        if not keys:
            print("No CivitAI keys. Add one in the console for models that need it.")
            return
        fmt.render_table(["NAME", "ID", "ASSETS", "CREATED"],
                         [[k.label or "-", str(k.token_id), str(k.used_by_asset_count), fmt.relative_time(k.created_at)]
                          for k in keys], aligns=["l", "r", "r", "l"], enabled=color)

    _emit(output, [{"id": k.token_id, "label": k.label} for k in keys], [str(k.token_id) for k in keys], show)
    return 0


def cmd_model_delete(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    if not _confirm(args, f"Delete model registration #{args.model_id}?"):
        return 2
    action = client.delete_model(args.model_id, **_where(args))
    _emit(output, action.raw, [action.id], lambda: _print_action(action, color))
    return 0


def cmd_task_submit(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    script = args.script_text if args.script_text is not None else _read_text(args.script, "--script")
    if args.repo is not None and not args.entry:
        raise ValueError("--repo needs --entry, the Python file in the repo to run")
    if args.repo is None and (args.entry or args.repo_requirements):
        raise ValueError("--entry and --repo-requirements go only with --repo")
    project = None
    if args.repo is not None:
        project = {"repo": args.repo, "entrypoint": args.entry, "requirements_path": args.repo_requirements}
    kwargs = dict(project=project, image=args.image, template_id=args.template, requirements=_read_text(args.requirements, "--requirements"),
                  env=_parse_env(args.env), secret_keys=args.secret or [], args=args.arg or [], gpu_model=args.gpu,
                  gpu_count=args.gpu_count, gpu_vram_gb=args.vram, cpu_preset=args.cpu_preset,
                  max_duration=args.max_duration, webhook_url=args.webhook, input_assets=_parse_input_assets(args.input_asset),
                  max_price_per_hour=args.max_price, output_include=args.output_include)
    estimate = client.estimate_task(args.name, script or "", workspace=args.workspace, **kwargs)
    if args.estimate:
        _emit_estimate(output, estimate, lambda: _print_task_estimate(estimate, color))
        return 0
    if output == "table":
        _print_task_estimate(estimate, color)
    if estimate.max_cost is not None:
        cost = f"up to {fmt.money(estimate.max_cost)}"
    elif estimate.runtime_cost is not None:
        disks = (f"plus {fmt.money_hourly(estimate.disk_price_per_hour)}/hr for its disks"
                 if estimate.disk_price_per_hour is not None else "storage billed on top")
        cost = f"about {fmt.money(estimate.runtime_cost)} if it runs the full {fmt.minutes(estimate.max_duration // 60)}, {disks}"
    else:
        cost = "the price depends on the machine it lands on"
    if not _confirm(args, f"Submit task '{args.name}' ({cost})?"):
        return 2
    with warnings.catch_warnings(record=True) as caught:
        # The SDK warns when the server ignored --output-include; print it like the CLI's other warnings.
        warnings.simplefilter("always", RuntimeWarning)
        submitted = client.submit_task(args.name, script or "", workspace=args.workspace, **kwargs)
    for warning in caught:
        print(f"Warning: {warning.message}", file=sys.stderr)
    task = submitted.task
    _emit(output, submitted.raw, [task.task_id], lambda: _kv([
        ("accepted", "yes"), ("task", task.task_id), ("name", task.name), ("status", task.status),
        ("pod", task.pod_name or "-"),
        *([("output filter", ", ".join(task.output_include))] if task.output_include else []),
        ("logs", f"meshive task-logs {task.task_id}")]))
    return 0


def cmd_task_stop(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    action = client.stop_task(args.task_id, **_where(args))

    def show() -> None:
        _print_action(action, color)
        print(fmt.paint("It can't be resumed. Only the files already in /outputs are kept; new files in a project's own "
                        "folder can be lost.", "yellow", color))
    _emit(output, action.raw, [action.id], show)
    return 0


def cmd_logs(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    logs = client.get_pod_logs(args.pod_name, args.workspace, tail=args.tail, container=args.container, wait=args.wait)
    _emit(output, logs.raw, [item.line for item in logs.lines], lambda: _print_logs(logs, color))
    return 0


def cmd_task_logs(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    logs = client.get_task_logs(args.task_id, **_where(args), tail=args.tail, wait=args.wait, cursor=args.cursor)
    _emit(output, logs.raw, [item.line for item in logs.lines], lambda: _print_logs(logs, color))
    return 0


# =============================================================================
# Hosting — maintenance, listing, retries, removal, messages, credentials, install
# =============================================================================

_UPTIME_EFFECTS = {"none": "not affected",
                   "downtime_while_client_workloads_run": "counts as downtime while a client's workload runs on it"}
_BILLING = {"not_billed_while_open": "pods and volumes on the machine aren't billed while the window is open"}


def _window_kind(emergency: bool) -> str:
    return "emergency" if emergency else "regular"


def _print_maintenance_estimate(est: MaintenanceEstimate, color: bool) -> None:
    _kv([("machine", est.machine_id), ("reason", est.reason),
         ("window", f"{fmt.utc_time(est.start_time)} → {fmt.utc_time(est.end_time)}"),
         ("type", _window_kind(est.is_emergency)), ("notice", f"{est.notice_hours:.1f} hours"),
         ("emailed now", ", ".join(est.affected_workspaces) or "nobody (no workspace uses the machine now)"),
         ("uptime", _UPTIME_EFFECTS.get(est.uptime_effect, est.uptime_effect or "-")),
         ("billing", _BILLING.get(est.billing, est.billing or "-"))])


_ACTION_NOTES = {
    "end": "The machine comes back unlisted. List it for rent again with `meshive machine-list-for-rent {machine}` "
           "when the work is done.",
    "cancel": "Affected workspaces are emailed that it's cancelled, unless its end time had already passed.",
}


def _print_maintenance_action(action: MaintenanceAction, color: bool) -> None:
    pairs = [("maintenance", "-" if action.maintenance_id is None else str(action.maintenance_id)),
             ("machine", action.machine_id or "-"), ("action", action.action or "-"),
             ("accepted", fmt.yes_no(action.accepted))]
    window = action.window
    if window is not None:
        pairs += [("status", window.status), ("type", _window_kind(window.is_emergency)),
                  ("window", f"{fmt.utc_time(window.start_time)} → {fmt.utc_time(window.end_time)}")]
    _kv(pairs)
    note = _ACTION_NOTES.get(action.action)
    if note:
        print(fmt.paint(fmt.clean(note.format(machine=action.machine_id or "<machine>")), "dim", color))


def _maintenance_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return dict(reason=args.reason, start=args.start, end=args.end, description=args.description or "",
                emergency=args.emergency)


def cmd_maintenance_schedule(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    kwargs = _maintenance_kwargs(args)
    estimate = client.estimate_maintenance(args.machine_id, **kwargs)
    if args.estimate:
        _emit(output, estimate.raw, [estimate.machine_id], lambda: _print_maintenance_estimate(estimate, color))
        return 0
    if output == "table":
        _print_maintenance_estimate(estimate, color)
    count = len(estimate.affected_workspaces)
    question = (f"Schedule {_window_kind(estimate.is_emergency)} maintenance '{estimate.reason}' on machine "
                f"{args.machine_id} from {fmt.utc_time(estimate.start_time)} to {fmt.utc_time(estimate.end_time)}? "
                f"{count} workspace(s) using it are emailed now.")
    if not _confirm(args, fmt.clean(question)):
        return 2
    action = client.schedule_maintenance(args.machine_id, **kwargs)
    _emit(output, action.raw, [str(action.maintenance_id)], lambda: _print_maintenance_action(action, color))
    return 0


def cmd_maintenance_update(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    kwargs = {key: value for key, value in (("reason", args.reason), ("description", args.description),
                                            ("start", args.start), ("end", args.end)) if value is not None}
    if not kwargs:
        print("Error: nothing to change. Pass --reason, --description, --start or --end.", file=sys.stderr)
        return 2
    note = " The affected workspaces are emailed the new times." if "start" in kwargs or "end" in kwargs else ""
    if not _confirm(args, f"Change maintenance window #{args.maintenance_id}?{note}"):
        return 2
    action = client.update_maintenance(args.maintenance_id, **kwargs)
    _emit(output, action.raw, [str(action.maintenance_id)], lambda: _print_maintenance_action(action, color))
    return 0


def _maintenance_simple(method: str, question: str):
    def handler(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
        if not _confirm(args, question.format(id=args.maintenance_id)):
            return 2
        action = getattr(client, method)(args.maintenance_id)
        _emit(output, action.raw, [str(action.maintenance_id)], lambda: _print_maintenance_action(action, color))
        return 0
    return handler


def cmd_maintenance_extend(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    if not _confirm(args, f"Extend maintenance window #{args.maintenance_id} by {args.hours:g} hour(s)? "
                          "The affected workspaces are emailed."):
        return 2
    action = client.extend_maintenance(args.maintenance_id, hours=args.hours, reason=args.reason,
                                       description=args.description or "")
    _emit(output, action.raw, [str(action.maintenance_id)], lambda: _print_maintenance_action(action, color))
    return 0


def _print_listing(result: ListingResult, color: bool) -> None:
    _kv([("machine", result.machine_id), ("listed", fmt.yes_no(result.listed)),
         ("accepted", fmt.yes_no(result.accepted))])
    if not result.listed:
        print(fmt.paint("New pods aren't placed on it until you list it again.", "dim", color))


# Old command names that still work until 2.0: old name -> (new name, what the command does). Their names read like
# a look at something (a list, reading messages), so a call by the old name says what it did on stderr; stdout, the
# exit code and -o json/name are unchanged.
_RENAMED = {
    "machine-list": ("machine-list-for-rent", "puts the machine up for rent"),
    "host-messages-read": ("host-messages-mark-read", "marks the messages read without showing them"),
}


def _renamed(old: str, handler: Callable[..., int]) -> Callable[..., int]:
    new, what = _RENAMED[old]

    def run(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
        print(f"Note: `meshive {old}` {what}; it is now `meshive {new}`. The old name is removed in 2.0.",
              file=sys.stderr)
        return handler(client, args, output, color)

    return run


def cmd_machine_list(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # Listing only lets new pods in, so it doesn't ask (as in the console); the check gives the refusal first.
    check = client.check_listing(args.machine_id)
    if check.listed:
        _emit(output, check.raw, [check.machine_id],
              lambda: print(fmt.clean(f"Machine {check.machine_id or args.machine_id} is already listed.")))
        return 0
    if not check.listable:
        why = ": ".join(part for part in (check.title, check.reason) if part) or "the server gave no reason"
        print(fmt.clean(f"Error: machine {args.machine_id} can't be listed. {why}"), file=sys.stderr)
        return 1
    result = client.set_machine_listing(args.machine_id, True)
    _emit(output, result.raw, [result.machine_id], lambda: _print_listing(result, color))
    return 0


def cmd_machine_unlist(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    machine = client.get_machine(args.machine_id)
    clients = getattr(machine, "clients", None) or MachineClients()
    running = sum(1 for p in clients.pods if p.status.lower() == "running")
    question = (f"Unlist machine '{machine.name or args.machine_id}'? New pods can't be placed on it and stopped pods "
                f"can't start on it again until you list it; the {running} running pod(s) keep running.")
    if not _confirm(args, fmt.clean(question)):
        return 2
    result = client.set_machine_listing(args.machine_id, False)
    _emit(output, result.raw, [result.machine_id], lambda: _print_listing(result, color))
    return 0


def cmd_machine_retry(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # The console's Retry buttons don't ask either. A setup step the agent runs reboots the machine first.
    result = client.retry_port_check(args.machine_id) if args.ports else client.retry_machine_setup(args.machine_id)
    _emit(output, result.raw, [result.machine_id], lambda: _kv([
        ("machine", result.machine_id or args.machine_id), ("check", result.check or ("ports" if args.ports else "setup")),
        ("accepted", fmt.yes_no(result.accepted)), ("message", result.message or "-")]))
    return 0


def _print_machine_delete_check(check: MachineDeleteCheck, color: bool) -> None:
    pods = f"{check.pod_count}" + (f" ({check.serving_replica_count} serverless replica(s))"
                                   if check.serving_replica_count else "")
    _kv([("machine", f"{check.name} ({check.machine_id})" if check.name else check.machine_id),
         ("removal", "after a grace period" if check.mode == "grace_period" else "now"),
         ("pods of others", pods), ("volumes of others", str(check.pv_count)),
         ("workspaces", str(check.workspace_count)),
         ("maintenance", f"{check.pending_maintenance_count} unfinished window(s), cancelled")])


def _print_machine_deleted(deleted: MachineDeleted, color: bool) -> None:
    pairs = [("machine", deleted.machine_id), ("accepted", fmt.yes_no(deleted.accepted)),
             ("removal", "after a grace period" if deleted.mode == "grace_period" else "started")]
    if deleted.grace_ends_at:
        pairs.append(("grace ends", fmt.utc_time(deleted.grace_ends_at)))
    if deleted.cancelled_maintenance_count:
        pairs.append(("cancelled windows", str(deleted.cancelled_maintenance_count)))
    _kv(pairs)


def _confirm_typed(args: argparse.Namespace, expected: str) -> bool:
    """Like _confirm, but the person types `expected` (the machine ID) instead of y — as the console asks."""
    if getattr(args, "yes", False):
        return True
    if not sys.stdin.isatty():
        print("Error: this command needs confirmation. Re-run with --yes to confirm.", file=sys.stderr)
        return False
    try:
        sys.stdout.flush()
    except OSError:
        pass
    print(f"Type the machine ID ({expected}) to remove it: ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip() == expected:
        return True
    print("Not removed: the ID didn't match.", file=sys.stderr)
    return False


def cmd_machine_delete(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    check = client.check_machine_delete(args.machine_id)
    label = check.name or check.machine_id or args.machine_id
    if check.already_deleting:
        # Before any question: --yes can't get past this.
        print(fmt.clean(f"Error: machine '{label}' is already being removed."), file=sys.stderr)
        return 1
    if output == "table":
        _print_machine_delete_check(check, color)
    if check.mode == "grace_period":
        print(fmt.clean(f"{check.pod_count} pod(s) and {check.pv_count} volume(s) of other users are on this machine: a "
                        f"{check.grace_hours}-hour grace period starts and their workspaces are emailed. After it, "
                        "what is left is removed by force and data on local volumes is lost."), file=sys.stderr)
    print("Keep the machine on and its agent running until the removal finishes. This can't be undone.",
          file=sys.stderr)
    if not _confirm_typed(args, check.machine_id or args.machine_id):
        return 2
    deleted = client.delete_machine(args.machine_id)
    _emit(output, deleted.raw, [deleted.machine_id], lambda: _print_machine_deleted(deleted, color))
    return 0


def cmd_host_message_send(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # "All" or " ALL " means every workspace too: send the server the lower-case "all" it expects.
    to = "all" if args.to.strip().lower() == "all" else args.to
    target = "every workspace using the machine now" if to == "all" else f"workspace {to}"
    if not _confirm(args, fmt.clean(f"Send '{args.title}' from machine {args.machine_id} to {target}? "
                                    "They are notified by email.")):
        return 2
    sent = client.send_host_message(args.machine_id, to=to, title=args.title, content=args.content or "")
    _emit(output, sent.raw, [str(i) for i in sent.message_ids], lambda: _kv([
        ("machine", sent.machine_id or args.machine_id), ("to", sent.to or to),
        ("messages", ", ".join(str(i) for i in sent.message_ids) or "-"), ("accepted", fmt.yes_no(sent.accepted))]))
    return 0


def cmd_host_messages_read(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # Only your own inbox flag changes, so it doesn't ask.
    result = client.mark_host_messages_read(args.machine_id, args.message_ids)
    _emit(output, result.raw, [str(result.marked)], lambda: _kv([
        ("machine", result.machine_id or args.machine_id), ("marked read", str(result.marked))]))
    return 0


def cmd_feedback(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Sends a bug report, idea or complaint to the Meshive team."""
    kind = f" ({args.kind})" if args.kind else ""
    if not _confirm(args, fmt.clean(f"Send this{kind} to the Meshive team? \"{args.summary}\"")):
        return 2
    sent = client.send_feedback(args.summary, kind=args.kind, details=args.details)
    _emit(output, sent.raw, [], lambda: print("Sent. The Meshive team reviews every report."))
    return 0


_CREDENTIAL_LABELS = {"ssh": "SSH login (a shell on the machine itself)",
                      "ipmi": "IPMI login (out-of-band power and console)", "grafana": "Grafana dashboard login"}


def cmd_machine_credentials(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Prints the login — does not connect for you."""
    kind = "ssh" if args.ssh else "ipmi" if args.ipmi else "grafana"
    print(fmt.clean(f"This prints machine {args.machine_id}'s {_CREDENTIAL_LABELS[kind]}, password included, and "
                    "emails the account owner."), file=sys.stderr)
    if not _confirm(args, f"Reveal the {kind} credentials of machine {args.machine_id}?"):
        return 2
    creds = client.reveal_machine_credentials(args.machine_id, kind)
    ssh, ipmi, grafana = creds.ssh, creds.ipmi, creds.grafana
    if ssh is not None:
        ids = [ssh.command]
    elif grafana is not None:
        ids = [grafana.url]
    else:
        ids = [ipmi.username or ""] if ipmi is not None else []

    def show() -> None:
        if ssh is not None:
            _kv([("command", ssh.command or "-"), ("host", ssh.host or "-"), ("port", str(ssh.port)),
                 ("username", ssh.username or "-"), ("password", ssh.password or "-"),
                 ("verified", fmt.yes_no(ssh.is_verified))])
        elif ipmi is not None:
            _kv([("username", ipmi.username or "-"), ("password", ipmi.password or "-"), ("status", ipmi.status or "-")])
        elif grafana is not None:
            _kv([("url", grafana.url or "-"), ("username", grafana.username or "-"),
                 ("password", grafana.password or "-")])
        print(fmt.paint("Keep it to yourself: don't paste it into files, commits or chats.", "dim", color))

    _emit(output, creds.raw, ids, show)
    return 0


def cmd_host_install(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    """Prints the install command — does not run it for you."""
    agent = "storage" if args.storage else "compute"
    print("For about 10 minutes the install command registers machines to your account. Run it only on the machine "
          "you mean to add, as root, and share it with no one. The account owner is emailed.", file=sys.stderr)
    if not _confirm(args, f"Get an install command for a new {agent} machine?"):
        return 2
    install = client.issue_install_command(agent)

    def show() -> None:
        _kv([("agent", install.agent_type or agent),
             ("expires", fmt.relative_time(install.expires_at) if install.expires_at else "-"),
             ("command", install.command)])
        print(fmt.paint("Run it as root on the new machine. It shows up in `meshive machines` once its agent "
                        "connects.", "dim", color))

    _emit(output, install.raw, [install.command], show)
    return 0


# =============================================================================
# Monthly spending limit: limits [show|set|remove]
# =============================================================================

def _limit_line(limit: Any) -> str:
    if limit is None:
        return "not set"
    return f"{fmt.money(limit.monthly_limit)} a month, " + ("stops at the limit" if limit.stop_at_limit
                                                          else "emails only (nothing stops)")


def _print_spending_limit(state: Any, color: bool) -> None:
    percent = "" if state.percent is None else f" ({state.percent}%)"
    if isinstance(state, WorkspaceSpendingLimit):
        pairs = [("workspace", f"{state.workspace_name} ({state.namespace_name})"),
                 ("billing user", state.billing_user or "-"), ("limit", _limit_line(state.limit)),
                 ("spent this month", fmt.money(state.spent_this_month) + percent)]
        if state.account is not None:
            account = state.account
            pairs.append(("account limit", f"{fmt.money(account.monthly_limit)} a month, spent "
                                           f"{fmt.money(account.spent_this_month)}"
                                           + ("" if account.percent is None else f" ({account.percent}%)")))
        pairs.append(("you can change it", fmt.yes_no(state.can_edit)))
        if state.blocked is not None:
            which = "this space's limit" if state.blocked.scope == "workspace" else "the account limit"
            pairs.append(("blocked", f"yes, {which} is reached: new pods, tasks and servings are refused"))
    else:
        pairs = [("limit", _limit_line(state.limit)), ("spent this month", fmt.money(state.spent_this_month) + percent),
                 ("blocked", "yes: new pods, tasks and servings are refused" if state.blocked else "no")]
    pairs.append(("resets", fmt.utc_time(state.resets_at)))
    if not state.enabled:
        pairs.append(("note", "Spending limits are turned off on this server, so nothing is enforced."))
    _kv(pairs)
    if not isinstance(state, WorkspaceSpendingLimit) and state.by_workspace:
        print()
        fmt.render_table(["WORKSPACE", "SPENT THIS MONTH"],
                         [[w.workspace_name + (" (Personal)" if w.is_personal else ""), fmt.money(w.spent)]
                          for w in state.by_workspace], aligns=["l", "r"], enabled=color)
    if state.limit is not None:
        print(fmt.paint("At 100% with the stop on, running pods stop (files are kept), servings pause, running tasks "
                        "stop, and new ones are refused until the month resets or the limit is raised. Storage keeps "
                        "billing; nothing is deleted.", "dim", color))


def cmd_limits(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    action = args.action or "show"
    where = args.workspace
    if action != "set" and (args.monthly is not None or args.email_only):
        print("Error: --monthly and --email-only belong to `meshive limits set`.", file=sys.stderr)
        return 2
    if action == "show":
        state = client.get_spending_limit(where)
    elif action == "set":
        if args.monthly is None:
            print("Error: `meshive limits set` needs --monthly AMOUNT (USD).", file=sys.stderr)
            return 2
        stop = not args.email_only
        _write_body.spending_limit_body(args.monthly, stop)            # a bad amount is a usage error before any request
        current = client.get_spending_limit(where)
        if stop and current.enabled:
            try:
                over = Decimal(current.spent_this_month or "0") >= Decimal(str(args.monthly))
            except InvalidOperation:
                over = False
            if over:
                print(fmt.clean(
                    f"This month's spend ({fmt.money(current.spent_this_month)}) is already at or over "
                    f"{fmt.money(args.monthly)}: running pods and tasks stop and servings pause right away, and new "
                    "ones are refused until the month resets or the limit is raised."), file=sys.stderr)
                if not _confirm(args, "Set this limit?"):
                    return 2
        state = client.set_spending_limit(args.monthly, stop_at_limit=stop, workspace=where)
    else:
        current = client.get_spending_limit(where)
        if current.limit is None:
            _emit(output, current.raw, [], lambda: print("No limit is set."))
            return 0
        if not _confirm(args, "Remove the monthly limit? Nothing it already stopped starts again by itself."):
            return 2
        state = client.remove_spending_limit(where)
    _emit(output, state.raw, [state.limit.monthly_limit] if state.limit else [],
          lambda: _print_spending_limit(state, color))
    return 0


# =============================================================================
# Parser
# =============================================================================

def _same_name(name: str | None, given: Any) -> bool:
    """Whether a name is the one given: case and surrounding spaces don't count, as on the server."""
    return isinstance(given, str) and (name or "").strip().lower() == given.strip().lower()


def _in(parser: argparse.ArgumentParser) -> None:
    """For commands that take one resource: where to look its name up. An ID needs no workspace."""
    parser.add_argument("-w", "--workspace", default=None, metavar="WORKSPACE",
                        help="Workspace the name is in (default: your Personal space). Not needed with an ID.")


def _where(args: argparse.Namespace) -> dict[str, str]:
    workspace = getattr(args, "workspace", None)
    return {"workspace": workspace} if workspace else {}


def _yes(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-y", "--yes", action="store_true", help="Do not ask for confirmation.")


def add_parsers(sub: argparse._SubParsersAction, common: argparse.ArgumentParser) -> None:
    # --- workspaces ---
    p = sub.add_parser("workspace-create", parents=[common],
                       help="Create a workspace (free by itself; pods, storage and tasks in it are billed as usual).")
    p.add_argument("name", nargs="?", default=None,
                   help="Workspace name: unique among yours, up to 63 characters. "
                        "Leave it out and one is generated.")
    p.add_argument("--estimate", action="store_true", help="Only check the name and show the estimate; create nothing.")
    p.add_argument("--wait", action="store_true",
                   help="After creating, wait until the workspace is running (pods and tasks are refused before that).")
    p.add_argument("--wait-timeout", type=float, default=180.0, metavar="SECONDS",
                   help="Give up waiting after this long (default: 180).")
    p = sub.add_parser("workspace-update", parents=[common],
                       help="Rename a workspace (shows the current and new name first).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("--name", required=True, help="New name: unique among yours, up to 63 characters.")
    p.add_argument("--estimate", action="store_true", help="Only check the name and show the change; rename nothing.")
    _yes(p)
    p = sub.add_parser("workspace-delete", parents=[common],
                       help="Delete an empty workspace. One that still holds anything is refused (exit 1).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("--check", action="store_true",
                   help="Only show whether it can be deleted and what is left in it (exit 0 if it can, 1 if not).")
    _yes(p)

    # --- pods ---
    p = sub.add_parser("pod-create", parents=[common], help="Create a pod (shows the estimate first).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("name", help="Pod name (label; unique per workspace).")
    p.add_argument("--template", type=fmt.ref, required=True, metavar="TEMPLATE",
                   help="Template name, image or ID (see `meshive templates`).")
    p.add_argument("--gpu", default=None, metavar="MODEL", help="GPU model from `meshive gpus`. Omit for a CPU pod.")
    p.add_argument("--gpu-count", type=int, default=1, metavar="N")
    p.add_argument("--vram", type=int, default=None, metavar="GB", help="VRAM tier when a model comes in several.")
    p.add_argument("--spot", action="store_true", help="Spot (preemptible) rental instead of on-demand.")
    p.add_argument("--vcpu", type=int, default=None, metavar="N",
                   help="vCPU (default: recommended for the GPU; 8 for a CPU pod). Values the console offers.")
    p.add_argument("--ram", type=int, default=None, metavar="GiB",
                   help="RAM in GiB (default: recommended; 4 GiB per vCPU for a CPU pod). Values the console offers.")
    p.add_argument("--cpu-line", default=None, metavar="LINE",
                   help="CPU pods only: the CPU line to run on, from `meshive cpus` (default: the cheapest that fits).")
    p.add_argument("--min-cuda", default=None, metavar="VERSION",
                   help="GPU pods only: run only on machines whose GPU driver supports this CUDA version or later, "
                        "e.g. 12.8 (see the CUDA column of `meshive gpus`).")
    p.add_argument("--volume", action="append", metavar="STORAGE:/mount",
                   help="Attach an existing network storage (repeatable).")
    p.add_argument("--local-volume", action="append", metavar="NAME:/PATH:SIZE_GB[:encrypted]",
                   help="Create local storage on the pod's machine together with the pod (repeatable); "
                        "not available for spot pods. It stays there and stays billed after the pod is deleted, unless "
                        "`meshive pod-delete --delete-local-storage` names it.")
    p.add_argument("--env", action="append", metavar="KEY=VALUE", help="Environment variable (repeatable).")
    p.add_argument("--secret", action="append", metavar="KEY", help="Mark an --env key as secret (repeatable).")
    p.add_argument("--port", action="append", metavar="PORT[:NAME[:internal]]",
                   help="Open a port the template doesn't (repeatable). To change one it opens, use --template-port.")
    p.add_argument("--no-lock", action="store_true",
                   help="Create the pod's public ports unlocked: anyone with the URL gets through. By default they "
                        "are locked, so only workspace members signed in to the console and programs with an access "
                        "key (`meshive port-key-create`) get through; a port the template opens follows the template "
                        "author's choice when there is one.")
    p.add_argument("--lock-port", action="append", type=int, metavar="PORT",
                   help="Lock this port whatever the default says (repeatable).")
    p.add_argument("--unlock-port", action="append", type=int, metavar="PORT",
                   help="Leave this one port unlocked (repeatable); the others stay locked.")
    p.add_argument("--template-port", action="append", metavar="PORT[:NAME][:NEW_PORT][:internal|external]",
                   help="Change a port the template opens (repeatable), as the console's deploy screen does. PORT is "
                        "its current number; the other fields are positional and an empty one keeps the template's "
                        "value: 8080:ide renames it, 8080::8443 gives it the number 8443, 8080:::internal hides it, "
                        "8080:ide:8443:external does all three. Template ports can't be removed.")
    # Without changing dest it overwrites args.command, which holds the subcommand name, and the command disappears.
    p.add_argument("--command", dest="overwrite_command", default=None, help="Override the template command.")
    p.add_argument("--region", default=None, metavar="CODE", help="Deprecated and ignored; pods are placed without a region.")
    p.add_argument("--internet-premium", action="store_true")
    p.add_argument("--uptime-premium", action="store_true")
    p.add_argument("--cpu-premium", action="store_true")
    p.add_argument("--max-price", default=None, metavar="USD", help="Cap the final compute USD/hour rate; storage/Asset Hub charges are separate.")
    p.add_argument("--input-asset", action="append", dest="pod_input_asset", metavar="ASSET_ID[=DIR]",
                   help="Attach an Asset Hub asset (repeatable); default place /inputs/<name> or the template's path.")
    p.add_argument("--watch", action="append", metavar="PATH",
                   help="Upload new files in this folder as assets (repeatable); not a folder on network storage. See "
                        "`meshive pod-watch`.")
    p.add_argument("--watch-off", action="append", metavar="PATH",
                   help="Turn off one of the template's watched folders from the start (repeatable), as the console's "
                        "create screen does; `meshive pod-watch --on` turns it back on.")
    p.add_argument("--watch-move", action="append", metavar="PATH=NEW_PATH",
                   help="Move one of the template's output folders to another path (repeatable); $MESHIVE_SYS_OUTPUT_DIR "
                        "and its storage follow.")
    p.add_argument("--model-set", default=None, metavar="SLUG",
                   help="Start the pod with this model set (see `meshive model-sets`). Its files are checked and linked "
                        "first, which can take several minutes, and downloaded when the pod starts; the pod is billed "
                        "while they download.")
    p.add_argument("--hf-token", type=fmt.ref, default=None, metavar="NAME",
                   help="Quick Deploy templates whose model set is gated on Hugging Face: a token ID from "
                        "`meshive hf-tokens` whose account accepted the model's license. The files download with it.")
    timer = p.add_mutually_exclusive_group()
    timer.add_argument("--stop-after", default=None, metavar="DURATION",
                       help="Auto-stop: stop the pod this long after it starts running (30m, 2h, 1h30m, 1d), as "
                            "`meshive pod-stop` would. For this run only.")
    timer.add_argument("--stop-at", default=None, metavar="TIME",
                       help="Auto-stop: stop the pod at this time: HH:MM (the next time this computer's clock shows "
                            "it), or a date and time such as 2026-12-18T01:00 (this computer's time zone unless it "
                            "has an offset). For this run only.")
    p.add_argument("--idle-stop", default=None, metavar="DURATION",
                   help="Auto-stop: stop the pod after this long with no GPU, CPU, disk or network use (typing in a "
                        "terminal doesn't count). Kept across runs; `meshive pod-auto-stop` changes it.")
    p.add_argument("--estimate", action="store_true", help="Only show the estimate; create nothing.")
    p.add_argument("--wait", default=None, metavar="STATUS",
                   help="After creating, wait until the pod reaches STATUS (e.g. running); a failed creation ends the "
                        "wait with the reason.")
    p.add_argument("--wait-timeout", type=float, default=600.0, metavar="SECONDS")
    _yes(p)

    p = sub.add_parser("pod-update", parents=[common],
                       help="Change a pod: name, template, hardware, environment, ports, command or storage "
                            "(shows the changes and the new price first).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("pod_name", help="Pod name or ID.")
    p.add_argument("--name", default=None, help="New name (label).")
    p.add_argument("--template", type=fmt.ref, default=None, metavar="TEMPLATE", help="Move the pod to another template; its variables, ports and command start from it.")
    p.add_argument("--rental", choices=["demand", "spot"], default=None, help="Change the rental type.")
    p.add_argument("--gpu", default=None, metavar="MODEL", help="GPU model from `meshive gpus`.")
    p.add_argument("--gpu-count", type=int, default=None, metavar="N")
    p.add_argument("--vram", type=int, default=None, metavar="GB", help="VRAM tier when a model comes in several.")
    p.add_argument("--vcpu", type=int, default=None, metavar="N", help="vCPU (values the console offers).")
    p.add_argument("--ram", type=int, default=None, metavar="GiB", help="RAM in GiB (values the console offers).")
    p.add_argument("--cpu-line", default=None, metavar="LINE", help="CPU pods only: the CPU line, from `meshive cpus`.")
    p.add_argument("--env", action="append", metavar="KEY=VALUE", help="Set or add an environment variable (repeatable).")
    p.add_argument("--secret", action="append", metavar="KEY", help="Mark an --env key as secret (repeatable).")
    p.add_argument("--remove-env", action="append", metavar="KEY",
                   help="Remove an environment variable you added (repeatable); the template's can't be removed.")
    p.add_argument("--port", action="append", metavar="PORT[:NAME[:internal]]",
                   help="Open a new port (repeatable). A public one is locked, as in `pod-create`, unless --no-lock "
                        "or --unlock-port says otherwise.")
    p.add_argument("--no-lock", action="store_true",
                   help="Leave the ports this change newly makes public unlocked: anyone with the URL gets through. "
                        "By default they are locked — a new public port (--port), an internal port it exposes "
                        "(--template-port …:external) and, with --template, the public ports the new template adds. "
                        "Ports that are public already keep their lock either way.")
    p.add_argument("--lock-port", action="append", type=int, metavar="PORT",
                   help="Lock this port (repeatable). On a port the pod already exposes it only switches the lock, "
                        "without a restart, like `meshive port-lock`.")
    p.add_argument("--unlock-port", action="append", type=int, metavar="PORT",
                   help="Unlock this port, or leave it unlocked (repeatable): anyone with the URL gets through.")
    p.add_argument("--template-port", action="append", metavar="PORT[:NAME][:NEW_PORT][:internal|external]",
                   help="Rename, renumber, expose or hide a current port (repeatable), as in `pod-create`.")
    p.add_argument("--remove-port", action="append", type=int, metavar="PORT",
                   help="Close a port you opened (repeatable); the template's can't be removed.")
    p.add_argument("--command", dest="overwrite_command", default=None,
                   help='Replace the command; --command "" goes back to the template\'s command.')
    p.add_argument("--volume", action="append", metavar="STORAGE:/mount",
                   help="Attach existing storage (repeatable): network storage, or local storage on the pod's machine.")
    p.add_argument("--local-volume", action="append", metavar="NAME:/PATH:SIZE_GB[:encrypted]",
                   help="Create local storage on the pod's machine and attach it (repeatable); not for spot pods. It "
                        "stays billed until it is deleted, also after the pod is.")
    p.add_argument("--detach", action="append", metavar="STORAGE", help="Detach a storage (repeatable); its data stays.")
    p.add_argument("--allow-node-migration", action="store_true",
                   help="Let the pod move to another machine when its machine can't fit the change. A move "
                        "deletes files; see --allow-data-loss.")
    p.add_argument("--allow-data-loss", action="store_true",
                   help="Separately consent to permanent loss of the pod's scratch disk and its template's folders "
                        "(outputs, models...) if the pod moves.")
    p.add_argument("--drop-watched-folder", action="append", metavar="PATH",
                   help="Agree that the change removes this watched folder (repeatable); the error names them.")
    p.add_argument("--enable-folder-saving", action="store_true",
                   help="Add the uploader to an older pod so its folders can be watched (needs storage; a running "
                        "pod restarts). `meshive pod-watch` shows whether a pod needs it.")
    p.add_argument("--max-price", default=None, metavar="USD", help="Cap the new compute USD/hour rate.")
    p.add_argument("--estimate", action="store_true", help="Only show the changes and the new price; change nothing.")
    _yes(p)

    for name, help_text in (("pod-stop", "Stop a pod (pod billing stops; storage billing continues), or cancel a start that is "
                                         "waiting for a machine."),
                            ("pod-start", "Start a stopped pod (billing resumes)."),
                            ("pod-restart", "Restart a pod."),
                            ("pod-delete", "Delete a pod.")):
        p = sub.add_parser(name, parents=[common], help=help_text)
        p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
        p.add_argument("pod_name", help="Pod name or ID.")
        if name == "pod-start":
            p.add_argument("--placement", default=None, metavar="PLACEMENT",
                           help="same_node, any_node, wait_same_node or wait_any_node. wait_* keeps the pod waiting "
                                "until capacity frees up; any_node and wait_any_node may move it to another node, which "
                                "permanently deletes the pod's scratch disk and its template's folders (outputs, "
                                "models...). Without it the server picks what the "
                                "console would (same_node, or wait_same_node when its node has no room now; any_node or "
                                "wait_any_node when its node can no longer run it) and the output shows which.")
            p.add_argument("--any-node", action="store_true", help="Short for --placement any_node.")
            p.add_argument("--allow-data-loss", action="store_true",
                           help="Separately consent to permanent loss of the pod's scratch disk and its template's "
                                "folders (outputs, models...) for this pod's migration.")
            _yes(p)
        if name == "pod-delete":
            p.add_argument("--delete-local-storage", action="append", metavar="STORAGE",
                           help="Also delete this attached local (hostPath) storage (repeatable).")
            _yes(p)
    p = sub.add_parser("pod-auto-stop", parents=[common],
                       help="Show, set or turn off a pod's auto-stop: it stops the pod as `meshive pod-stop` does "
                            "(volumes stay, compute billing ends), with a 2-minute warning first. With both stops on, "
                            "the first one to come stops it. No restart.",
                       epilog="Without options it shows the pod's auto-stop. Options left out stay as they are.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("pod_name", help="Pod name or ID.")
    timer = p.add_mutually_exclusive_group()
    timer.add_argument("--stop-after", default=None, metavar="DURATION",
                       help="Time stop: stop the pod this long from now, or from when it starts running if it isn't "
                            "running yet (30m, 2h, 1h30m, 1d). For this run only: stopping or starting the pod clears "
                            "it, and a stopped pod can't take one (right after pod-start, wait until `meshive pod` no "
                            "longer says stopped).")
    timer.add_argument("--stop-at", default=None, metavar="TIME",
                       help="Time stop at this time: HH:MM (the next time this computer's clock shows it), or a date "
                            "and time such as 2026-12-18T01:00 (this computer's time zone unless it has an offset).")
    timer.add_argument("--timer-off", action="store_true", help="Turn the time stop off.")
    idle = p.add_mutually_exclusive_group()
    idle.add_argument("--idle-stop", default=None, metavar="DURATION",
                      help="Idle stop: stop the pod after this long with no GPU, CPU, disk or network use (typing in "
                           "a terminal doesn't count). Kept across runs.")
    idle.add_argument("--idle-off", action="store_true", help="Turn the idle stop off.")
    p.add_argument("--off", action="store_true", help="Turn both stops off.")
    p = sub.add_parser("pod-keep-running", parents=[common],
                       help="Postpone a running pod's auto-stop, as the console's Keep running button does: the time "
                            "stop comes later, and the idle stop counts idle time again from now.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("pod_name", help="Pod name or ID.")
    p.add_argument("--for", dest="postpone", default="1h", metavar="DURATION",
                   help="How much later the time stop comes (default: 1h).")
    p.add_argument("--only", choices=list(_write_body.AUTO_STOP_KINDS), default=None,
                   help="Postpone only the time stop (timer) or only the idle stop (idle). Default: both.")

    # --- storages ---
    p = sub.add_parser("ssh", parents=[common],
                       help="SSH into a pod. When your account has an SSH key and the pod takes keys, runs ssh with "
                            "your key (a command after -- runs on the pod, and ssh's exit code is returned). "
                            "Otherwise, and with --password, prints a one-time SSH command and password "
                            "(read & write key).",
                       epilog="A command to run on the pod goes after -- (needs an SSH key): "
                              "meshive ssh WS POD -- ls -la. With your key, ssh trusts only the host keys Meshive "
                              "reports for the pod (kept in ~/.ssh/meshive_known_hosts), so it doesn't ask whether to "
                              "trust the host.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID.")
    # No COMMAND positional: main() takes the words after `--` as the command before parsing, so a stray word
    # without `--` stays a usage error instead of running on the pod.
    p.set_defaults(cmd=[])
    p.add_argument("--password", action="store_true",
                   help="Print a one-time SSH command and password, even when your SSH key would work.")
    p = sub.add_parser("ssh-key", parents=[common],
                       help="Manage the SSH public keys of your account: list, add [FILE|-] (default: "
                            "~/.ssh/id_ed25519.pub, id_ecdsa.pub or id_rsa.pub; - reads standard input), remove ID. "
                            "A registered key opens a shell in every pod your account can open one in.")
    p.add_argument("action", choices=["list", "add", "remove"])
    p.add_argument("target", nargs="?", metavar="FILE|ID",
                   help="add: the public key file, or - for standard input. remove: the key ID.")
    p.add_argument("--name", default=None, help="add: a name for the key (default: the key's comment).")
    _yes(p)
    p = sub.add_parser("ssh-config", parents=[common],
                       help="Write SSH config Host blocks for a pod (for ssh, scp and VS Code Remote-SSH) into "
                            "~/.ssh/meshive_config, and add `Include meshive_config` at the top of ~/.ssh/config if "
                            "it isn't there (asks first if you have that file). The pod's host keys go into "
                            "~/.ssh/meshive_known_hosts, and the block trusts only those.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID.")
    _yes(p)
    p = sub.add_parser("cp", parents=[common],
                       help="Copy files between this computer and a pod with scp over your SSH key (sftp when this "
                            "computer's scp is older than OpenSSH 8.7). The pod side is POD:PATH, or "
                            "WORKSPACE/POD:PATH outside your Personal space. Exits with scp's exit code.",
                       epilog="Examples: meshive cp ./data.tar research/train-1:/workspace/ ; "
                              "meshive cp -r research/train-1:/workspace/out ./ ; "
                              "meshive cp train-1:/workspace/model.safetensors . (Personal space). "
                              "A local path with a `:` is written ./name. Needs an SSH key on your account "
                              "(`meshive ssh-key add`). The host is checked against the keys Meshive reports "
                              "(~/.ssh/meshive_known_hosts), so nothing asks whether to trust it.")
    p.add_argument("paths", nargs="+", metavar="PATH",
                   help="SOURCE... DESTINATION. One side is this computer, the other one pod.")
    p.add_argument("-r", "--recursive", action="store_true", help="Copy folders with everything in them.")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the scp (or sftp) command instead of running it. The pod's host keys are still "
                        "written to ~/.ssh/meshive_known_hosts, so the command works as printed.")
    p = sub.add_parser("pod-exec", parents=[common],
                       help="Run a command in a running pod (read & write key). Exits with the command's exit code.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID.")
    p.add_argument("cmd", nargs=argparse.REMAINDER, metavar="COMMAND",
                   help="The command, after --. One quoted argument keeps pipes and redirects: -- 'ls /work | head'.")
    p.add_argument("--max-seconds", type=int, default=20, metavar="N", help="Stop it after N seconds (1..25).")
    p.add_argument("--background", action="store_true",
                   help="Start it detached and print a run id (for renders, training and other long work).")
    p = sub.add_parser("pod-exec-status", parents=[common], help="Show a background command started with pod-exec.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID."); p.add_argument("run_id")
    p.add_argument("--tail", type=int, default=100, metavar="N", help="Last N lines of its output (1..1000).")
    p.add_argument("--wait", action="store_true", help="Keep checking until it ends; exit with its exit code.")
    p.add_argument("--interval", type=float, default=10.0, metavar="SECONDS", help="Seconds between checks with --wait.")
    for name, help_text in (
            ("port-lock", "Lock a public port of a pod: only workspace members signed in to the console and "
                         "programs with an access key get through. No restart."),
            ("port-unlock", "Unlock a public port of a pod: anyone with the URL gets through. No restart.")):
        p = sub.add_parser(name, parents=[common], help=help_text)
        p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
        p.add_argument("pod_name", help="Pod name or ID.")
        p.add_argument("port", type=int, help="Port number, as `meshive pod` lists it.")
        p.add_argument("--no-wait", action="store_true",
                       help="Don't wait until the choice is in effect (by default it waits up to 60 seconds).")
        if name == "port-unlock":
            _yes(p)
    p = sub.add_parser("port-preflight", parents=[common],
                       help="Let CORS preflight requests (OPTIONS) to a locked port reach the app without a key (on), "
                            "or not (off, the default). Other requests still need a key. No restart.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("pod_name", help="Pod name or ID.")
    p.add_argument("port", type=int, help="Port number, as `meshive pod` lists it.")
    p.add_argument("setting", choices=["on", "off"], help="on asks first (unless --yes); off doesn't ask.")
    _yes(p)
    p = sub.add_parser("pod-browser-sessions-revoke", parents=[common],
                       help="Sign out the browser sessions on a pod's locked ports (browser cookies only; access "
                            "keys and open connections are not affected). Members enter again through the console.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("pod_name", help="Pod name or ID.")
    _yes(p)
    p = sub.add_parser("workspace-browser-sessions-revoke", parents=[common],
                       help="Sign out the browser sessions on the locked ports of every pod in a workspace (browser "
                            "cookies only; access keys and open connections are not affected).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    _yes(p)
    p = sub.add_parser("port-keys", parents=[common],
                       help="List the access keys of a locked port (names and first characters, never the values). "
                            "LAST USED is updated every few minutes.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID."); p.add_argument("port", type=int)
    p = sub.add_parser("port-key-create", parents=[common],
                       help="Create an access key for a locked port and print its value once (read & write key). "
                            "With -o name only the value is printed.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID."); p.add_argument("port", type=int)
    p.add_argument("--name", required=True, help="A label for the key, such as the program that will use it.")
    p.add_argument("--expires", default="90", metavar="DAYS",
                   help="Lifetime in days: 30, 90 (default) or 365.")
    p = sub.add_parser("port-key-roll", parents=[common],
                       help="Replace an access key's value and print the new one once; the old value keeps working "
                            "for a while so clients can be moved. A key that never expires (made in the console) "
                            "is rolled in the console.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID."); p.add_argument("port", type=int)
    p.add_argument("key_id", type=fmt.ref, help="Key name or ID, as `meshive port-keys` lists it.")
    p.add_argument("--overlap", default="1h", metavar="now|1h|24h|7d",
                   help="How long the old value keeps working (default: 1h; now stops it at once).")
    _yes(p)
    p = sub.add_parser("port-key-revoke", parents=[common],
                       help="Revoke an access key; it stops working within seconds.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID."); p.add_argument("port", type=int)
    p.add_argument("key_id", type=fmt.ref, help="Key name or ID, as `meshive port-keys` lists it.")
    _yes(p)
    p = sub.add_parser("pod-watch", parents=[common],
                       help="Show or change a running pod's watched folders (new files become assets; no restart).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID.")
    p.add_argument("--add", action="append", metavar="PATH",
                   help="Watch a new folder (repeatable). One outside the pod's storage can add a billed scratch disk; "
                        "the price is shown first.")
    p.add_argument("--include", action="append", metavar="GLOB", help="With --add: only matching files (repeatable).")
    p.add_argument("--existing", action="store_true", help="With --add: also upload files already there.")
    p.add_argument("--remove", action="append", metavar="PATH",
                   help="Stop watching a folder you added. Files already copied to the pod's scratch disk stay there.")
    p.add_argument("--on", action="append", metavar="PATH", help="Turn a folder back on.")
    p.add_argument("--off", action="append", metavar="PATH", help="Turn a folder off (template folders too).")
    _yes(p)
    p = sub.add_parser("pod-assets", parents=[common],
                       help="List a pod's input assets (its models, datasets...), or remove and add some.",
                       epilog="Without options it lists them. --remove and --add in one run are one change: all of it is "
                              "accepted, or none of it. Files you edited in the pod are kept.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("pod_name", help="Pod name or ID.")
    p.add_argument("--remove", action="append", metavar="ID",
                   help="Remove this input asset (repeatable): its ID in the list, or the asset's name. The asset stays "
                        "in Assets.")
    p.add_argument("--add", action="append", metavar="ASSET[=DIR]",
                   help="Add an asset by name or ID (repeatable), to its role's folder or to DIR directly inside it.")
    p.add_argument("--role", default=None,
                   help="With --add: which of the pod's input folders to use. Needed when the pod has several and DIR "
                        "doesn't say.")
    p.add_argument("--restart", action="store_true",
                   help="Restart a running pod once to make the change; needed when the list says an asset can be removed "
                        "only with a restart.")
    _yes(p)
    p = sub.add_parser("storage-create", parents=[common], help="Create a storage volume (shows the estimate first).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("name", help="Storage name (label).")
    p.add_argument("--size", type=int, default=None, metavar="GiB", help="Size in GiB (at least 10).")
    p.add_argument("--flexible", action="store_true",
                   help="Instead of --size: start small (10 GiB), grow as it fills and bill at the current size.")
    p.add_argument("--max-size", type=int, default=None, metavar="GiB",
                   help="With --flexible: the most it may grow to (default: no max size).")
    p.add_argument("--type", default="nfs", metavar="TYPE",
                   help="Storage type (default: nfs, network storage). Local storage is created together with a pod: "
                        "`meshive pod-create --local-volume`.")
    p.add_argument("--disk", default=None, metavar="TYPE", help="Deprecated and ignored; storage is always NVMe.")
    p.add_argument("--encrypted", action="store_true", help="At-rest encryption.")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--usage-warning", nargs="?", const=True, default=None, metavar="PERCENT",
                   help="Email a warning when the storage is more than PERCENT full (1-100; default 90), like the "
                        "console's usage warning. Servers that turn it on by default do so at 90%%. "
                        "E.g. --usage-warning 80.")
    g.add_argument("--no-usage-warning", action="store_true", help="Create it with the usage warning off.")
    p.add_argument("--region", default=None, metavar="CODE", help="Deprecated and ignored.")
    p.add_argument("--max-price", default=None, metavar="USD", help="Cap this volume's final initial USD/hour rate.")
    p.add_argument("--estimate", action="store_true", help="Only show the estimate; create nothing.")
    _yes(p)
    p = sub.add_parser("storage-delete", parents=[common], help="Delete a storage volume.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("storage_name", help="Storage name or ID.")
    _yes(p)
    p = sub.add_parser("storage-update", parents=[common],
                       help="Rename a storage, grow it, switch it between fixed and flexible size, or change its "
                            "usage warning (shows the new price first).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("storage_name", help="Storage name or ID.")
    p.add_argument("--name", default=None, help="New name (label).")
    p.add_argument("--size", type=int, default=None, metavar="GiB", help="New size in GiB (storage can only grow).")
    m = p.add_mutually_exclusive_group()
    m.add_argument("--flexible", action="store_true",
                   help="Let it grow as it fills from now on (billed at its current size).")
    m.add_argument("--fixed", action="store_true", help="Stop growing; keep the size it has now.")
    c = p.add_mutually_exclusive_group()
    c.add_argument("--max-size", type=int, default=None, metavar="GiB",
                   help="A flexible storage's max size (at least its current size).")
    c.add_argument("--no-max-size", action="store_true", help="Remove a flexible storage's max size.")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--usage-warning", nargs="?", const=True, default=None, metavar="PERCENT",
                   help="Email a warning when the storage is more than PERCENT full (1-100; default 90).")
    g.add_argument("--no-usage-warning", action="store_true", help="Turn the usage warning off.")
    p.add_argument("--estimate", action="store_true", help="Only show the new price; change nothing.")
    _yes(p)
    p = sub.add_parser("storage-connect", parents=[common],
                       help="Open a storage for SSH and SFTP and print a one-time SSH command and password.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("storage_name", help="Storage name or ID.")
    p.add_argument("--no-wait", action="store_true", help="Print the status without waiting until it is ready.")
    p.add_argument("--wait-timeout", type=float, default=300.0, metavar="SECONDS",
                   help="Give up waiting after this long (default: 300).")

    # --- servings ---
    p = sub.add_parser("serving-deploy", parents=[common], help="Deploy a registered model as a serving.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("model_id", type=fmt.ref, help="Model name or registration ID (see `meshive models`).")
    p.add_argument("--price-cap", required=True, metavar="USD", help="Per-replica hourly price cap.")
    p.add_argument("--min-replicas", type=int, default=1); p.add_argument("--max-replicas", type=int, default=3)
    p.add_argument("--no-autoscale", action="store_true",
                   help="Run a fixed number of replicas. A new serving starts at most 10; raise the count with "
                        "serving-scale once it is running.")
    p.add_argument("--max-context", type=int, default=None, metavar="TOKENS")
    p.add_argument("--share-idle", action="store_true", help="Share idle capacity (official text models only).")
    _yes(p)
    p = sub.add_parser("serving-scale", parents=[common], help="Change a serving's replica range, autoscale, or price cap.")
    p.add_argument("serving_id", type=fmt.ref, help="Serving name or ID (see `meshive servings`)."); _in(p)
    p.add_argument("--min-replicas", type=int, default=None); p.add_argument("--max-replicas", type=int, default=None)
    g = p.add_mutually_exclusive_group(); g.add_argument("--autoscale", action="store_true"); g.add_argument("--no-autoscale", action="store_true")
    p.add_argument("--price-cap", default=None, metavar="USD")
    _yes(p)
    p = sub.add_parser("serving-pause", parents=[common], help="Pause a serving."); p.add_argument("serving_id", type=fmt.ref, help="Serving name or ID (see `meshive servings`)."); _in(p)
    p = sub.add_parser("serving-resume", parents=[common], help="Resume a paused serving (billing resumes)."); p.add_argument("serving_id", type=fmt.ref, help="Serving name or ID (see `meshive servings`)."); _in(p); _yes(p)
    p = sub.add_parser("serving-delete", parents=[common], help="Delete a serving."); p.add_argument("serving_id", type=fmt.ref, help="Serving name or ID (see `meshive servings`)."); _in(p); _yes(p)

    # --- asset import ---
    p = sub.add_parser("asset-upload", parents=[common],
                       help="Upload a local file or folder as a new asset (storage is billed; big files go in parts).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("path", help="A file, or a folder to upload with everything in it.")
    p.add_argument("--name", default=None, help="Asset name (default: the file or folder name).")
    p.add_argument("--type", default=None, choices=["dataset", "model", "adapter", "checkpoint", "config", "file"])
    p = sub.add_parser("asset-import", parents=[common],
                       help="Link a Hugging Face repo, CivitAI model or file URL as an asset (no copy, no storage charge).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p.add_argument("target", help="owner/name or a huggingface.co, civitai.com or direct file URL.")
    p.add_argument("--name", default=None, help="Asset name (default: from the source).")
    p.add_argument("--type", default=None, choices=["dataset", "model", "adapter", "checkpoint", "config", "file"],
                   help="Default: model, whatever the files are.")
    p.add_argument("--revision", default=None, help="Hugging Face branch, tag or commit (default: main).")
    p.add_argument("--path", action="append", metavar="GLOB", help="Only link matching files (repeatable).")
    p.add_argument("--hf-token", type=fmt.ref, default=None, metavar="NAME", help="Token name or ID from `meshive hf-tokens`.")
    p.add_argument("--civitai-key", type=fmt.ref, default=None, metavar="NAME", help="Key name or ID from `meshive civitai-keys`.")
    p = sub.add_parser("civitai-keys", parents=[common], help="List the workspace's CivitAI keys.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")

    # --- serving models ---
    p = sub.add_parser("models", parents=[common], help="List the models registered for serving (their ID goes to serving-deploy).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p = sub.add_parser("hf-tokens", parents=[common],
                       help="List the workspace's Hugging Face tokens (for private and gated repos).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p = sub.add_parser("model-detect", parents=[common], help="Check whether a Hugging Face repo can be served (exit 1 if not).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("repo", help="Hugging Face repo, e.g. Qwen/Qwen3-0.6B.")
    p.add_argument("--hf-token", type=fmt.ref, default=None, metavar="NAME", help="Token name or ID from `meshive hf-tokens` (private repos).")
    p = sub.add_parser("model-register", parents=[common], help="Register a Hugging Face model for serving (free; it downloads when deployed).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("repo", help="Hugging Face repo, e.g. Qwen/Qwen3-0.6B.")
    p.add_argument("--name", default=None, help="Display name (default: the repo name).")
    p.add_argument("--framework", default=None, choices=["vllm"],
                   help="Serving engine. Text models run on vllm, the default and the only choice.")
    p.add_argument("--hf-token", type=fmt.ref, default=None, metavar="NAME", help="Token name or ID from `meshive hf-tokens` (private repos).")
    p.add_argument("--context", type=int, default=None, metavar="TOKENS", help="Max context (default: detected).")
    p = sub.add_parser("model-delete", parents=[common], help="Delete a model registration (not while it is deployed).")
    p.add_argument("model_id", type=fmt.ref, help="Model name or registration ID."); _in(p); _yes(p)

    # --- tasks ---
    p = sub.add_parser("task-submit", parents=[common], help="Submit a one-off task (shows the estimate first).")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("name", help="Task name.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--script", default=None, metavar="FILE", help="Python script file.")
    g.add_argument("--script-text", default=None, metavar="CODE", help="Python source inline.")
    g.add_argument("--repo", default=None, metavar="URL",
                   help="Run a file from GitHub (needs --entry): a link to a repo, branch or commit. For a private repo, "
                        "save a token as a workspace secret and add --env 'GITHUB_TOKEN={{secret:NAME}}'.")
    p.add_argument("--entry", default=None, metavar="PATH", help="Python file to run, as its path in the --repo repo.")
    p.add_argument("--repo-requirements", default=None, metavar="PATH",
                   help="requirements.txt to install, as its path in the --repo repo.")
    p.add_argument("--image", default=None, help="Container image (or use --template).")
    p.add_argument("--template", type=fmt.ref, default=None, metavar="TEMPLATE", help="Template name, image or ID.")
    p.add_argument("--requirements", default=None, metavar="FILE", help="requirements.txt file on this computer.")
    p.add_argument("--env", action="append", metavar="KEY=VALUE"); p.add_argument("--secret", action="append", metavar="KEY")
    p.add_argument("--arg", action="append", metavar="ARG", help="Command-line argument for the script (repeatable).")
    p.add_argument("--gpu", default=None, metavar="MODEL"); p.add_argument("--gpu-count", type=int, default=None, metavar="N")
    p.add_argument("--vram", type=int, default=None, metavar="GB")
    p.add_argument("--cpu-preset", default=None, metavar="PRESET", help="CPU task preset, e.g. micro-2c8g (instead of --gpu).")
    p.add_argument("--max-duration", type=int, default=3600, metavar="SECONDS", help="Hard stop (900..172800).")
    p.add_argument("--webhook", default=None, metavar="URL")
    p.add_argument("--input-asset", action="append", metavar="ASSET_ID")
    p.add_argument("--max-price", default=None, metavar="USD", help="Final compute USD/hour cap; storage and Asset Hub charges are separate.")
    p.add_argument("--output-include", action="append", metavar="GLOB",
                   help="Only upload files in /outputs matching GLOB, relative to /outputs: '*.safetensors' (any depth), "
                        "'samples/*.png' (that folder), 'checkpoints/' (every folder of that name, with its contents); "
                        "repeatable. Default: every file. "
                        "Files left out still use /outputs disk while the task runs.")
    p.add_argument("--estimate", action="store_true", help="Only show the estimate; submit nothing.")
    _yes(p)
    p = sub.add_parser("task-stop", parents=[common], help="Stop a running task. It can't be resumed, and only files already in /outputs are kept."); p.add_argument("task_id", help="Task name or ID."); _in(p)

    # --- logs ---
    p = sub.add_parser("logs", parents=[common], help="Show the last lines of a pod's logs.")
    p.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space."); p.add_argument("pod_name", help="Pod name or ID.")
    p.add_argument("--tail", type=int, default=200, metavar="N"); p.add_argument("--container", default=None)
    p.add_argument("--wait", type=float, default=None, metavar="SECONDS", help="Wait for the log watcher if the buffer is empty (0..15).")
    p = sub.add_parser("task-logs", parents=[common], help="Show the last lines of a task's logs.")
    p.add_argument("task_id", help="Task name or ID."); _in(p); p.add_argument("--tail", type=int, default=200, metavar="N")
    p.add_argument("--wait", type=float, default=None, metavar="SECONDS"); p.add_argument("--cursor", type=int, default=None)

    # --- hosting ---
    machine_help = "Machine ID. See ID column of `meshive machines`."
    window_help = "Maintenance window ID. See ID column of `meshive maintenance <machine>`."
    p = sub.add_parser("maintenance-schedule", parents=[common],
                       help="Schedule a maintenance window on a machine (shows who is emailed first).")
    p.add_argument("machine_id", help=machine_help)
    p.add_argument("--reason", required=True, help="Why — the workspaces using the machine see it in their email.")
    p.add_argument("--start", required=True, metavar="ISO",
                   help="Start, ISO 8601 (e.g. 2026-11-20T09:00:00Z). Without an offset it is UTC. A regular window "
                        "starts at least 48 hours ahead.")
    p.add_argument("--end", required=True, metavar="ISO", help="End, ISO 8601.")
    p.add_argument("--description", default=None, help="More detail for the workspaces.")
    p.add_argument("--emergency", action="store_true",
                   help="Emergency maintenance: can start sooner, but counts as downtime while a client's workload "
                        "runs on the machine.")
    p.add_argument("--estimate", action="store_true", help="Only run the checks and show who is emailed; schedule nothing.")
    _yes(p)
    p = sub.add_parser("maintenance-update", parents=[common], help="Change a maintenance window that hasn't started.")
    p.add_argument("maintenance_id", type=int, help=window_help)
    p.add_argument("--reason", default=None); p.add_argument("--description", default=None)
    p.add_argument("--start", default=None, metavar="ISO"); p.add_argument("--end", default=None, metavar="ISO")
    _yes(p)
    for name, help_text in (("maintenance-end", "End a maintenance window now (billing resumes; the machine comes "
                                                "back unlisted)."),
                            ("maintenance-cancel", "Cancel a maintenance window that hasn't started.")):
        p = sub.add_parser(name, parents=[common], help=help_text)
        p.add_argument("maintenance_id", type=int, help=window_help)
        _yes(p)
    p = sub.add_parser("maintenance-extend", parents=[common], help="Make a maintenance window in progress longer.")
    p.add_argument("maintenance_id", type=int, help=window_help)
    p.add_argument("--hours", type=float, required=True, metavar="H", help="How many hours longer.")
    p.add_argument("--reason", required=True, help="Why — the workspaces using the machine see it in their email.")
    p.add_argument("--description", default=None)
    _yes(p)
    p = sub.add_parser("machine-list-for-rent", parents=[common], aliases=["machine-list"],
                       help="Put a machine up for rent so new pods can be placed on it (says why when it can't be). "
                            "To see your machines: `meshive machines`.")
    p.add_argument("machine_id", help=machine_help)
    p = sub.add_parser("machine-unlist", parents=[common],
                       help="Unlist a machine: no new pods are placed on it; running pods keep running.")
    p.add_argument("machine_id", help=machine_help)
    _yes(p)
    p = sub.add_parser("machine-retry", parents=[common],
                       help="Retry a machine's failed setup step (a step the agent runs reboots the machine first).")
    p.add_argument("machine_id", help=machine_help)
    p.add_argument("--ports", action="store_true", help="Check the machine's ports again instead.")
    p = sub.add_parser("machine-delete", parents=[common],
                       help="Remove a machine from Meshive (shows what runs on it first; asks for the machine ID).")
    p.add_argument("machine_id", help=machine_help)
    _yes(p)
    p = sub.add_parser("host-message-send", parents=[common],
                       help="Send a message to a workspace using your machine (they are emailed).")
    p.add_argument("machine_id", help=machine_help)
    p.add_argument("--to", required=True, metavar="WORKSPACE|all",
                   help="A workspace ID from the Clients of `meshive machine <id>`, or all of them.")
    p.add_argument("--title", required=True); p.add_argument("--content", default=None)
    _yes(p)
    p = sub.add_parser("host-messages-mark-read", parents=[common], aliases=["host-messages-read"],
                       help="Mark incoming messages of a machine read (to read them: `meshive host-messages`).")
    p.add_argument("machine_id", help=machine_help)
    p.add_argument("message_ids", type=int, nargs="+", metavar="ID", help="Message IDs from `meshive host-messages`.")
    p = sub.add_parser("machine-credentials", parents=[common],
                       help="Print a machine's SSH, IPMI or Grafana login (the account owner is emailed).")
    p.add_argument("machine_id", help=machine_help)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--ssh", action="store_true", help="SSH login to the machine itself.")
    g.add_argument("--ipmi", action="store_true", help="IPMI login (out-of-band power and console).")
    g.add_argument("--grafana", action="store_true", help="Grafana dashboard login.")
    _yes(p)
    p = sub.add_parser("feedback", parents=[common],
                       help="Send a bug report, idea or complaint to the Meshive team.")
    p.add_argument("summary", help="One line, under 200 characters.")
    p.add_argument("--kind", choices=["bug", "idea", "complaint"], default=None)
    p.add_argument("--details", default=None,
                   help="More: what you did, what you expected and what happened. Leave out secrets and log output.")
    _yes(p)
    p = sub.add_parser("limits", parents=[common],
                       help="Monthly spending limit: show it with this month's spend (default), `set --monthly USD`, "
                            "or `remove`. Without --workspace it is your account limit.")
    p.add_argument("action", nargs="?", choices=["show", "set", "remove"], default=None,
                   help="show (default), set or remove.")
    p.add_argument("-w", "--workspace", default=None, metavar="WORKSPACE",
                   help="A space's limit instead of the account's (only its billing user can change it). Leaving it "
                        "out is the account limit, not the Personal space.")
    p.add_argument("--monthly", metavar="USD", default=None,
                   help="set: the limit per UTC month (the server takes 1 to 1,000,000, in cents).")
    p.add_argument("--email-only", action="store_true",
                   help="set: only email at 50%%, 80%% and 100%%; don't stop anything at the limit.")
    _yes(p)
    p = sub.add_parser("host-install", parents=[common],
                       help="Print the command that adds a new machine to your account (valid about 10 minutes).")
    p.add_argument("--storage", action="store_true", help="For a storage machine (default: a GPU or CPU machine).")
    _yes(p)


HANDLERS: dict[str, Handler] = {
    "workspace-create": cmd_workspace_create,
    "workspace-update": cmd_workspace_update,
    "workspace-delete": cmd_workspace_delete,
    "pod-create": cmd_pod_create,
    "pod-update": cmd_pod_update,
    "pod-stop": _pod_action("stop_pod", False, ""),
    "pod-start": _pod_action("start_pod", True, "Start pod {pod} (billing resumes)?"),
    "pod-restart": _pod_action("restart_pod", False, ""),
    "pod-delete": _pod_action("delete_pod", True, "Delete pod {pod}?"),
    "pod-watch": cmd_pod_watch,
    "pod-assets": cmd_pod_assets,
    "pod-auto-stop": cmd_pod_auto_stop,
    "pod-keep-running": cmd_pod_keep_running,
    "ssh": cmd_ssh,
    "ssh-key": cmd_ssh_key,
    "ssh-config": cmd_ssh_config,
    "cp": cmd_cp,
    "pod-exec": cmd_pod_exec,
    "pod-exec-status": cmd_pod_exec_status,
    "port-lock": cmd_port_lock,
    "port-unlock": cmd_port_unlock,
    "port-preflight": cmd_port_preflight,
    "pod-browser-sessions-revoke": cmd_pod_browser_sessions_revoke,
    "workspace-browser-sessions-revoke": cmd_workspace_browser_sessions_revoke,
    "port-keys": cmd_port_keys,
    "port-key-create": cmd_port_key_create,
    "port-key-roll": cmd_port_key_roll,
    "port-key-revoke": cmd_port_key_revoke,
    "storage-create": cmd_storage_create,
    "storage-delete": cmd_storage_delete,
    "storage-update": cmd_storage_update,
    "storage-connect": cmd_storage_connect,
    "serving-deploy": cmd_serving_deploy,
    "serving-scale": cmd_serving_scale,
    "serving-pause": _serving_simple("pause_serving", paused=True),
    "serving-resume": _serving_simple("pause_serving", "Resume serving #{id}? Billing resumes.", paused=False),
    "serving-delete": _serving_simple("delete_serving", "Delete serving #{id}?"),
    "models": cmd_models,
    "asset-import": cmd_asset_import,
    "asset-upload": cmd_asset_upload,
    "civitai-keys": cmd_civitai_keys,
    "hf-tokens": cmd_hf_tokens,
    "model-detect": cmd_model_detect,
    "model-register": cmd_model_register,
    "model-delete": cmd_model_delete,
    "task-submit": cmd_task_submit,
    "task-stop": cmd_task_stop,
    "logs": cmd_logs,
    "task-logs": cmd_task_logs,
    "maintenance-schedule": cmd_maintenance_schedule,
    "maintenance-update": cmd_maintenance_update,
    "maintenance-end": _maintenance_simple(
        "end_maintenance", "End maintenance window #{id} now? The pods and volumes on the machine are billed again "
                           "from now on, and the machine comes back unlisted."),
    "maintenance-cancel": _maintenance_simple(
        "cancel_maintenance", "Cancel maintenance window #{id}? It is removed for good, and affected workspaces "
                              "are emailed that it's cancelled."),
    "maintenance-extend": cmd_maintenance_extend,
    "machine-list-for-rent": cmd_machine_list,
    "machine-list": _renamed("machine-list", cmd_machine_list),
    "machine-unlist": cmd_machine_unlist,
    "machine-retry": cmd_machine_retry,
    "machine-delete": cmd_machine_delete,
    "host-message-send": cmd_host_message_send,
    "host-messages-mark-read": cmd_host_messages_read,
    "host-messages-read": _renamed("host-messages-read", cmd_host_messages_read),
    "machine-credentials": cmd_machine_credentials,
    "host-install": cmd_host_install,
    "feedback": cmd_feedback,
    "limits": cmd_limits,
}
