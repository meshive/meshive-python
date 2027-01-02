import argparse
import getpass
import io
import json
import math
import os
import re
import shlex
import ssl
import sys
import warnings
from collections.abc import Callable
from datetime import datetime, timezone

import httpx

from . import _format as fmt
from . import _forward as forward_cli
from . import _write as write_cli
from .. import _config, _credentials
from .._version import __version__
from .._client import Meshive
from ..exceptions import MeshiveError, MeshiveNotice, NotFoundError
from ..models import (
    ACTIVITY_OUTCOMES,
    ActivityEvent,
    ActivityPage,
    ApiKey,
    Asset,
    AssetPage,
    AssetStorage,
    CpuLine,
    Credit,
    CreditHistoryEntry,
    Earnings,
    DowntimeEvent,
    GpuAvailability,
    HostMessage,
    Machine,
    MachineClients,
    MachineDetail,
    MachineMetrics,
    MaintenanceWindow,
    Member,
    ModelSetList,
    Payout,
    PayoutAccount,
    Pod,
    PodExit,
    PodMetrics,
    ReadActivity,
    RentableMachine,
    Serving,
    Storage,
    StressTestResult,
    Task,
    TaskOutputsStatus,
    Template,
    Transaction,
    WhoAmI,
    Workspace,
    WorkspaceDetail,
    _as_optional_float,
    _parse_dt,
)

# Pod lifecycle statuses (server enum). For --status validation — the server doesn't take this filter, so
# typos are caught on the client and valid values are shown instead of a silent empty result. Storage (PV) uses the same enum.
POD_STATUSES = (
    "pending", "creating", "running", "waiting", "stopping",
    "stopped", "error", "unreachable", "terminating", "terminated",
)
# Task statuses (server enum). tasks --status goes to the server filter, but typos are caught here.
TASK_STATUSES = (
    "queued", "scheduling", "pulling", "fetching", "running",
    "succeeded", "failed", "timed_out", "stopped",
)
# Serving statuses (server enum) — validation for the servings --status client-side filter.
# terminated is left out because the server excludes it from the list.
SERVING_STATUSES = ("provisioning", "active", "scaling", "draining", "error")
# Template app types (server enum) — templates --type goes to the server filter (appType).
TEMPLATE_TYPES = (
    "ide", "framework", "db", "mlops", "llmops", "inference",
    "generative", "science", "os", "custom",
)
# Storage types (server enum). Compared case-insensitively (hostPath → hostpath).
STORAGE_TYPES = ("nfs", "hostpath", "ephemeral", "emptydir")
# Asset types / statuses (server enums) — assets --type / --status go to the server filter.
ASSET_TYPES = ("dataset", "model", "adapter", "checkpoint", "output", "config", "file")
ASSET_STATUSES = ("active", "source_missing", "frozen", "deleted", "purged", "merged")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="meshive",
        description="Meshive GPU Cloud CLI",
        epilog=(
            "Examples:\n"
            "  meshive login                  Save your API key (then commands need no --api-key)\n"
            "  meshive me                     Show the current API key's owner\n"
            "  meshive workspaces             List workspaces\n"
            "  meshive workspace <id>         Show a workspace's cost & resource summary\n"
            "  meshive pods <workspace>       List pods in a workspace\n"
            "  meshive pod <workspace> <pod>  Show a single pod\n"
            "  meshive storages <workspace>   List storages (volumes) in a workspace\n"
            "  meshive gpus                   List GPUs available to rent, with prices\n"
            "  meshive cpus                   List CPU lines for CPU pods, with prices\n"
            "  meshive templates              List templates\n"
            "  meshive assets <workspace>     List assets (datasets, models, outputs, ...)\n"
            "  meshive tasks <workspace>      List serverless tasks\n"
            "  meshive servings <workspace>   List serverless serving deployments\n"
            "  meshive credit                 Show your credit balance\n"
            "  meshive api-keys               List your API keys\n"
            "  meshive activity               What your API keys did, with results (--reads: read counts)\n"
            "  meshive machines               List your machines (as a host)\n"
            "  meshive machine <id>           Show a machine: clients, maintenance, diagnostics\n"
            "  meshive maintenance <machine>  List a machine's maintenance windows\n"
            "  meshive host-messages          Messages from the workspaces using your machines\n"
            "  meshive earnings               Show your earnings (as a host)\n"
            "  meshive payouts                Show your payout account and payouts (as a host)\n"
            "  meshive logs <ws> <pod>        A pod's logs (meshive task-logs <task> for a task)\n"
            "  meshive port-forward <ws> <pod> <port>  (a locked port at http://127.0.0.1:<port>; key in MESHIVE_ACCESS_KEY)\n"
            "\n"
            "Names: <ws>, <pod> and the rest take the name shown in the console, or an ID. Leave <ws> out for your\n"
            "  Personal space.\n"
            "\n"
            "Write commands (need a key with the write scope; the ones that spend, open or delete ask first,\n"
            "  --yes skips that):\n"
            "  meshive workspace-create [name] [--estimate] [--wait]  (free; --wait returns once it is running)\n"
            "  meshive workspace-update <ws> --name NAME [--estimate]  (rename it)\n"
            "  meshive workspace-delete <ws> [--check]  (only an empty workspace; --check changes nothing)\n"
            "  meshive pod-create <ws> <name> --template ID --gpu MODEL [--model-set SLUG] [--hf-token ID] [--estimate]\n"
            "  meshive model-sets <ws> --template ID  (the SLUGs a template offers)\n"
            "  meshive pod-update <ws> <pod> --gpu MODEL [--estimate]\n"
            "  meshive pod-stop|pod-start|pod-restart|pod-delete <ws> <pod>\n"
            "    e.g. meshive pod-stop Personal my-pod, or just meshive pod-stop my-pod\n"
            "  meshive pod-auto-stop <ws> <pod> --stop-after 2h | --stop-at 01:00 | --idle-stop 30m | --off\n"
            "  meshive pod-keep-running <ws> <pod>  (postpone a coming auto-stop)\n"
            "  meshive pod-assets <ws> <pod> [--remove ID] [--add ASSET --role ROLE] [--restart]  (its models and data)\n"
            "  meshive storage-create <ws> <name> --size GiB  meshive storage-delete <ws> <pv>\n"
            "  meshive storage-update <ws> <pv> --size GiB\n"
            "  meshive storage-connect <ws> <pv>  (SSH and SFTP access to a storage)\n"
            "  meshive task-submit <ws> <name> --script FILE --image IMG --cpu-preset micro-2c8g\n"
            "  meshive port-lock|port-unlock <ws> <pod> <port>  (port-keys, port-key-create: its access keys)\n"
            "  meshive maintenance-schedule <machine> --reason R --start ISO --end ISO [--emergency]\n"
            "  meshive machine-list-for-rent|machine-unlist|machine-delete <machine>\n"
            "  meshive host-message-send <machine> --to WORKSPACE|all --title T\n"
            "  meshive limits [set --monthly USD [--email-only]|remove] [-w WORKSPACE]  (monthly spending limit; no -w = account)\n"
            "  meshive feedback \"one line\" [--kind bug|idea|complaint] [--details TEXT]  (to the Meshive team)\n"
            "\n"
            "Run `meshive <command> --help` for filters and options.\n"
            "Scripting: `-o name` prints just the IDs, one per line (pipe into xargs); a few commands print the one\n"
            "  value a script captures instead, such as a new access key (see -o in `meshive <command> --help`).\n"
            "Auth: `meshive login`, or set MESHIVE_API_KEY / pass --api-key.\n"
            "Docs: https://github.com/meshive/meshive-python"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    # Global options shared by every subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--api-key", default=None,
        help="Meshive API key (overrides MESHIVE_API_KEY). "
             "Note: visible in shell history and `ps`; prefer `meshive login` or the env var.",
    )
    common.add_argument("--base-url", default=None, help="API base URL (overrides MESHIVE_BASE_URL).")
    common.add_argument(
        "-o", "--output", choices=["table", "json", "name"], default=None,
        help="Output format: table (default), json (raw payload), name (the one value a script captures: IDs one "
             "per line; the balance for `credit`; the key itself for `port-key-create`/`port-key-roll`).",
    )
    # --json is an alias of -o json (an older flag, kept for backward compatibility).
    common.add_argument("--json", action="store_true", dest="as_json", help="Shorthand for -o json.")
    common.add_argument(
        "--timeout", type=float, default=30.0, metavar="SECONDS",
        help="HTTP timeout in seconds (default: 30).",
    )

    sub = parser.add_subparsers(dest="command", metavar="<command>")

    sub.add_parser("login", parents=[common],
                   help="Save your API key to ~/.meshive/credentials (verifies it first).")
    sub.add_parser("logout", parents=[common],
                   help="Remove saved credentials.")

    sub.add_parser("me", parents=[common], aliases=["whoami"],
                   help="Show the current API key's owner.")

    # --- workspaces -----------------------------------------------------------
    p_workspaces = sub.add_parser("workspaces", parents=[common], aliases=["ws"],
                                  help="List your workspaces.")
    p_workspaces.add_argument("--include-personal", action="store_true",
                              help="Also list a Personal space that is left out until something is created in it.")

    p_workspace = sub.add_parser("workspace", parents=[common],
                                 help="Show a single workspace (cost & resource summary).")
    p_workspace.add_argument("workspace", help="Workspace name or ID (see `meshive workspaces`). Leave it out for your Personal space.")

    p_members = sub.add_parser("members", parents=[common], help="List members of a workspace.")
    p_members.add_argument("workspace", nargs="?", help="Workspace name or ID. Leave it out for your Personal space.")

    # --- pods -----------------------------------------------------------------
    p_pods = sub.add_parser("pods", parents=[common], help="List pods in a workspace (or all).")
    p_pods.add_argument("workspace", nargs="?", help="Workspace name or ID. Leave it out for your Personal space; --all lists every workspace.")
    p_pods.add_argument("--all", action="store_true", dest="all_workspaces",
                        help="List pods across every workspace (adds a WORKSPACE column).")
    # Client-side filter (the server takes no filter parameters).
    p_pods.add_argument(
        "--status", action="append", metavar="STATUS",
        help="Filter by status (repeatable or comma-separated), e.g. running,error. "
             f"One of: {', '.join(POD_STATUSES)}.",
    )
    p_pods.add_argument(
        "--rental", choices=["spot", "demand"], default=None,
        help="Filter by rental type.",
    )
    p_pods.add_argument(
        "--name", default=None, metavar="SUBSTR",
        help="Filter by display name (alias) substring. Note: a label, not a unique key.",
    )

    p_pod = sub.add_parser("pod", parents=[common], help="Show a single pod.")
    p_pod.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p_pod.add_argument("pod_name", help="Pod name or ID (see `meshive pods`).")
    p_pod.add_argument(
        "--wait", default=None, metavar="STATUS",
        help="Poll until the pod reaches STATUS, then show it. "
             f"One of: {', '.join(POD_STATUSES)}. Gives up early if the pod errors out.",
    )
    p_pod.add_argument(
        "--wait-timeout", type=float, default=600.0, metavar="SECONDS",
        help="Give up waiting after this long (default: 600).",
    )
    p_pod.add_argument("--show-secrets", action="store_true",
                       help="Print secret connect credentials (e.g. ACCESS_PASSWORD) instead of hiding them.")

    p_pod_metrics = sub.add_parser("pod-metrics", parents=[common],
                                   help="Show live resource usage (CPU/RAM/GPU/disk) of a pod.")
    p_pod_metrics.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p_pod_metrics.add_argument("pod_name", help="Pod name or ID (see `meshive pods`).")

    # --- transactions ---------------------------------------------------------
    p_txn = sub.add_parser("transactions", parents=[common], aliases=["txn"],
                           help="Show in-flight pod operations (why a pod is still creating).")
    p_txn.add_argument("workspace", nargs="?", help="Workspace name or ID. Leave it out for your Personal space.")

    p_txn_one = sub.add_parser("transaction", parents=[common],
                               help="Show one pod operation by ID: status, steps and why it failed (no time limit).")
    p_txn_one.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p_txn_one.add_argument("transaction_id", type=int,
                           help="Transaction ID, as printed by `pod-create` or `meshive transactions`.")

    # --- storages -------------------------------------------------------------
    p_storages = sub.add_parser("storages", parents=[common],
                                help="List storages (volumes) in a workspace.")
    p_storages.add_argument("workspace", nargs="?", help="Workspace name or ID. Leave it out for your Personal space.")
    p_storages.add_argument(
        "--type", choices=STORAGE_TYPES, type=str.lower, default=None, dest="storage_type",
        help="Filter by storage type (case-insensitive).",
    )
    p_storages.add_argument(
        "--status", action="append", metavar="STATUS",
        help="Filter by status (repeatable or comma-separated). "
             f"One of: {', '.join(POD_STATUSES)}.",
    )
    p_storages.add_argument(
        "--name", default=None, metavar="SUBSTR",
        help="Filter by display name (alias) substring. Note: a label, not a unique key.",
    )

    p_storage = sub.add_parser("storage", parents=[common], help="Show a single storage (volume).")
    p_storage.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p_storage.add_argument("storage_name", help="Storage name or ID (see `meshive storages`).")

    # --- machines (host) ------------------------------------------------------
    p_machines = sub.add_parser("machines", parents=[common], aliases=["m"],
                                help="List your machines (as a host).")
    p_machines.add_argument(
        "--type", choices=["gpu", "cpu", "storage"], default=None, dest="machine_type",
        help="Filter by machine type.",
    )
    # The machine status (state.name) enum is synthesized and open-ended, so it isn't validated on the client —
    # only compared case-insensitively with what the server returns.
    p_machines.add_argument(
        "--status", action="append", metavar="STATUS",
        help="Filter by status (repeatable or comma-separated), e.g. online,offline.",
    )
    p_machines.add_argument(
        "--name", default=None, metavar="SUBSTR",
        help="Filter by display name substring. Note: a label, not a unique key.",
    )

    p_machine = sub.add_parser("machine", parents=[common],
                               help="Show a single machine with its clients (other users' pods and volumes on it), "
                                    "maintenance and diagnostics.")
    p_machine.add_argument("machine_id", help="Machine name or ID (see `meshive machines`).")

    p_machine_metrics = sub.add_parser("machine-metrics", parents=[common],
                                       help="Show live metrics (CPU/RAM/GPU/disk/network) of a machine.")
    p_machine_metrics.add_argument("machine_id", help="Machine name or ID (see `meshive machines`).")

    p_maintenance = sub.add_parser("maintenance", parents=[common],
                                   help="List a machine's maintenance windows (upcoming, in progress and past).")
    p_maintenance.add_argument("machine_id", help="Machine name or ID (see `meshive machines`).")

    p_history = sub.add_parser("machine-history", parents=[common],
                               help="Show a machine's downtime history, or its latest stress test.")
    p_history.add_argument("machine_id", help="Machine name or ID (see `meshive machines`).")
    p_history.add_argument("--stress-test", action="store_true",
                           help="Show the latest stress test and its measurements instead of the downtime history.")
    p_history.add_argument("--since", default=None, metavar="DATE",
                           help="Start of the downtime window, YYYY-MM-DD (default: 90 days ago).")
    p_history.add_argument("--until", default=None, metavar="DATE",
                           help="End of the downtime window, YYYY-MM-DD (default: today).")

    p_host_messages = sub.add_parser("host-messages", parents=[common],
                                     help="List messages between you and the workspaces using your machines "
                                          "(newest first; reading doesn't mark them read).")
    p_host_messages.add_argument("--machine", default=None, metavar="ID", dest="machine_id",
                                 help="Only this machine's messages.")
    p_host_messages.add_argument("--unread", action="store_true",
                                 help="Only incoming messages you haven't read.")

    p_earnings = sub.add_parser("earnings", parents=[common], help="Show your earnings (as a host).")
    p_earnings.add_argument("--since", default=None, metavar="DATE",
                            help="Start of the history window, YYYY-MM-DD (default: 90 days ago).")
    p_earnings.add_argument("--until", default=None, metavar="DATE",
                            help="End of the history window, YYYY-MM-DD (default: today).")
    p_earnings.add_argument("--days", type=int, default=7, metavar="N",
                            help="Show only the most recent N days of the daily table (default: 7; 0 = all).")

    p_payouts = sub.add_parser("payouts", parents=[common],
                               help="Show your payout account, what is waiting to be paid out, and past payouts.")
    p_payouts.add_argument("--since", default=None, metavar="DATE",
                           help="Start of the payout history, YYYY-MM-DD (default: 90 days ago).")
    p_payouts.add_argument("--until", default=None, metavar="DATE",
                           help="End of the payout history, YYYY-MM-DD (default: today).")

    # --- gpus / templates -----------------------------------------------------
    p_gpus = sub.add_parser("gpus", parents=[common],
                            help="List GPUs available to rent right now, with prices.",
                            description=MACHINE_FILTERS_NOTE)
    p_gpus.add_argument("--rental", choices=["demand", "spot"], default="demand",
                        help="Rental type to price for (default: demand).")
    p_gpus.add_argument("--vram", type=int, default=None, metavar="GB",
                        help="Only GPUs with at least this much VRAM.")
    p_gpus.add_argument("--model", default=None, metavar="SUBSTR",
                        help="Filter by GPU model substring (client-side), e.g. h100.")
    _add_machine_filters(p_gpus, cuda=True)

    p_cpus = sub.add_parser("cpus", parents=[common],
                            help="List CPU lines for CPU pods, with prices (LINE goes to `pod-create --cpu-line`).",
                            description=MACHINE_FILTERS_NOTE)
    p_cpus.add_argument("--rental", choices=["demand", "spot"], default="demand",
                        help="Rental type to price for (default: demand).")
    _add_machine_filters(p_cpus, cuda=False)

    p_templates = sub.add_parser("templates", parents=[common],
                                 help="List templates (official, plus a workspace's custom ones).")
    p_templates.add_argument("--workspace", default=None, metavar="WORKSPACE",
                             help="Also include this workspace's custom templates.")
    p_templates.add_argument("--type", choices=TEMPLATE_TYPES, type=str.lower, default=None,
                             dest="app_type", help="Filter by app type.")
    p_templates.add_argument("--name", default=None, metavar="SUBSTR",
                             help="Filter by name substring (client-side).")

    p_template = sub.add_parser("template", parents=[common], help="Show a single template.")
    p_template.add_argument("template_id", type=fmt.ref, help="Template name, image or ID (see `meshive templates`).")
    p_template.add_argument("--workspace", default=None, metavar="WORKSPACE",
                            help="Required for a custom template: the workspace that owns it.")

    p_model_sets = sub.add_parser("model-sets", parents=[common],
                                  help="List the model sets a template can start with "
                                       "(SLUG goes to `pod-create --model-set`).")
    p_model_sets.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")
    p_model_sets.add_argument("--template", type=fmt.ref, required=True, metavar="TEMPLATE", dest="template_id",
                              help="Template name, image or ID (see `meshive templates`).")

    # --- serverless -----------------------------------------------------------
    p_servings = sub.add_parser("servings", parents=[common],
                                help="List serverless serving deployments in a workspace.")
    p_servings.add_argument("workspace", nargs="?", help="Workspace name or ID. Leave it out for your Personal space.")
    p_servings.add_argument(
        "--status", action="append", metavar="STATUS",
        help="Filter by status (repeatable or comma-separated). "
             f"One of: {', '.join(SERVING_STATUSES)}.",
    )
    p_servings.add_argument("--name", default=None, metavar="SUBSTR",
                            help="Filter by model name substring (client-side).")

    p_serving = sub.add_parser("serving", parents=[common], help="Show a single serving deployment.")
    p_serving.add_argument("serving_id", type=fmt.ref, help="Serving name or ID (see `meshive servings`).")
    write_cli._in(p_serving)

    p_tasks = sub.add_parser("tasks", parents=[common],
                             help="List serverless tasks in a workspace (newest first).")
    p_tasks.add_argument("workspace", nargs="?", help="Workspace name or ID. Leave it out for your Personal space.")
    p_tasks.add_argument(
        "--status", action="append", metavar="STATUS",
        help="Filter by status (server-side; repeatable or comma-separated). "
             f"One of: {', '.join(TASK_STATUSES)}.",
    )
    p_tasks.add_argument("--name", default=None, metavar="SUBSTR",
                         help="Filter by name substring (client-side).")
    p_tasks.add_argument("--limit", type=int, default=50, metavar="N",
                         help="Page size, 1-200 (default: 50).")
    p_tasks.add_argument("--offset", type=int, default=0, metavar="N",
                         help="Skip the first N tasks (default: 0).")

    p_task = sub.add_parser("task", parents=[common], help="Show a single task.")
    p_task.add_argument("task_id", help="Task name or ID (see `meshive tasks`).")
    write_cli._in(p_task)

    p_task_out = sub.add_parser("task-outputs", parents=[common], help="List a task's output files, or download them.")
    p_task_out.add_argument("task_id", help="Task name or ID.")
    write_cli._in(p_task_out)
    p_task_out.add_argument("--download", default=None, metavar="DIR", help="Save the files into DIR.")

    # --- assets (Asset Hub) ---------------------------------------------------
    p_assets = sub.add_parser("assets", parents=[common],
                              help="List assets in a workspace (datasets, models, outputs, ...).")
    p_assets.add_argument("workspace", nargs="?", help="Workspace name or ID. Leave it out for your Personal space.")
    p_assets.add_argument("--type", choices=ASSET_TYPES, type=str.lower, default=None, dest="asset_type",
                          help="Filter by asset type.")
    p_assets.add_argument("--status", choices=ASSET_STATUSES, type=str.lower, default=None,
                          help="Filter by status. By default deleted, purged and merged assets are hidden.")
    p_assets.add_argument("--name", default=None, metavar="SUBSTR",
                          help="Filter by name substring (client-side, within the page).")
    p_assets.add_argument("--page", type=int, default=1, metavar="N", help="Page number (default: 1).")
    p_assets.add_argument("--page-size", type=int, default=20, metavar="N", dest="page_size",
                          help="Assets per page, 1-100 (default: 20).")

    p_asset = sub.add_parser("asset", parents=[common], help="Show a single asset with its files.")
    p_asset.add_argument("asset_id", help="Asset name or ID (see `meshive assets`).")
    write_cli._in(p_asset)

    p_asset_dl = sub.add_parser("asset-download", parents=[common],
                                help="Download an asset's files, keeping their paths inside the asset.")
    p_asset_dl.add_argument("asset_id", help="Asset name or ID.")
    write_cli._in(p_asset_dl)
    p_asset_dl.add_argument("-d", "--dir", default=None, metavar="DIR",
                            help="Where to save (default: ./<asset_id>). Existing files are overwritten.")
    p_asset_dl.add_argument("--path", action="append", metavar="GLOB",
                            help="Only files whose path matches (fnmatch, repeatable), e.g. 'config/*'.")

    p_asset_storage = sub.add_parser("asset-storage", parents=[common],
                                     help="Show a workspace's managed asset storage, its cost, and credit status.")
    p_asset_storage.add_argument("workspace", help="Workspace name or ID. Leave it out for your Personal space.")

    # --- account --------------------------------------------------------------
    write_cli.add_parsers(sub, common)
    forward_cli.add_parser(sub, common)

    sub.add_parser("api-keys", parents=[common], aliases=["keys"],
                   help="List your account's API keys (prefixes only; the secret is never shown). A port's access "
                        "keys: `meshive port-keys`.")
    p_activity = sub.add_parser("activity", parents=[common],
                                help="Show what this account's API keys did, with results (newest first). Request "
                                     "contents are never recorded; activity is kept for 180 days.")
    p_activity.add_argument("--reads", action="store_true",
                            help="Show read requests instead, counted per hour, key, source and resource.")
    p_activity.add_argument("--key", type=int, default=None, metavar="ID", dest="key_id",
                            help="Only this key's activity. See ID column of `meshive api-keys`.")
    p_activity.add_argument("--outcome", type=str.lower, default=None, choices=ACTIVITY_OUTCOMES,
                            help="Only requests with this result. Not with --reads.")
    p_activity.add_argument("--action", default=None, metavar="ACTION",
                            help="Only this action (e.g. pod.delete), or every action under a prefix that ends in "
                                 "'.' (e.g. machine.). Not with --reads.")
    p_activity.add_argument("--since", default=None, metavar="DATE",
                            help="Start, YYYY-MM-DD (UTC) or an ISO 8601 time (default: 30 days before --until).")
    p_activity.add_argument("--until", default=None, metavar="DATE",
                            help="End, YYYY-MM-DD (UTC, that whole day included) or an ISO 8601 time (default: now). "
                                 "One call covers at most 180 days.")
    p_activity.add_argument("--limit", type=int, default=50, metavar="N", help="Rows to show, 1..200 (default: 50).")
    p_activity.add_argument("--offset", type=int, default=0, metavar="N",
                            help="Skip the newest N rows (default: 0).")
    sub.add_parser("credit", parents=[common],
                   help="Show your credit balance (`-o name` prints just the balance).")

    p_credit_history = sub.add_parser("credit-history", parents=[common],
                                      help="List credit top-ups and refunds.")
    p_credit_history.add_argument("--since", default=None, metavar="DATE",
                                  help="Start date, YYYY-MM-DD (default: 90 days ago).")
    p_credit_history.add_argument("--until", default=None, metavar="DATE",
                                  help="End date, YYYY-MM-DD (default: today).")

    return parser


# =============================================================================
# Filter / validation helpers
# =============================================================================

def _parse_status_filter(values: list[str] | None) -> set[str]:
    """--status values (repeated/comma-separated) as a lowercase set. Empty set if none."""
    result: set[str] = set()
    for value in values or []:
        result.update(s.strip().lower() for s in value.split(",") if s.strip())
    return result


def _reject_unknown_statuses(statuses: set[str], valid: tuple[str, ...]) -> int | None:
    """If there is an unknown status, print the valid values to stderr and return exit code 2."""
    unknown = statuses - set(valid)
    if unknown:
        print(f"Error: unknown status: {', '.join(sorted(unknown))}. "
              f"Valid: {', '.join(valid)}.", file=sys.stderr)
        return 2
    return None


def _contains(haystack: str | None, needle: str | None) -> bool:
    """Substring filter for --name and the like (case-insensitive). Always True without a needle."""
    if not needle:
        return True
    return needle.lower() in (haystack or "").lower()


def _gather_all_pods(client: Meshive) -> list[Pod]:
    """Collect pods from every workspace. If one workspace fails to load,
    warn and keep going instead of failing the whole thing (it's an overview)."""
    pods: list[Pod] = []
    for ws in client.list_workspaces():
        try:
            workspace_pods = client.list_pods(ws.namespace_name)
            for pod in workspace_pods:
                pod.workspace_name = ws.workspace_name
            pods.extend(workspace_pods)
        except MeshiveError as err:
            print(fmt.clean(f"Warning: skipped workspace {ws.workspace_name or ws.namespace_name}: {err}"), file=sys.stderr)
    return pods


def _filter_pods(pods: list[Pod], statuses: set[str], rental: str | None, name: str | None) -> list[Pod]:
    if statuses:
        pods = [p for p in pods if p.status.lower() in statuses]
    if rental:
        pods = [p for p in pods if p.rental_type.lower() == rental]
    if name:
        pods = [p for p in pods if _contains(p.user_alias, name)]
    return pods


def _filter_machines(
    machines: list[Machine], statuses: set[str], machine_type: str | None, name: str | None
) -> list[Machine]:
    if statuses:
        machines = [m for m in machines if m.status.lower() in statuses]
    if machine_type:
        machines = [m for m in machines if m.machine_type.lower() == machine_type]
    if name:
        machines = [m for m in machines if _contains(m.name, name)]
    return machines


def _filter_storages(
    storages: list[Storage], statuses: set[str], storage_type: str | None, name: str | None
) -> list[Storage]:
    if statuses:
        storages = [s for s in storages if s.status.lower() in statuses]
    if storage_type:
        storages = [s for s in storages if s.storage_type.lower() == storage_type]
    if name:
        storages = [s for s in storages if _contains(s.user_alias, name)]
    return storages


def _filter_servings(servings: list[Serving], statuses: set[str], name: str | None) -> list[Serving]:
    if statuses:
        servings = [s for s in servings if s.status.lower() in statuses]
    if name:
        servings = [s for s in servings if _contains(_serving_label(s), name)]
    return servings


# =============================================================================
# Human-readable output (table format)
# =============================================================================

def _pod_price(pod: Pod) -> str:
    """Same as the web pod page: a price only while compute is billing, otherwise '-'.
    Based on the server's billing_active; for older servers that don't send it, running counts as billing."""
    billed = pod.billing_active if pod.billing_active is not None else pod.status.lower() == "running"
    return fmt.money_hourly(pod.price_per_hour) if billed else "-"


def _pod_disk_price(pod: Pod) -> str:
    """What the pod's disks cost per hour, billed while it is stopped too; '-' when nothing is charged."""
    rate = _as_optional_float(pod.storage_rate_per_hour)
    return fmt.money_hourly(pod.storage_rate_per_hour) if rate else "-"


def _pod_status(pod: Pod) -> str:
    """A pod that is moving to another machine with its disks is "stopped" to the server, and can't be started."""
    return "moving" if pod.disk_move is not None and pod.disk_move.active else pod.status


def _print_whoami(me: WhoAmI, color: bool) -> None:
    # Server-provided strings go through fmt.clean to strip control characters (defense against terminal escape injection).
    print(f"email:    {fmt.clean(me.email)}")
    print(f"username: {fmt.clean(me.username or '-')}")
    print(f"role:     {fmt.clean(me.user_role)}")


def _print_workspaces(workspaces: list[Workspace], color: bool) -> None:
    if not workspaces:
        print("No workspaces.")
        return
    # NAME = workspace_name (user label), ID = namespace_name (lookup key).
    # OWNER is the last column so the columns before it keep the positions they had before 1.9.0, and several owners
    # are joined without spaces so they never add a field to the row.
    rows = [
        [ws.workspace_name or "-", ws.namespace_name, ws.member_role or "-", fmt.status_cell(ws.status),
         str(ws.resources.pod), fmt.money_hourly(ws.price_per_hour), ",".join(ws.owner_emails) or "unknown"]
        for ws in workspaces
    ]
    colors = [[None, None, None, fmt.status_color(ws.status), None, None, None] for ws in workspaces]
    fmt.render_table(
        ["NAME", "ID", "ROLE", "STATUS", "PODS", "PRICE/HR", "OWNER"],
        rows,
        aligns=["l", "l", "l", "l", "r", "r", "l"],
        colors=colors,
        enabled=color,
    )


def _print_workspace(ws: WorkspaceDetail, color: bool) -> None:
    print(f"name:      {fmt.clean(ws.workspace_name or '-')}")  # user label
    print(f"id:        {fmt.clean(ws.namespace_name)}")         # lookup key
    print(f"price/hr:  {fmt.money_hourly(ws.price_per_hour)}")
    print(f"avg/day:   {fmt.money(ws.weekly_avg_daily_cost)}  (last 7 days)")
    print(f"gpus:      {ws.gpus}")
    print(f"vcpus:     {ws.vcpus}")
    print(f"ram:       {fmt.gib(ws.ram)}")
    print(f"storage:   {fmt.gib(ws.total_storage)}")
    if ws.resources:
        print()
        rows = [[r.type, str(r.active), str(r.paused), str(r.disabled)] for r in ws.resources]
        fmt.render_table(["RESOURCE", "ACTIVE", "PAUSED", "DISABLED"], rows,
                         aligns=["l", "r", "r", "r"], enabled=color)
    if ws.costs:
        print()
        rows = [[fmt.date_str(c.date), fmt.money(c.pod), fmt.money(c.storage), fmt.money(c.serverless),
                 fmt.money(c.task), fmt.money(c.asset), fmt.money(c.total)]
                for c in ws.costs[-7:]]  # the server sends the last 30 days (oldest first) — only the last 7
        fmt.render_table(["DATE", "POD", "STORAGE", "SERVERLESS", "TASK", "ASSET", "TOTAL"], rows,
                         aligns=["l", "r", "r", "r", "r", "r", "r"], enabled=color)


def _print_members(members: list[Member], color: bool) -> None:
    if not members:
        print("No members.")
        return
    rows = [[m.user, m.role or "-", fmt.relative_time(m.joined_at)] for m in members]
    colors = [[None, None, "dim"] for _ in members]
    fmt.render_table(["USER", "ROLE", "JOINED"], rows, colors=colors, enabled=color)


def _print_pods(pods: list[Pod], color: bool, show_workspace: bool = False) -> None:
    if not pods:
        print("No pods.")
        return
    # NAME = user_alias (user label), ID = pod_name (lookup key). --all adds the workspace's display name.
    headers = ["NAME", "ID"]
    aligns = ["l", "l"]
    if show_workspace:
        headers.append("WORKSPACE")
        aligns.append("l")
    headers += ["STATUS", "RENTAL", "PRICE/HR", "CREATED"]
    aligns += ["l", "l", "r", "l"]
    # When each pod stops itself; the column is there only when a pod in the list has auto-stop on.
    auto_stop = any(pod.auto_stop is not None for pod in pods)
    if auto_stop:
        headers.append("AUTO-STOP")
        aligns.append("l")
    # What the disks cost per hour, also while a pod is stopped ("-" under PRICE/HR). Last, so the others keep their place.
    disks = any(_pod_disk_price(pod) != "-" for pod in pods)
    if disks:
        headers.append("DISKS/HR")
        aligns.append("r")

    rows = []
    colors = []
    for pod in pods:
        row = [pod.user_alias or "-", pod.pod_name]
        color_row = [None, None]
        if show_workspace:
            row.append(pod.workspace_name or pod.namespace_name)
            color_row.append(None)
        row += [fmt.status_cell(_pod_status(pod)), pod.rental_type,
                _pod_price(pod), fmt.relative_time(pod.created_at)]
        color_row += [fmt.status_color(_pod_status(pod)), None, None, "dim"]
        if auto_stop:
            row.append(fmt.auto_stop_cell(pod.auto_stop))
            color_row.append(None)
        if disks:
            row.append(_pod_disk_price(pod))
            color_row.append(None)
        rows.append(row)
        colors.append(color_row)

    fmt.render_table(headers, rows, aligns=aligns, colors=colors, enabled=color)


def _access_label(endpoint) -> str:
    """ACCESS cell: a lock choice that isn't in effect yet shows as Locking… / Unlocking…."""
    return {"locking": "Locking…", "unlocking": "Unlocking…"}.get(endpoint.lock_state or "",
                                                                  endpoint.access.capitalize())


_OOM_LABELS = {"ram": "out of RAM", "vram": "out of GPU memory"}


def _exit_reason(e: PodExit) -> str:
    reason = e.reason or "-"
    return f"{reason} ({_OOM_LABELS[e.oom_kind]})" if e.oom_kind in _OOM_LABELS else reason


def _shorten(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[:width - 1] + "…"


def _scratch_disk_cell(disk: dict) -> str:
    """A pod's scratch disk as '/workspace, 20 GiB, $0.002/hr'."""
    size = disk.get("size_gib")
    parts = [str(disk.get("path") or "-")] + ([fmt.gib(size * 1024)] if size is not None else [])
    return ", ".join(parts + [f"{fmt.money_hourly(disk.get('price_per_hour'))}/hr"])


_NO_LOG = {"empty": "it printed nothing", "unreadable": "its log couldn't be read"}


def _print_pod_trouble(pod: Pod, color: bool) -> None:
    """Why the pod can't be reached, started or relied on right now, when the server says so, and what helps."""
    lines = []
    move = pod.disk_move
    if move is not None and move.active:
        left = f", about {math.ceil(move.eta_seconds / 60)} min left" if move.eta_seconds else ""
        lines.append(f"Moving to another machine with its disks ({move.percent or 0:.0f}%{left}). It can't be started, "
                     "edited or deleted until that ends.")
    elif move is not None:
        lines.append(move.failure_message or ("The move didn't finish; the disks are still on the original machine."
                                              if move.state == "failed" else
                                              "The disks moved to another machine, but the pod didn't start."))
    if pod.machine_offline is not None and pod.status == "unreachable":
        since = f" since {fmt.utc_time(pod.machine_offline.since)}" if pod.machine_offline.since else ""
        lines.append(f"Its machine is disconnected{since}. Restarting won't help: the pod comes back when the machine does"
                     + (", and you are emailed then." if pod.machine_offline.email_on_return else "."))
    offline = [s for s in pod.linked_storages if s.offline_since is not None]
    if offline:
        lines.append(f"Storage {', '.join(s.user_alias or s.pv_name for s in offline)} is offline: files there may not open "
                     "until its machine reconnects. Restarting won't help.")
    sides = {e.connect_problem.side for e in pod.endpoints if e.connect_problem is not None}
    if "platform" in sides:
        lines.append("Connections are blocked by a problem on Meshive's side, not in the pod. Restarting won't help.")
    if "app" in sides:
        lines.append("The pod gets requests, but the program in it doesn't answer. Check its logs.")
    if pod.uploader is not None and pod.uploader.state == "down" and pod.uploader.notify:
        lines.append(f"File uploads stopped {fmt.relative_time(pod.uploader.since)}. Files saved since then may exist only on "
                     "its disks: don't delete or move the pod until uploads are back.")
    if pod.original_node_removed_at is not None:
        lines.append(f"Its machine is being removed by the host. The disks left there are deleted at "
                     f"{fmt.utc_time(pod.original_node_removed_at)}: start the pod on another machine or copy its files "
                     "before then.")
    for line in lines:
        print(fmt.paint(fmt.clean(line), "yellow", color))


def _pod_hardware(pod: Pod) -> str:
    """'2x RTX 5090 (32 GB), 12 vCPU, 48 GiB RAM, CUDA 12.8 or later'; "" from a server that doesn't say."""
    parts = []
    if pod.gpu_model:
        vram = f" ({pod.gpu_vram_gb} GB)" if pod.gpu_vram_gb else ""
        parts.append(f"{pod.gpu_count or 1}x {pod.gpu_model}{vram}")
    if pod.vcpu:
        parts.append(f"{pod.vcpu:g} vCPU")
    if pod.ram_gib:
        parts.append(f"{pod.ram_gib:g} GiB RAM")
    if pod.min_cuda:
        parts.append(f"CUDA {pod.min_cuda} or later")
    return ", ".join(parts)


def _print_pod_failure(pod: Pod, color: bool) -> None:
    """One line under the status while the pod's failure matters (the server decides when), then the line the
    program printed, indented. A failed creation wins over the last exit."""
    if pod.creation_failure is not None:
        headline, output = f"Create failed: {pod.creation_failure.summary}", pod.creation_failure.output
    elif pod.last_exit is not None:
        e = pod.last_exit
        parts = [f"Restarted {pod.restart_count} time{'s' if pod.restart_count != 1 else ''}"] \
            if pod.restart_count else []
        parts += [e.summary or _exit_reason(e), fmt.relative_time(e.at)]
        if not e.message and e.log_state in _NO_LOG:
            parts.append(_NO_LOG[e.log_state])
        headline, output = " · ".join(parts), e.message
    else:
        return
    print(fmt.paint(fmt.clean(headline), "red", color))
    if output:
        # Printed by the pod's own program: untrusted text.
        print(fmt.paint(fmt.clean(f"  {_shorten(output, 300)}"), "dim", color))


# Stop reasons of a pod that its auto-stop stopped.
_AUTO_STOP_REASONS = ("auto_stop_timer", "auto_stop_idle")


def _print_pod(pod: Pod, color: bool, show_secrets: bool = False) -> None:
    created = "-"
    if pod.created_at:
        created = f"{fmt.relative_time(pod.created_at)} ({pod.created_at.isoformat()})"
    print(f"name:      {fmt.clean(pod.user_alias or '-')}")  # user label
    print(f"id:        {fmt.clean(pod.pod_name)}")           # lookup key
    print(f"workspace: {fmt.clean(pod.workspace_name or pod.namespace_name)}")
    status = _pod_status(pod)
    print(f"status:    {fmt.paint(fmt.clean(fmt.status_cell(status)), fmt.status_color(status), color)}")
    _print_pod_trouble(pod, color)
    _print_pod_failure(pod, color)
    if hardware := _pod_hardware(pod):
        print(f"hardware:  {fmt.clean(hardware)}")
    print(f"rental:    {fmt.clean(pod.rental_type)}")
    print(f"price/hr:  {_pod_price(pod)}")
    if _pod_disk_price(pod) != "-":
        print(f"disks/hr:  {_pod_disk_price(pod)} (also while stopped)")
    print(f"created:   {created}")
    if pod.template_name:
        print(f"template:  {fmt.clean(pod.template_name)}")
    if pod.image:
        print(f"image:     {fmt.clean(pod.image)}")
    if pod.command or pod.args:
        print(fmt.clean(f"command:   {shlex.join([*(pod.command or []), *(pod.args or [])])}"))
    gone = [e.key for e in pod.envs or [] if e.secret_ref is not None and e.secret_ref.missing]
    if gone:
        print(fmt.paint(fmt.clean(f"{', '.join(gone)} points at a saved secret that was deleted: the next start fails until "
                                  "you change it."), "yellow", color))
    if pod.scratch_disks:
        print(fmt.clean("scratch:   " + "; ".join(_scratch_disk_cell(d) for d in pod.scratch_disks)))
    # The lines below are printed only when they apply (only when meaningful, not a list of booleans).
    premiums = [n for n, on in (("cpu", pod.cpu_premium), ("uptime", pod.uptime_premium),
                                ("internet", pod.internet_premium)) if on]
    if premiums:
        print(f"premium:   {', '.join(premiums)}")
    if pod.waiting_mode:
        print(f"waiting:   for {fmt.clean(pod.waiting_mode.replace('_', ' '))}")
    for line in fmt.auto_stop_lines(pod.auto_stop):
        print(fmt.clean(line))
    if pod.stop_reason_code in _AUTO_STOP_REASONS:
        # Auto-stop is the user's own setting, not the system stepping in.
        print(fmt.clean(f"stopped by its auto-stop ({pod.stop_reason_detail or pod.stop_reason_code})"))
    elif pod.stop_reason_code and pod.stop_reason_code != "user":
        reason = pod.stop_reason_code + (f": {pod.stop_reason_detail}" if pod.stop_reason_detail else "")
        print(fmt.paint(fmt.clean(f"stopped by the system ({reason})"), "yellow", color))
    if pod.same_node_unavailable_reason:
        print(fmt.paint(fmt.clean(f"can't start on its node now: {pod.same_node_unavailable_reason.replace('_', ' ')}"),
                        "yellow", color))
    if pod.is_maintenance:
        # The server sets is_maintenance while the host's maintenance window is open, and doesn't bill the pod then.
        print(fmt.paint("⚠ host maintenance: not billed while the window is open", "yellow", color))
    if pod.recent_exits:
        print()
        # Why the main container ended abnormally lately, newest first. DETAIL can come from the pod itself.
        rows = [[fmt.relative_time(e.at), _exit_reason(e), "-" if e.exit_code is None else str(e.exit_code),
                 _shorten(e.message or "-", 80)] for e in pod.recent_exits]
        colors = [[None, "yellow" if e.oom_kind else None, None, "dim"] for e in pod.recent_exits]
        fmt.render_table(["EXITED", "REASON", "CODE", "DETAIL"], rows, aligns=["l", "l", "r", "l"], colors=colors,
                         enabled=color)
    if pod.linked_storages:
        print()
        rows = [[s.user_alias or s.pv_name, s.mount_path, fmt.gib(s.capacity), s.storage_type]
                for s in pod.linked_storages]
        fmt.render_table(["STORAGE", "MOUNT", "SIZE", "TYPE"], rows,
                         aligns=["l", "l", "r", "l"], enabled=color)
    if pod.endpoints:
        print()
        # ACCESS: Internal (inside the workspace only), Locked (members' browsers and access keys) or Unlocked
        # (anyone with the URL). A server that doesn't report locks has none, so its public ports are Unlocked.
        rows = [[e.name or "-", str(e.port), _access_label(e), e.external_url or e.internal_url or "-",
                 e.readiness] for e in pod.endpoints]
        colors = [[None, None, None, None, "green" if e.readiness == "ready" else "yellow"] for e in pod.endpoints]
        fmt.render_table(["ENDPOINT", "PORT", "ACCESS", "URL", "STATE"], rows, aligns=["l", "r", "l", "l", "l"],
                         colors=colors, enabled=color)
        # A locked port that lets preflight requests through says so below the table, keeping the table as wide as
        # before. The setting does nothing while the port is unlocked, so it is shown only for locked ports.
        preflight = sorted({e.port for e in pod.endpoints if e.allow_preflight is True and e.access == "locked"})
        if preflight:
            ports = ", ".join(str(port) for port in preflight)
            print(fmt.paint(f"Preflight (OPTIONS) requests reach the app without a key on port {ports}.", "dim", color))
    if pod.connect_credentials:
        print()
        hidden = False
        rows = []
        # USED BY names the apps that ask for a value, in the order of the endpoints above. It is left out when no
        # value says so, and "-" marks one that doesn't.
        used_by = any(c.used_by_ports for c in pod.connect_credentials)
        for c in pod.connect_credentials:
            masked = c.is_secret and not show_secrets
            hidden = hidden or masked
            rows.append([c.key, "••••••••" if masked else c.value] + ([_used_by(pod, c)] if used_by else []))
        fmt.render_table(["CREDENTIAL", "VALUE"] + (["USED BY"] if used_by else []), rows, enabled=color)
        if hidden:
            print(fmt.paint("Secret values are hidden. Add --show-secrets to print them.", "dim", color))
        elif show_secrets and any(c.is_secret and c.value == "***" for c in pod.connect_credentials):
            print(fmt.paint("The server hides secret values from read-only API keys. Use a key with write scope.",
                            "dim", color))


def _used_by(pod, credential) -> str:
    """The apps that ask for a credential: endpoint names in the order listed, then ports without an endpoint."""
    ports = list(dict.fromkeys(credential.used_by_ports or []))
    listed = [e for e in pod.endpoints if e.port in ports]
    known = {e.port for e in listed}
    return ", ".join([e.name or str(e.port) for e in listed] + [str(p) for p in ports if p not in known]) or "-"


def _print_gpu_usages(gpus, color: bool) -> None:
    for g in gpus:
        # When total VRAM can't be read the server sends None (missing DCGM FB metrics, GPU lookup failure); when both FB values are 0 it sends 0
        # — neither is the card size, so print n/a like utilization rather than '0 GB'.
        size = fmt.vram(g.vram_size) if g.vram_size else "n/a"
        print(f"gpu {g.gpu_number}:     {fmt.usage(g.core_usage_rate)} core, "
              f"{fmt.usage(g.vram_usage_rate)} of {size} vram, {fmt.temperature(g.temp)}")


def _print_pod_metrics(m: PodMetrics, color: bool) -> None:
    print(f"pod:       {fmt.clean(m.pod_name)}")
    print(f"cpu:       {m.cpu_cores:g} cores, {fmt.usage(m.cpu_usage_rate)} used")
    print(f"ram:       {fmt.gib(m.ram_size)}, {fmt.usage(m.ram_usage_rate)} used")
    _print_gpu_usages(m.gpus, color)
    print(f"ephemeral: {fmt.gib(m.ephemeral_storage_usage)} used of {fmt.gib(m.ephemeral_storage_request)}")
    if m.system_disk_warning:
        print(fmt.paint(m.system_disk_warning, "yellow", color))


def _print_machine_metrics(m: MachineMetrics, color: bool) -> None:
    print(f"machine:   {fmt.clean(m.machine_id)}")
    print(f"cpu:       {m.cpu_cores:g} cores, {fmt.usage(m.cpu_usage_rate)} used, "
          f"{m.cpu_allocated:g} allocated to pods")
    # Of the machine metrics only ram_size is in bytes (the server passes node_memory_MemTotal_bytes through). Allocated RAM, disk and
    # VRAM are MiB — reading them the same way prints a 64 GiB machine as '65,648,036 GB'.
    print(f"ram:       {fmt.gib(m.ram_size / 1024 ** 2)}, {fmt.usage(m.ram_usage_rate)} used, "
          f"{fmt.gib(m.ram_allocated)} allocated to pods")
    _print_gpu_usages(m.gpus, color)
    print(f"root disk: {fmt.gib(m.root_volume_size)}, {fmt.usage(m.root_volume_usage_rate)} used")
    print(f"pv disk:   {fmt.gib(m.pv_volume_size)}, {fmt.usage(m.pv_volume_usage_rate)} used")
    print(f"network:   rx {fmt.mbps(m.network_receive)}, tx {fmt.mbps(m.network_transmit)}")


def _print_storages(storages: list[Storage], color: bool) -> None:
    if not storages:
        print("No storages.")
        return
    # NAME = user_alias (user label), ID = pv_name (lookup key).
    rows = []
    colors = []
    for s in storages:
        rows.append([
            s.user_alias or "-", s.pv_name, s.storage_type or "-", fmt.status_cell(s.status),
            fmt.gib(s.total_size) + (" (flex)" if s.size_mode == "flexible" else ""), fmt.usage(s.usage_rate),
            fmt.money_hourly(s.price_per_hour),
            str(len(s.linked_pods)), fmt.relative_time(s.created_at),
        ])
        colors.append([None, None, None, fmt.status_color(s.status), None, None, None, None, "dim"])
    fmt.render_table(
        ["NAME", "ID", "TYPE", "STATUS", "SIZE", "USED", "PRICE/HR", "PODS", "CREATED"],
        rows,
        aligns=["l", "l", "l", "l", "r", "r", "r", "r", "l"],
        colors=colors,
        enabled=color,
    )


def _print_storage(s: Storage, color: bool) -> None:
    created = "-"
    if s.created_at:
        created = f"{fmt.relative_time(s.created_at)} ({s.created_at.isoformat()})"
    print(f"name:      {fmt.clean(s.user_alias or '-')}")  # user label
    print(f"id:        {fmt.clean(s.pv_name)}")            # lookup key
    print(f"workspace: {fmt.clean(s.namespace_name)}")
    print(f"type:      {fmt.clean(s.storage_type or '-')}")
    print(f"status:    {fmt.paint(fmt.clean(fmt.status_cell(s.status)), fmt.status_color(s.status), color)}")
    print(f"size:      {fmt.gib(s.total_size)}, {fmt.usage(s.usage_rate)} used ({fmt.gib(s.available_size)} free)")
    if s.size_mode == "flexible":
        cap = f"up to {s.max_size_gb} GiB" if s.max_size_gb else "no max size"
        print(f"size mode: flexible — grows as it fills ({cap}), billed at its current size")
    else:
        print("size mode: fixed")
    print(f"price/hr:  {fmt.money_hourly(s.price_per_hour)}")
    pod_labels = ([p.user_alias or p.pod_name for p in s.linked_pod_details]
                  if s.linked_pod_details else s.linked_pods)
    print(f"pods:      {fmt.clean(', '.join(pod_labels)) if pod_labels else '-'}")
    print(f"encrypted: {fmt.yes_no(s.encrypted)}")
    print(f"created:   {created}")
    if s.is_moving:
        print(fmt.paint("Moving to another machine with its pod: it can't be opened, edited or deleted until that ends.",
                        "yellow", color))
    if s.is_maintenance:
        # The volume isn't billed during the window; price/hr above stays the list price (server value).
        print(fmt.paint("⚠ host maintenance: not billed while the window is open", "yellow", color))


_KEEP_SYSTEM_FOLDERS = ("Never delete anything under /var/lib/containerd or /var/lib/kubelet, however large: customers' pods "
                        "and volumes live there.")


def _full_disk_lines(machine: MachineDetail) -> list[str]:
    """What fills a system disk that is almost full, largest first, and what must not be deleted to free it."""
    full = [i for i in (machine.disk_health.issues if machine.disk_health else []) if i.kind == "full" and i.active]
    if not full and not any(w.get("kind") == "full" for w in machine.disk_warnings):
        return []
    largest = [f"{t['path']} {fmt.bytes_human(t['bytes'])}" for i in full for t in (i.top_paths or [])[:5]]
    return ([f"Largest folders: {', '.join(largest)}"] if largest else []) + [_KEEP_SYSTEM_FOLDERS]


def _gpu_cell(machine: Machine) -> str:
    """'8x NVIDIA H100' form. Machines without GPUs (cpu/storage) get '-'."""
    if not machine.gpu_count:
        return "-"
    return f"{machine.gpu_count}x {machine.gpu_model}" if machine.gpu_model else str(machine.gpu_count)


def _print_machines(machines: list[Machine], color: bool) -> None:
    if not machines:
        print("No machines.")
        return
    # NAME = name (user label), ID = machine_id (lookup key).
    rows = []
    colors = []
    for m in machines:
        rows.append([
            m.name or "-", m.machine_id, m.machine_type or "-",
            fmt.status_cell(m.status), _gpu_cell(m),
            fmt.money(m.earning_hourly), fmt.percent(m.uptime_rate),
        ])
        colors.append([None, None, None, fmt.status_color(m.status), None, None, None])
    fmt.render_table(
        ["NAME", "ID", "TYPE", "STATUS", "GPU", "EARN/HR", "UPTIME"],
        rows,
        aligns=["l", "l", "l", "l", "l", "r", "r"],
        colors=colors,
        enabled=color,
    )


def _print_machine(machine: Machine, color: bool, windows: list[MaintenanceWindow] | None = None) -> None:
    print(f"name:      {fmt.clean(machine.name or '-')}")  # user label
    print(f"id:        {fmt.clean(machine.machine_id)}")   # lookup key
    print(f"type:      {fmt.clean(machine.machine_type or '-')}")
    print(f"status:    {fmt.paint(fmt.clean(fmt.status_cell(machine.status)), fmt.status_color(machine.status), color)}")
    print(f"gpu:       {fmt.clean(_gpu_cell(machine))}")
    print(f"earn/hr:   {fmt.money(machine.earning_hourly)}")
    print(f"uptime:    {fmt.percent(machine.uptime_rate)}")
    print(f"tier:      {machine.host_tier or '-'}")
    if not isinstance(machine, MachineDetail):
        return
    if machine.platform_fee is not None:
        until = (f" (promotional until {fmt.date_str(machine.promotional_fee_until.date())})"
                 if machine.promotional_fee_until else "")
        print(f"fee:       {fmt.percent(machine.platform_fee)}{until}")
    if machine.unread_messages:
        print(fmt.clean(f"messages:  {machine.unread_messages} unread "
                        f"(meshive host-messages --machine {machine.machine_id} --unread)"))
    _print_machine_clients(machine.clients, color)
    if windows is not None:
        _print_machine_maintenance(machine.machine_id, windows, color)
    _print_machine_diagnostics(machine, color)


def _gib_cell(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:,.0f} GiB" if value >= 10 or value == int(value) else f"{value:.1f} GiB"


def _print_machine_clients(clients: MachineClients, color: bool) -> None:
    print()
    print(fmt.paint("Clients (other users' workspaces on this machine)", "dim", color))
    if not clients.pods and not clients.storages:
        print("No pods or volumes of other users.")
        return
    if clients.pods:
        rows = [[p.workspace or "-", p.pod_name or "-",
                 "serverless" if p.category.upper() == "SERVING_SERVERLESS" else "pod", fmt.status_cell(p.status),
                 str(p.gpu_request) if p.gpu_request else "-", fmt.money_hourly(p.price_per_hour)]
                for p in clients.pods]
        colors = [[None, None, None, fmt.status_color(p.status), None, None] for p in clients.pods]
        fmt.render_table(["WORKSPACE", "POD", "KIND", "STATUS", "GPUS", "PRICE/HR"], rows,
                         aligns=["l", "l", "l", "l", "r", "r"], colors=colors, enabled=color)
    if clients.storages:
        if clients.pods:
            print()
        rows = [[s.workspace or "-", s.pv_name or "-", s.storage_type or "-", fmt.status_cell(s.status),
                 _gib_cell(s.capacity_gb), fmt.usage(s.usage_rate), fmt.money_hourly(s.price_per_hour)]
                for s in clients.storages]
        colors = [[None, None, None, fmt.status_color(s.status), None, None, None] for s in clients.storages]
        fmt.render_table(["WORKSPACE", "STORAGE", "TYPE", "STATUS", "SIZE", "USED", "PRICE/HR"], rows,
                         aligns=["l", "l", "l", "l", "r", "r", "r"], colors=colors, enabled=color)


_OPEN_WINDOW_STATUSES = ("upcoming", "overdue", "in_progress")


def _print_machine_maintenance(machine_id: str, windows: list[MaintenanceWindow], color: bool) -> None:
    print()
    print(fmt.paint("Maintenance", "dim", color))
    current = [w for w in windows if w.status in _OPEN_WINDOW_STATUSES]
    if current:
        _print_maintenance(current, color)
    else:
        print("No upcoming maintenance.")
    past = len(windows) - len(current)
    if past:
        print(fmt.paint(fmt.clean(f"{past} past window(s): meshive maintenance {machine_id}"), "dim", color))


def _disk_warning_text(warning: dict) -> str:
    """One disk warning in a few words: "nvme0n1 not responding", "nvme0n1 slow (31.2 ms per write)", "/ 92% used"."""
    device, kind = str(warning.get("device") or "-"), str(warning.get("kind") or "-")
    value = _as_optional_float(warning.get("value"))
    if kind == "stall":
        return f"{device} not responding"
    if kind == "slow":
        return f"{device} slow ({value:.1f} ms per write)" if value is not None else f"{device} slow"
    if kind == "full":
        # Rounded down like the console and the emails, so 89.6% does not read as the 90% alert level.
        if value is not None and math.isfinite(value):
            return f"{device} {math.floor(value)}% used"
        return f"{device} almost full"
    return f"{device} {kind}"


def _print_machine_diagnostics(machine: MachineDetail, color: bool) -> None:
    state = machine.raw.get("state") or {}
    pairs: list[tuple[str, str]] = []
    stage, stage_state = state.get("stage"), state.get("stageState")
    if stage:
        pairs.append(("stage", f"{stage} ({stage_state})" if stage_state and stage_state != stage else str(stage)))
    total, step = state.get("totalSetupStep"), state.get("setupStep")
    if total and str(stage_state or "").upper() != "COMPLETED":
        pairs.append(("setup step", f"{step}/{total}"))
    if state.get("graceEndsAt"):
        pairs.append(("grace ends", fmt.utc_time(_parse_dt(state.get("graceEndsAt")))))
    if state.get("pendingReverifyReason"):
        pairs.append(("re-verifying", str(state.get("pendingReverifyReason"))))
    boot = machine.boot_report
    errors: list[dict] = []
    if boot is not None:
        errors = [e for e in boot.get("bootErrors") or [] if isinstance(e, dict)]
        booted = boot.get("isBootSuccessful", True) and not errors
        pairs.append(("boot", "ok" if booted else f"{len(errors)} error(s)" if errors else "failed"))
        unreachable = [f"{r.get('port')}/{r.get('protocol')}" for r in boot.get("portCheckResults") or []
                       if isinstance(r, dict) and not r.get("reachable")]
        if boot.get("isPortCheckPassed", True) and not unreachable:
            pairs.append(("ports", "ok"))
        else:
            pairs.append(("ports", "unreachable: " + ", ".join(unreachable) if unreachable else "failed"))
    if machine.network_warnings:
        pairs.append(("network", ", ".join(str(w.get("code", "-")) for w in machine.network_warnings)))
    if machine.disk_warnings:
        pairs.append(("disk", ", ".join(_disk_warning_text(w) for w in machine.disk_warnings)))
    if not pairs:
        return
    print()
    print(fmt.paint("Diagnostics", "dim", color))
    write_cli._kv(pairs)
    for line in _full_disk_lines(machine):
        print(fmt.paint(fmt.clean(line), "yellow", color))
    for error in errors:
        print(fmt.clean(f"  {error.get('step', '-')}: {error.get('message', '')}"))
    if str(stage_state or "").upper() == "FAILED":
        print(fmt.paint(fmt.clean(f"Setup failed. Retry it with `meshive machine-retry {machine.machine_id}`."),
                        "yellow", color))


def _print_maintenance(windows: list[MaintenanceWindow], color: bool) -> None:
    if not windows:
        print("No maintenance windows.")
        return
    rows = [[str(w.id), fmt.status_cell(w.status), "emergency" if w.is_emergency else "regular",
             fmt.utc_time(w.start_time), fmt.utc_time(w.end_time), str(w.extend_count) if w.extend_count else "-",
             w.reason or "-"] for w in windows]
    colors = [[None, fmt.status_color(w.status), "yellow" if w.is_emergency else None, None, None, None, None]
              for w in windows]
    fmt.render_table(["ID", "STATUS", "TYPE", "START", "END", "EXTENDED", "REASON"], rows,
                     aligns=["r", "l", "l", "l", "l", "r", "l"], colors=colors, enabled=color)
    if any(w.status == "overdue" for w in windows):
        print(fmt.paint("An overdue window starts on its own within about a minute.", "dim", color))


def _print_downtime(events: list[DowntimeEvent], color: bool) -> None:
    if not events:
        print("No downtime in this period.")
        return
    fmt.render_table(["TIME", "EVENT", "DETAIL"],
                     [[fmt.utc_time(e.timestamp), e.event or "-", e.detail or "-"] for e in events], enabled=color)


_STRESS_LOG_LINES = 20


def _print_stress_test(result: StressTestResult, color: bool) -> None:
    if result.stage is None and result.status is None and not result.metrics:
        print("No stress test on this machine.")
        return
    status = result.status or "-"
    duration = (f"about {round(result.expected_duration_seconds / 60)} min"
                if result.expected_duration_seconds else "-")
    write_cli._kv([("stage", result.stage or "-"),
                   ("status", fmt.paint(fmt.clean(fmt.status_cell(status)), fmt.status_color(status), color)),
                   ("started", fmt.relative_time(result.started_at)), ("duration", duration),
                   ("samples", str(len(result.metrics)))])
    lines = (result.log or "").splitlines()[-_STRESS_LOG_LINES:]
    if lines:
        print()
        print(fmt.paint("Log (last lines)", "dim", color))
        for line in lines:
            print(fmt.clean(line))


def _print_host_messages(messages: list[HostMessage], color: bool) -> None:
    if not messages:
        print("No messages.")
        return
    for index, m in enumerate(messages):
        if index:
            print()
        unread = m.direction == "in" and not m.is_read
        head = (f"#{m.id}  {'from' if m.direction == 'in' else 'to'} {m.workspace or '-'}  machine {m.machine_id}  "
                f"{fmt.relative_time(m.created_at)}{'  unread' if unread else ''}")
        print(fmt.paint(fmt.clean(head), "yellow" if unread else "dim", color))
        print(fmt.clean(m.title or "(no title)"))
        for line in m.content.splitlines():
            print("  " + fmt.clean(line))
    if any(m.direction == "in" and not m.is_read for m in messages):
        print()
        print(fmt.paint("Mark them read: meshive host-messages-mark-read <machine> ID...", "dim", color))


def _print_payouts(account: PayoutAccount, payouts: list[Payout], color: bool) -> None:
    if not account.has_account:
        state = "not set up — set it up in the console (Earnings)"
    elif account.is_fully_onboarded:
        state = "ready"
    else:
        state = f"onboarding not finished ({account.account_status or 'pending'}) — finish it in the console (Earnings)"
    write_cli._kv([("account", state), ("pending", fmt.money(account.pending_amount)),
                   ("minimum", f"{fmt.money(account.minimum_payout)} (paid out automatically from this amount)")])
    print()
    if not payouts:
        print("No payouts in this period.")
        return
    rows = [[fmt.date_str(p.settle_date), fmt.money(p.amount), fmt.yes_no(p.is_paid),
             fmt.date_str(p.paid_date.date()) if p.paid_date else "-", p.payment_method or "-"] for p in payouts]
    fmt.render_table(["SETTLED", "AMOUNT", "PAID", "PAID ON", "METHOD"], rows,
                     aligns=["l", "r", "l", "l", "l"], enabled=color)


def _print_earnings(e: Earnings, days: int, color: bool) -> None:
    print(f"current/hr:    {fmt.money(e.current_hourly)}")
    print(f"today:         {fmt.money(e.daily)}")
    print(f"until payout:  {fmt.money(e.accumulated_until_payout)}")
    history = e.history[:days] if days > 0 else e.history  # the server sends newest first
    if history:
        print()
        rows = [[fmt.date_str(h.date), fmt.money(h.cpu), fmt.money(h.gpu), fmt.money(h.storage),
                 fmt.money(h.total)] for h in history]
        fmt.render_table(["DATE", "CPU", "GPU", "STORAGE", "TOTAL"], rows,
                         aligns=["l", "r", "r", "r", "r"], enabled=color)


def _span(values, show=str, key=None) -> str:
    """The values of a tier's machines as one cell: '13.5', '98.6–99.8' or '-' when none is known."""
    known = sorted({v for v in values if v is not None}, key=key)
    if not known:
        return "-"
    return show(known[0]) if len(known) == 1 else f"{show(known[0])}–{show(known[-1])}"


def _version_key(version: str) -> tuple:
    return tuple(int(p) if p.isdigit() else 0 for p in version.split("."))


def _machine_cells(machines: list[RentableMachine]) -> list[str]:
    """REGION, UPTIME, DOWN and UP of the machines behind a row."""
    return [",".join(sorted({m.region for m in machines if m.region})) or "-",
            _span((m.uptime_percent for m in machines), lambda v: f"{v:g}%"),
            _span(m.download_mbps for m in machines), _span(m.upload_mbps for m in machines)]


_MACHINE_HEADERS = ["REGION", "UPTIME", "DOWN Mbps", "UP Mbps"]


def _print_gpus(gpus: list[GpuAvailability], color: bool) -> None:
    if not gpus:
        print("No GPUs available.")
        return
    rows = [[g.gpu_model, f"{g.vram} GB", g.rental_type or "-", fmt.money_hourly(g.price_per_hour),
             str(g.available_gpus), str(g.max_gpus_per_pod), str(g.machine_count),
             _span((m.cuda for m in g.machines), key=_version_key), *_machine_cells(g.machines)] for g in gpus]
    fmt.render_table(
        ["GPU", "VRAM", "RENTAL", "PRICE/HR", "AVAILABLE", "MAX/POD", "MACHINES", "CUDA", *_MACHINE_HEADERS],
        rows,
        aligns=["l", "r", "l", "r", "r", "r", "r", "l", "l", "r", "r", "r"],
        enabled=color,
    )


def _cpu_cell(line: CpuLine) -> str:
    """'AMD EPYC gen 4' — vendor, product line and generation as one label."""
    label = " ".join(part for part in (line.vendor, line.product_line) if part) or "-"
    return f"{label} gen {line.generation}" if line.generation else label


def _print_cpus(lines: list[CpuLine], color: bool) -> None:
    if not lines:
        print("No CPU lines available.")
        return
    rows = [[c.cpu_line, _cpu_cell(c), f"DDR{c.ddr_type}" if c.ddr_type else "-", c.rental_type or "-",
             fmt.money_hourly(c.price_per_core), fmt.money_hourly(c.ram_price_per_gb), str(c.max_vcpus_per_pod),
             fmt.gib(c.max_ram_per_pod), str(c.machine_count), *_machine_cells(c.machines)] for c in lines]
    fmt.render_table(
        ["LINE", "CPU", "RAM", "RENTAL", "PER vCPU/HR", "PER GiB/HR", "MAX vCPU", "MAX RAM", "MACHINES",
         *_MACHINE_HEADERS],
        rows,
        aligns=["l", "l", "l", "l", "r", "r", "r", "r", "r", "l", "r", "r", "r"],
        enabled=color,
    )
    print(fmt.paint("Pass LINE to `meshive pod-create --cpu-line` to pick the line of a CPU pod.", "dim", color))


def _template_source(t: Template) -> str:
    return "official" if t.is_official else "custom"


def _print_templates(templates: list[Template], color: bool) -> None:
    if not templates:
        print("No templates.")
        return
    rows = [[t.name, str(t.template_id), t.app_type or "-", _template_source(t),
             t.hardware_type or "-", t.image] for t in templates]
    fmt.render_table(["NAME", "ID", "TYPE", "SOURCE", "HARDWARE", "IMAGE"], rows, enabled=color)


def _print_template(t: Template, color: bool) -> None:
    app_type = t.app_type or "-"
    if t.app_sub_type:
        app_type += f" / {t.app_sub_type}"
    framework = t.framework or "-"
    if t.framework and t.framework_version:
        framework += f" {t.framework_version}"
    print(f"name:        {fmt.clean(t.name)}")
    print(f"id:          {t.template_id}")   # lookup key
    print(f"source:      {_template_source(t)}")
    print(f"type:        {fmt.clean(app_type)}")
    print(f"deploy:      {fmt.clean(t.deploy_type or '-')}")
    print(f"hardware:    {fmt.clean(t.hardware_type or '-')}")
    print(f"image:       {fmt.clean(t.image)}")
    print(f"cuda:        {fmt.clean(t.cuda_version or '-')}")
    print(f"framework:   {fmt.clean(framework)}")
    print(f"description: {fmt.clean(t.description or '-')}")


def _model_set_vram(value: float | None, estimated: bool | None) -> str:
    return "-" if value is None else f"{'~' if estimated else ''}{value:g} GB"


def _model_set_licenses(names: list[str], unknown: int) -> str:
    cell = ", ".join(dict.fromkeys(n for n in names if n))     # each license once, in order
    if unknown:
        cell += f"{' + ' if cell else ''}{unknown} unknown"
    return cell or "-"


def _print_gated_sets(sets: ModelSetList, color: bool) -> None:
    """Sets gated on Hugging Face download with the user's own token — say where to accept the license."""
    for m in sets.model_sets:
        if not m.hf_token_required:
            continue
        where = ", ".join(g.url for g in m.gated_sources if g.url) or "the model page on Hugging Face"
        print(fmt.paint(fmt.clean(f"{m.slug} is gated on Hugging Face: accept its license at {where}, then create "
                                  f"the pod from its Quick Deploy template with `--hf-token ID` "
                                  f"(see `meshive hf-tokens`)."), "dim", color))


def _print_model_sets(sets: ModelSetList, color: bool) -> None:
    if not sets.selectable:
        reason = f": {sets.reason}" if sets.reason else "."
        print(fmt.clean(f"This template doesn't take a model set{reason}"))
        _print_gated_sets(sets, color)
        return
    if not sets.model_sets:
        print("No model sets for this template.")
        return
    rows = [[m.slug, m.name or "-", m.task or "-", str(len(m.items)), fmt.bytes_human(m.total_size_bytes),
             _model_set_vram(m.min_vram_gb, m.min_vram_estimated),
             _model_set_licenses([x.license for x in m.licenses], m.license_unknown_count)] for m in sets.model_sets]
    fmt.render_table(["SLUG", "NAME", "TASK", "FILES", "SIZE", "MIN VRAM", "LICENSE"], rows,
                     aligns=["l", "l", "l", "r", "r", "r", "l"], enabled=color)
    print(fmt.paint("Pass SLUG to `meshive pod-create --model-set` (one set per pod). -o json lists each set's files "
                    "and workflows.", "dim", color))
    _print_gated_sets(sets, color)


def _serving_label(s: Serving) -> str:
    return s.model_name or s.api_model_id or "-"


def _serving_status_cell(s: Serving) -> str:
    cell = fmt.status_cell(s.status)
    return f"{cell} (paused)" if s.paused else cell


def _print_servings(servings: list[Serving], color: bool) -> None:
    if not servings:
        print("No servings.")
        return
    rows = []
    colors = []
    for s in servings:
        healthy = "-" if s.healthy_replicas is None else str(s.healthy_replicas)
        rows.append([_serving_label(s), str(s.serving_id), _serving_status_cell(s),
                     f"{s.current_replicas} ({s.min_replicas}-{s.max_replicas})", healthy,
                     fmt.money_hourly(s.price_per_hour) if s.billing_active else "-"])
        colors.append([None, None, fmt.status_color(s.status), None, None, None])
    fmt.render_table(
        ["NAME", "ID", "STATUS", "REPLICAS", "HEALTHY", "PRICE/HR"],
        rows,
        aligns=["l", "r", "l", "l", "r", "r"],
        colors=colors,
        enabled=color,
    )


def _print_serving(s: Serving, color: bool) -> None:
    healthy = "" if s.healthy_replicas is None else f", {s.healthy_replicas} healthy"
    print(f"name:      {fmt.clean(_serving_label(s))}")
    print(f"id:        {s.serving_id}")   # lookup key
    print(f"workspace: {fmt.clean(s.namespace_name)}")
    print(f"model id:  {fmt.clean(s.api_model_id or '-')}")
    print(f"framework: {fmt.clean(s.framework or '-')}")
    print(f"status:    {fmt.paint(fmt.clean(_serving_status_cell(s)), fmt.status_color(s.status), color)}")
    print(f"replicas:  {s.current_replicas} running, {s.min_replicas}-{s.max_replicas} configured{healthy}")
    print(f"endpoint:  {fmt.clean(s.endpoint_url or '-')}")
    print(f"price/hr:  {fmt.money_hourly(s.price_per_hour) if s.billing_active else '-'}")


def _task_gpu(t: Task) -> str:
    if not t.gpu_model:
        return "cpu"
    return f"{t.gpu_count}x {t.gpu_model}" if t.gpu_count else t.gpu_model


def _files(n: int) -> str:
    return f"{fmt.count(n)} file{'' if n == 1 else 's'}"


def _positive(value: int | None) -> bool:
    return value is not None and value > 0


def _ahead(dt: datetime | None, now: datetime) -> str | None:
    """A time still ahead → 'in a few seconds' / 'in 3 minutes'. None if unknown or already past."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    seconds = (dt - now).total_seconds()
    if seconds <= 0:
        return None
    return "in a few seconds" if seconds < 60 else fmt.relative_time(dt, now=now)


def _outputs_total_known(o: TaskOutputsStatus) -> bool:
    """The server knows how much will be uploaded. Some tasks don't report a total while they are saved."""
    return _positive(o.files_total) or _positive(o.bytes_total)


def _outputs_progress(o: TaskOutputsStatus) -> tuple[int, int] | None:
    """(files so far, files to upload) when the total is known. Files over the limit aren't uploaded, so they aren't
    in it."""
    planned = o.files_to_upload
    if o.files_so_far is None or planned is None or planned <= 0:
        return None
    return o.files_so_far, planned


def _outputs_bytes_done(o: TaskOutputsStatus) -> int | None:
    return o.bytes_saved if o.bytes_saved is not None else o.bytes_so_far


def _outputs_known_parts(o: TaskOutputsStatus, *, bytes_of_total: bool = True) -> list[str | None]:
    """'48/126 files', '41.2 of 108.6 MiB' — progress against a known total."""
    progress = _outputs_progress(o)
    done = _outputs_bytes_done(o)
    if bytes_of_total and done is not None and _positive(o.bytes_total):
        size = fmt.bytes_of(done, o.bytes_total)
    else:
        size = fmt.bytes_human(done) if _positive(done) else None
    return [f"{fmt.count(progress[0])}/{_files(progress[1])}" if progress else None, size]


def _outputs_unknown_parts(o: TaskOutputsStatus, *, so_far: bool = True) -> list[str | None]:
    """'48 files so far', '41.2 MiB' — what has come in, when the total isn't known."""
    done = o.bytes_so_far if o.bytes_so_far is not None else o.bytes_saved
    files = f"{_files(o.files_so_far)}{' so far' if so_far else ''}" if _positive(o.files_so_far) else None
    return [files, fmt.bytes_human(done) if _positive(done) else None]


def _outputs_over_limit(o: TaskOutputsStatus) -> str | None:
    """Said while saving, so it isn't news once the outputs are saved."""
    if not _positive(o.files_over_limit):
        return None
    limit = f"{fmt.count(o.files_limit)}-file limit" if o.files_limit is not None else "file limit"
    return f"{fmt.count(o.files_over_limit)} over the {limit} won't be saved"


def _outputs_asset(o: TaskOutputsStatus) -> str:
    """' as my-run (asset_abc)', or '' when the server didn't name the asset."""
    if o.asset_name and o.asset_id:
        return f" as {o.asset_name} ({o.asset_id})"
    if o.asset_id or o.asset_name:
        return f" as {o.asset_id or o.asset_name}"
    return ""


def _task_outputs_partial_note(o: TaskOutputsStatus) -> str | None:
    """'Only 2,000 of 2,431 output files were saved — 431 were over the 2,000-file limit.' The limit is named only
    when it is the whole reason. None when the server didn't count any missing file."""
    saved = o.files_saved or 0
    not_saved = o.files_not_saved or 0
    if not_saved <= 0:
        return None
    note = f"Only {fmt.count(saved)} of {fmt.count(saved + not_saved)} output files were saved"
    over = o.files_over_limit or 0
    if over > 0 and over == not_saved and o.files_limit is not None:
        return f"{note} — {fmt.count(over)} were over the {fmt.count(o.files_limit)}-file limit."
    return f"{note}."


def _task_outputs_line(o: TaskOutputsStatus, *, now: datetime | None = None) -> str | None:
    """The task detail's outputs: line, in the console's words. None while the task runs."""
    now = now or datetime.now(timezone.utc)
    known = _outputs_total_known(o)
    phase = o.phase
    if phase == "preparing":
        parts = ["preparing to save", "scanning /outputs"]
    elif phase == "uploading":
        if known:
            parts = ["uploading", *_outputs_known_parts(o), _outputs_over_limit(o)]
        else:
            parts = ["uploading", *_outputs_unknown_parts(o), "total not known yet"]
    elif phase == "retrying":
        next_try = _ahead(o.next_attempt_at, now)
        parts = ["retrying the upload", *(_outputs_known_parts(o) if known else _outputs_unknown_parts(o)),
                 f"next try {next_try}" if next_try else ("retrying now" if o.next_attempt_at else None),
                 _outputs_over_limit(o) if known else None]
    elif phase == "registering":
        expected = _ahead(o.expected_in_assets_at, now)
        parts = ["adding to Assets",
                 *(_outputs_known_parts(o, bytes_of_total=False) if known
                   else _outputs_unknown_parts(o, so_far=False)),
                 f"expected {expected}" if expected else None,
                 _outputs_over_limit(o) if known else None]
    elif phase in ("saved", "partially_saved"):
        lead = "saved to Assets" if phase == "saved" else "partly saved to Assets"
        if o.asset_deleted:
            parts = [f"{lead}, but the asset has since been deleted"]
        else:
            parts = [lead + _outputs_asset(o),
                     _files(o.files_saved) if _positive(o.files_saved) else None,
                     fmt.bytes_human(o.bytes_saved) if _positive(o.bytes_saved) else None]
    elif phase == "not_saved":
        parts = ["not saved"]
    elif phase == "discarded":
        kept = _outputs_asset(o) if o.asset_id and not o.asset_deleted else ""
        parts = ["upload discarded", f"the files uploaded before that are in Assets{kept}" if kept else None]
    elif phase == "empty":
        parts = ["no output files"]
    elif phase and phase != "running":
        parts = [phase]                 # a phase this version doesn't know yet
    else:
        return None
    return " · ".join(p for p in parts if p)


# The OUTPUTS column of `meshive tasks`: phase → (text, color).
_TASK_OUTPUTS_CELLS = {
    "preparing": ("preparing", "cyan"),
    "uploading": ("uploading", "cyan"),
    "retrying": ("retrying", "yellow"),
    "registering": ("adding to Assets", "cyan"),
    "saved": ("saved", "green"),
    "partially_saved": ("partly saved", "yellow"),
    "not_saved": ("not saved", "red"),
    "discarded": ("discarded", "gray"),
    "empty": ("no files", "dim"),
}


def _task_outputs_cell(o: TaskOutputsStatus | None) -> tuple[str, str | None]:
    if o is None or not o.phase or o.phase == "running":
        return "-", "dim"
    text, color = _TASK_OUTPUTS_CELLS.get(o.phase, (o.phase, None))
    progress = _outputs_progress(o) if _outputs_total_known(o) else None
    if o.phase == "uploading" and progress:
        text = f"uploading {fmt.count(progress[0])}/{fmt.count(progress[1])}"
    elif o.phase == "partially_saved":
        saved = o.files_saved or 0
        text = f"partly saved {fmt.count(saved)}/{fmt.count(saved + (o.files_not_saved or 0))}"
    return text, color


def _print_tasks(tasks: list[Task], color: bool) -> None:
    if not tasks:
        print("No tasks.")
        return
    # Servers that predate the outputs status don't send it: the table keeps its old columns then.
    with_outputs = any(t.outputs is not None for t in tasks)
    rows = []
    colors = []
    for t in tasks:
        outputs, outputs_color = _task_outputs_cell(t.outputs)
        rows.append([t.name or "-", t.task_id, fmt.status_cell(t.status), *([outputs] if with_outputs else []),
                     _task_gpu(t), fmt.money(t.cost_so_far), fmt.relative_time(t.created_at)])
        colors.append([None, None, fmt.status_color(t.status), *([outputs_color] if with_outputs else []),
                       None, None, "dim"])
    fmt.render_table(
        ["NAME", "ID", "STATUS", *(["OUTPUTS"] if with_outputs else []), "GPU", "COST", "CREATED"],
        rows,
        aligns=["l", "l", "l", *(["l"] if with_outputs else []), "l", "r", "l"],
        colors=colors,
        enabled=color,
    )


def _print_task(t: Task, color: bool) -> None:
    def when(dt):
        return f"{fmt.relative_time(dt)} ({dt.isoformat()})" if dt else "-"

    print(f"name:        {fmt.clean(t.name or '-')}")
    print(f"id:          {fmt.clean(t.task_id)}")   # lookup key
    print(f"workspace:   {fmt.clean(t.namespace_name)}")
    print(f"status:      {fmt.paint(fmt.clean(fmt.status_cell(t.status)), fmt.status_color(t.status), color)}")
    print(f"pod:         {fmt.clean(t.pod_name or '-')}")
    print(f"image:       {fmt.clean(t.image or '-')}")
    if t.project is not None and t.project.repo:
        ref = f" ({t.project.ref})" if t.project.ref else ""
        print(f"repo:        {fmt.clean(t.project.repo + ref)}")
        print(f"entry file:  {fmt.clean(t.project.entrypoint)}")
    print(f"gpu:         {fmt.clean(_task_gpu(t))}")
    print(f"cpu/ram:     {t.cpu_cores} cores / {t.ram_gb} GiB")
    print(f"price/hr:    {fmt.money_hourly(t.price_per_hour)}")
    print(f"cost so far: {fmt.money(t.cost_so_far)}")
    print(f"total cost:  {fmt.money(t.total_cost)}")
    print(f"created:     {when(t.created_at)}")
    print(f"started:     {when(t.container_running_at)}")
    print(f"finished:    {when(t.finished_at)}")
    if t.exit_code is not None:
        print(f"exit code:   {t.exit_code}")
    if t.failure_reason:
        print(fmt.paint(fmt.clean(f"failure:     {t.failure_reason}"), "red", color))
    if t.failed_asset_id:
        print(fmt.paint(fmt.clean(f"failed on:   input asset {t.failed_asset_id}"), "red", color))
    if t.outputs is not None:
        line = _task_outputs_line(t.outputs)
        if line:
            print(fmt.paint(fmt.clean(f"outputs:     {line}"), "red" if t.outputs.phase == "not_saved" else None,
                            color))
        note = _task_outputs_partial_note(t.outputs) if t.outputs.phase == "partially_saved" else None
        if note:
            print(fmt.paint(f"             {note}", "yellow", color))
    elif t.output_upload_state and t.output_upload_state not in ("skipped", "discarded"):
        # A server that predates the outputs status: show its raw upload counters.
        files = f"{t.output_files_completed or 0} of {t.output_files_declared or 0} files"
        size = f"{fmt.bytes_human(t.output_bytes_completed)} of {fmt.bytes_human(t.output_bytes_declared)}"
        print(f"outputs:     {fmt.clean(t.output_upload_state)}, {files}, {size}")
    if t.output_include:
        print(f"output filter: {fmt.clean(', '.join(t.output_include))}")
    if t.output_upload_last_error:
        print(fmt.paint(fmt.clean(f"upload error: {t.output_upload_last_error}"), "red", color))
    if t.outputs_purged_at:
        # Only the task's log is deleted after its retention period; the outputs stay in Assets.
        print(f"log:         deleted {fmt.relative_time(t.outputs_purged_at)}")
    if t.input_assets:
        print()
        rows = [[a.name or "-", a.asset_id, a.target_dir or "-"] for a in t.input_assets]
        colors = [[None, None, "red" if a.asset_id == t.failed_asset_id else None] for a in t.input_assets]
        fmt.render_table(["INPUT", "ID", "DIR"], rows, colors=colors, enabled=color)


_STORAGE_PROVIDER_LABELS = {"meshive_r2": "managed", "user_s3": "s3", "external": "external"}


def _storage_label(provider: str | None) -> str:
    """meshive_r2 → managed, user_s3 → s3, external → external. Anything else as-is."""
    if not provider:
        return "-"
    return _STORAGE_PROVIDER_LABELS.get(provider.lower(), provider)


def _print_assets(assets: list[Asset], page: AssetPage, color: bool) -> None:
    if not assets:
        print("No assets.")
    else:
        rows = []
        colors = []
        for a in assets:
            rows.append([a.name or "-", a.asset_id, a.asset_type or "-", fmt.status_cell(a.status),
                         fmt.bytes_human(a.size_bytes), "-" if a.file_count is None else str(a.file_count),
                         _storage_label(a.storage_provider), fmt.relative_time(a.updated_at)])
            colors.append([None, None, None, fmt.status_color(a.status), None, None, None, "dim"])
        fmt.render_table(
            ["NAME", "ID", "TYPE", "STATUS", "SIZE", "FILES", "STORAGE", "UPDATED"],
            rows,
            aligns=["l", "l", "l", "l", "r", "r", "l", "l"],
            colors=colors,
            enabled=color,
        )
    if page.page > page.pages:
        print(fmt.paint(f"Page {page.page} is past the end: {page.total} asset"
                        f"{'s' if page.total != 1 else ''} on {page.pages} page{'s' if page.pages != 1 else ''}.",
                        "dim", color))
    elif page.pages > 1:
        print(fmt.paint(f"Page {page.page} of {page.pages} ({page.total} assets). Use --page to see more.",
                        "dim", color))


def _print_asset(a: Asset, color: bool) -> None:
    status = fmt.status_cell(a.status)
    if a.status_reason:
        status += f" ({a.status_reason})"
    print(f"name:       {fmt.clean(a.name or '-')}")
    print(f"id:         {fmt.clean(a.asset_id)}")   # lookup key
    print(f"workspace:  {fmt.clean(a.namespace_name or '-')}")
    print(f"type:       {fmt.clean(a.asset_type or '-')}")
    print(f"status:     {fmt.paint(fmt.clean(status), fmt.status_color(a.status), color)}")
    print(f"storage:    {fmt.clean(_storage_label(a.storage_provider))}")
    if a.size_bytes is None:
        print("size:       not measured yet")
    else:
        print(f"size:       {fmt.bytes_human(a.size_bytes)} in {a.file_count} file{'s' if a.file_count != 1 else ''}")
    if a.upload_status and a.upload_status != "ready":
        upload = "interrupted" if a.stale else a.upload_status
        print(f"upload:     {fmt.paint(fmt.clean(upload), 'red' if upload in ('failed', 'interrupted') else 'yellow', color)}")
    print(f"source:     {fmt.clean(a.ingest_source or '-')}")
    print(f"created by: {fmt.clean(a.created_by or '-')}")
    print(f"created:    {fmt.relative_time(a.created_at)}")
    print(f"updated:    {fmt.relative_time(a.updated_at)}")
    if a.in_use:
        where = ", ".join(f"{c.kind or '?'} {c.name or c.identifier or '?'}" for c in a.active_usage_contexts)
        print(f"in use:     yes{f' ({fmt.clean(where)})' if where else ''}")
    if a.import_failure_reason:
        print(fmt.paint(fmt.clean(f"import failed: {a.import_failure_reason}"), "red", color))
    if a.files:
        print()
        shown = a.files[:_ASSET_FILE_ROWS]
        rows = [[f.path, fmt.bytes_human(f.size_bytes), fmt.status_cell(f.status)] for f in shown]
        colors = [[None, None, fmt.status_color(f.status)] for f in shown]
        fmt.render_table(["FILE", "SIZE", "STATUS"], rows, aligns=["l", "r", "l"], colors=colors, enabled=color)
        if len(a.files) > len(shown):
            print(fmt.paint(f"... and {len(a.files) - len(shown)} more files (-o json lists them all).", "dim", color))


_ASSET_FILE_ROWS = 50


def _print_asset_storage(s: AssetStorage, color: bool) -> None:
    print(f"managed:       {fmt.bytes_human(s.managed_bytes)}")
    print(f"price:         {fmt.money_per_gib(s.price_per_gb_month)} per GiB-month")
    print(f"est. monthly:  {fmt.money(s.estimated_monthly_cost)}")
    state = s.credit_state or "-"
    tone = None
    if s.credit_state == "grace":
        tone = "yellow"
        if s.blocks_at:
            state += f" (uploads block {fmt.relative_time(s.blocks_at)})"
    elif s.credit_state == "blocked" or s.credit_blocked:
        tone = "red"
        if s.purge_deadline_at:
            state += f" (managed assets are deleted {fmt.relative_time(s.purge_deadline_at)} unless credit is added)"
    print(f"credit:        {fmt.paint(fmt.clean(state), tone, color)}")
    print(f"billing credit: {'available' if s.paid_balance_available else 'none (pods and tasks cannot start)'}")


def _print_api_keys(keys: list[ApiKey], color: bool) -> None:
    if not keys:
        print("No API keys.")
        return
    rows = []
    colors = []
    for k in keys:
        rows.append([
            k.name or "-", str(k.key_id), k.prefix, ",".join(k.scopes) or "-",
            fmt.status_cell(k.status), fmt.relative_time(k.created_at),
            fmt.relative_time(k.last_used_at) if k.last_used_at else "never",
            fmt.relative_time(k.expires_at) if k.expires_at else "never",
        ])
        colors.append([None, None, None, None, fmt.status_color(k.status), "dim", "dim", "dim"])
    fmt.render_table(
        ["NAME", "ID", "PREFIX", "SCOPES", "STATUS", "CREATED", "LAST USED", "EXPIRES"],
        rows,
        aligns=["l", "r", "l", "l", "l", "l", "l", "l"],
        colors=colors,
        enabled=color,
    )


_OUTCOME_COLORS = {"accepted": "green", "refused": "yellow", "error": "red"}


def _activity_key(key_name: str | None, key_prefix: str | None, key_id: int | None) -> str:
    if key_name:
        return key_name
    if key_prefix:
        return key_prefix
    return f"#{key_id}" if key_id is not None else "-"


def _activity_target(event: ActivityEvent) -> str:
    """What the request was about, from its path: "pod my-pod in ws-1", "machine mac-1", "storage in ws-1"."""
    target = event.resource_type or ""
    if event.resource_id:
        target = f"{target} {event.resource_id}".strip()
    elif event.machine_id:
        target = f"{target} on machine {event.machine_id}".strip()
    if event.workspace:
        target = f"{target} in {event.workspace}" if target else event.workspace
    return target or "-"


def _activity_result(event: ActivityEvent) -> str:
    result = event.outcome or "-"
    if event.outcome != "accepted":
        detail = f"{event.status_code}" + (f" {event.error_title}" if event.error_title else "")
        result = f"{result} ({detail})" if event.status_code else result
    return f"{result}, replayed" if event.replayed else result


def _print_activity_events(page: ActivityPage, offset: int, color: bool) -> None:
    events: list[ActivityEvent] = page.items  # type: ignore[assignment]
    if not events:
        print("No API-key activity in this period.")
        return
    rows, colors = [], []
    for e in events:
        key = _activity_key(e.key_name, e.key_prefix, e.key_id) + (" (revoked)" if e.key_revoked else "")
        rows.append([fmt.utc_time(e.created_at), key, e.source or "-", e.action or "-", _activity_target(e),
                     _activity_result(e)])
        colors.append(["dim", "gray" if e.key_revoked else None, None, None, None, _OUTCOME_COLORS.get(e.outcome)])
    fmt.render_table(["TIME", "KEY", "SOURCE", "ACTION", "TARGET", "RESULT"], rows, colors=colors, enabled=color)
    if page.total is not None and page.total > offset + len(events):
        print()
        print(fmt.paint(f"Showing {offset + 1}-{offset + len(events)} of {page.total}. Older ones: "
                        f"--offset {offset + len(events)}, or narrow with --since/--until/--key/--outcome/--action.",
                        "dim", color))


def _print_activity_reads(page: ActivityPage, color: bool) -> None:
    reads: list[ReadActivity] = page.items  # type: ignore[assignment]
    if not reads:
        print("No read requests in this period.")
        return
    rows = [[fmt.utc_time(r.hour), _activity_key(r.key_name, r.key_prefix, r.key_id), r.source or "-",
             r.resource_type or "-", f"{r.count:,}"] for r in reads]
    fmt.render_table(["HOUR", "KEY", "SOURCE", "RESOURCE", "COUNT"], rows, aligns=["l", "l", "l", "l", "r"],
                     colors=[["dim", None, None, None, None] for _ in reads], enabled=color)


def _print_credit(c: Credit, color: bool) -> None:
    print(f"balance:         {fmt.money(c.balance)}")
    if c.auto_recharge:
        recharge = f"on (add {fmt.money(c.auto_recharge_amount)} when below {fmt.money(c.auto_recharge_threshold)})"
    else:
        recharge = "off"
    print(f"auto-recharge:   {recharge}")
    print(f"payment method:  {'on file' if c.has_default_payment_method else 'none'}")
    if c.deletion_scheduled_at is not None:
        ran_out = f" (the credit ran out {fmt.relative_time(c.depleted_at)})" if c.depleted_at else ""
        print(fmt.paint(f"Pods and storage volumes in the workspaces you pay for are deleted for good at "
                        f"{fmt.utc_time(c.deletion_scheduled_at)}{ran_out}. Add credit before then to keep them.", "red", color))


def _print_credit_history(entries: list[CreditHistoryEntry], color: bool) -> None:
    if not entries:
        print("No credit history.")
        return
    rows = [[fmt.date_str(e.created_at.date() if e.created_at else None), fmt.money(e.amount),
             e.payment_method or "-", fmt.yes_no(e.is_paid), str(e.entry_id)] for e in entries]
    colors = [[None, "red" if e.amount < 0 else None, None, None, None] for e in entries]
    fmt.render_table(["DATE", "AMOUNT", "METHOD", "PAID", "ID"], rows,
                     aligns=["l", "r", "l", "l", "r"], colors=colors, enabled=color)


# =============================================================================
# Command handlers — (client, args, output, color) -> exit code
# =============================================================================

def _emit(output: str, raw: object, ids: list[str], show) -> None:
    """Print in the selected format. json = raw payload, name = IDs only, table = human renderer (show)."""
    if output == "json":
        print(json.dumps(raw, indent=2, ensure_ascii=False))
    elif output == "name":
        for value in ids:
            print(fmt.clean(value))
    else:
        show()


Handler = Callable[[Meshive, argparse.Namespace, str, bool], int]


def _cmd_me(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    me = client.me()
    _emit(output, me.raw, [me.email], lambda: _print_whoami(me, color))
    return 0


def _cmd_workspaces(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    workspaces = client.list_workspaces(include_personal=getattr(args, "include_personal", False))
    _emit(output, [w.raw for w in workspaces], [w.namespace_name for w in workspaces],
          lambda: _print_workspaces(workspaces, color))
    return 0


def _cmd_workspace(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    ws = client.get_workspace(args.workspace)
    _emit(output, ws.raw, [ws.namespace_name], lambda: _print_workspace(ws, color))
    return 0


def _cmd_members(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    members = client.list_members(args.workspace)
    _emit(output, [m.raw for m in members], [m.user for m in members],
          lambda: _print_members(members, color))
    return 0


def _cmd_pods(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    if args.all_workspaces and args.workspace:
        print("Error: pass a workspace or --all, not both.", file=sys.stderr)
        return 2
    statuses = _parse_status_filter(args.status)
    code = _reject_unknown_statuses(statuses, POD_STATUSES)
    if code:
        return code
    raw_pods = _gather_all_pods(client) if args.all_workspaces else client.list_pods(args.workspace)
    pods = _filter_pods(raw_pods, statuses, args.rental, args.name)
    _emit(output, [p.raw for p in pods], [p.pod_name for p in pods],
          lambda: _print_pods(pods, color, show_workspace=args.all_workspaces))
    return 0


def _cmd_pod(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    if args.wait and args.wait.lower() not in POD_STATUSES:
        print(f"Error: unknown status: {args.wait}. "
              f"Valid: {', '.join(POD_STATUSES)}.", file=sys.stderr)
        return 2
    pod = (
        client.wait_for_pod(args.pod_name, args.workspace,
                            until=args.wait, timeout=args.wait_timeout)
        if args.wait else client.get_pod(args.pod_name, args.workspace)
    )
    _emit(output, pod.raw, [pod.pod_name], lambda: _print_pod(pod, color, args.show_secrets))
    return 0


def _cmd_pod_metrics(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    metrics = client.get_pod_metrics(args.pod_name, args.workspace)
    _emit(output, metrics.raw, [metrics.pod_name], lambda: _print_pod_metrics(metrics, color))
    return 0


def _print_transactions(transactions: list[Transaction], color: bool) -> None:
    if not transactions:
        # Finished operations drop out of the list — an empty list means "nothing in progress", not "no failures".
        print("No in-flight pod operations.")
        return
    rows = []
    colors = []
    for t in transactions:
        rows.append([
            t.user_alias or t.resource_name or "-", str(t.transaction_id), t.action or "-",
            fmt.status_cell(t.status), t.step or "-",
            _txn_progress(t),
            fmt.clean(t.detail) if t.detail else "-",
            fmt.relative_time(t.updated_at),
        ])
        colors.append([None, None, None, fmt.status_color(t.status), None, None, None, "dim"])
    fmt.render_table(
        ["POD", "TXN", "ACTION", "STATUS", "STEP", "PROGRESS", "DETAIL", "UPDATED"],
        rows, colors=colors, enabled=color)
    for t in transactions:
        _print_init_logs(t, color)


def _print_init_logs(t: Transaction, color: bool) -> None:
    """If an input asset download failed, a few lines from the end of that container's log — the same excerpt as the console's failure card (sanitized by the server)."""
    for log in t.init_logs:
        if not log.lines:
            continue
        print()
        print(fmt.paint(f"txn {t.transaction_id} {log.container} log"
                        f"{' (before restart)' if log.previous else ''}:", "dim", color))
        for line in log.lines[-_INIT_LOG_LINES:]:
            print(f"  {fmt.clean(line)}")


_INIT_LOG_LINES = 10


def _print_transaction(t: Transaction, color: bool) -> None:
    print(f"pod:         {fmt.clean(t.user_alias or '-')} ({fmt.clean(t.resource_name or '-')})")
    print(f"transaction: {t.transaction_id}")
    print(f"action:      {fmt.clean(t.action or '-')}")
    print(f"status:      {fmt.paint(fmt.clean(fmt.status_cell(t.status)), fmt.status_color(t.status), color)}")
    step = t.step or "-"
    if t.step_status:
        step += f" ({t.step_status})"
    progress = _txn_progress(t)
    if progress != "-":
        step += f", {progress}"
    print(f"step:        {fmt.clean(step)}")
    print(f"updated:     {fmt.relative_time(t.updated_at)}")
    if t.failure_reason:
        print(fmt.paint(fmt.clean(f"reason:      {t.failure_reason}"), "red", color))
    steps = sorted((s for s in t.raw.get("transactionSteps") or [] if isinstance(s, dict)), key=_step_sort_key)
    if steps:
        print()
        rows = [[str(s.get("step") or "-"), fmt.status_cell(str(s.get("status") or "")),
                 fmt.clean(str(s.get("detail") or "-")), fmt.relative_time(_parse_dt(s.get("updatedAt")))]
                for s in steps]
        colors = [[None, fmt.status_color(str(s.get("status") or "")), None, "dim"] for s in steps]
        fmt.render_table(["STEP", "STATUS", "DETAIL", "UPDATED"], rows, colors=colors, enabled=color)
    _print_init_logs(t, color)


def _step_sort_key(step: dict) -> datetime:
    """Steps in the order they happened (the server sends them sorted by name). Steps without a time keep their place."""
    at = _parse_dt(step.get("updatedAt")) or datetime.min
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _txn_progress(t: Transaction) -> str:
    """Progress; if bytes have stalled, append the phase name (verifying · waiting for storage)."""
    cell = "-" if t.progress is None else f"{t.progress * 100:.0f}%"
    if t.phase:
        cell = t.phase.replace("_", " ") if cell == "-" else f"{cell} {t.phase.replace('_', ' ')}"
    return cell


def _cmd_transactions(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    transactions = client.list_transactions(args.workspace)
    _emit(output, [t.raw for t in transactions], [str(t.transaction_id) for t in transactions],
          lambda: _print_transactions(transactions, color))
    return 0


def _cmd_transaction(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    t = client.get_transaction(args.transaction_id, args.workspace)
    _emit(output, t.raw, [str(t.transaction_id)], lambda: _print_transaction(t, color))
    return 0


def _cmd_storages(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    statuses = _parse_status_filter(args.status)
    code = _reject_unknown_statuses(statuses, POD_STATUSES)
    if code:
        return code
    storages = _filter_storages(client.list_storages(args.workspace), statuses, args.storage_type, args.name)
    _emit(output, [s.raw for s in storages], [s.pv_name for s in storages],
          lambda: _print_storages(storages, color))
    return 0


def _cmd_storage(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    storage = client.get_storage(args.storage_name, args.workspace)
    _emit(output, storage.raw, [storage.pv_name], lambda: _print_storage(storage, color))
    return 0


def _cmd_machines(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    statuses = _parse_status_filter(args.status)
    machines = _filter_machines(client.list_machines(), statuses, args.machine_type, args.name)
    _emit(output, [m.raw for m in machines], [m.machine_id for m in machines],
          lambda: _print_machines(machines, color))
    return 0


def _cmd_machine(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    machine = client.get_machine(args.machine_id)
    windows = None
    if output == "table" and isinstance(machine, MachineDetail):
        try:
            windows = client.list_maintenance(args.machine_id)
        except NotFoundError:
            windows = None      # a server older than the maintenance listing: the block is left out
    _emit(output, machine.raw, [machine.machine_id], lambda: _print_machine(machine, color, windows))
    return 0


def _cmd_maintenance(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    windows = client.list_maintenance(args.machine_id)
    _emit(output, [w.raw for w in windows], [str(w.id) for w in windows], lambda: _print_maintenance(windows, color))
    return 0


def _cmd_machine_history(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    if args.stress_test:
        result = client.get_stress_test(args.machine_id)
        _emit(output, result.raw, [result.status or ""], lambda: _print_stress_test(result, color))
        return 0
    events = client.get_downtime_history(args.machine_id, start_date=args.since, end_date=args.until)
    _emit(output, [e.raw for e in events], [e.timestamp.isoformat() if e.timestamp else "" for e in events],
          lambda: _print_downtime(events, color))
    return 0


def _cmd_host_messages(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    messages = client.list_host_messages(machine_id=args.machine_id, unread_only=args.unread)
    _emit(output, [m.raw for m in messages], [str(m.id) for m in messages],
          lambda: _print_host_messages(messages, color))
    return 0


def _cmd_payouts(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    account = client.get_payout_account()
    payouts = client.list_payouts(start_date=args.since, end_date=args.until)
    # Single-value resource: -o name prints only the amount waiting to be paid out, like `earnings`.
    _emit(output, {"account": account.raw, "payouts": [p.raw for p in payouts]}, [f"{account.pending_amount:.2f}"],
          lambda: _print_payouts(account, payouts, color))
    return 0


def _cmd_machine_metrics(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    metrics = client.get_machine_metrics(args.machine_id)
    _emit(output, metrics.raw, [metrics.machine_id], lambda: _print_machine_metrics(metrics, color))
    return 0


def _cmd_earnings(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    if args.days < 0:
        print("Error: --days must be 0 or greater.", file=sys.stderr)
        return 2
    earnings = client.get_earnings(start_date=args.since, end_date=args.until)
    # Single-value resource: -o name prints only the pending-settlement total (the number hosts ask about most).
    _emit(output, earnings.raw, [f"{earnings.accumulated_until_payout:.2f}"],
          lambda: _print_earnings(earnings, args.days, color))
    return 0


MACHINE_FILTERS_NOTE = ("The machine filters narrow the list only; `pod-create --min-cuda` places a GPU pod by CUDA. "
                        "A machine whose value isn't known is left out when its filter is given. "
                        "`-o json` lists every machine.")


def _add_machine_filters(parser: argparse.ArgumentParser, *, cuda: bool) -> None:
    parser.add_argument("--region", default=None, metavar="CODES",
                        help="Only machines in these countries, two-letter codes, comma-separated, e.g. KR,US.")
    if cuda:
        parser.add_argument("--min-cuda", default=None, metavar="VERSION",
                            help="Only machines whose GPU driver supports at least this CUDA version, e.g. 12.8.")
    parser.add_argument("--min-uptime", type=float, default=None, metavar="PERCENT",
                        help="Only machines with at least this uptime, e.g. 99.")
    parser.add_argument("--min-download", type=int, default=None, metavar="MBPS",
                        help="Only machines with at least this measured download speed.")
    parser.add_argument("--min-upload", type=int, default=None, metavar="MBPS",
                        help="Only machines with at least this measured upload speed.")


def _machine_filters(args: argparse.Namespace) -> dict:
    given = {"region": args.region, "min_cuda": getattr(args, "min_cuda", None), "min_uptime": args.min_uptime,
             "min_download_mbps": args.min_download, "min_upload_mbps": args.min_upload}
    return {k: v for k, v in given.items() if v is not None}


def _cmd_gpus(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    gpus = client.list_gpus(rental_type=args.rental, min_vram=args.vram, **_machine_filters(args))
    if args.model:
        gpus = [g for g in gpus if _contains(g.gpu_model, args.model)]
    _emit(output, [g.raw for g in gpus], [g.gpu_model for g in gpus], lambda: _print_gpus(gpus, color))
    return 0


def _cmd_cpus(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    lines = client.list_cpus(rental_type=args.rental, **_machine_filters(args))
    _emit(output, [c.raw for c in lines], [c.cpu_line for c in lines], lambda: _print_cpus(lines, color))
    return 0


def _cmd_templates(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    templates = client.list_templates(args.workspace, app_type=args.app_type)
    if args.name:
        templates = [t for t in templates if _contains(t.name, args.name)]
    _emit(output, [t.raw for t in templates], [str(t.template_id) for t in templates],
          lambda: _print_templates(templates, color))
    return 0


def _cmd_template(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    template = client.get_template(args.template_id, workspace=args.workspace)
    _emit(output, template.raw, [str(template.template_id)], lambda: _print_template(template, color))
    return 0


def _cmd_model_sets(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    sets = client.list_model_sets(args.workspace, args.template_id)
    _emit(output, sets.raw, [m.slug for m in sets], lambda: _print_model_sets(sets, color))
    return 0


def _cmd_servings(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    statuses = _parse_status_filter(args.status)
    code = _reject_unknown_statuses(statuses, SERVING_STATUSES)
    if code:
        return code
    servings = _filter_servings(client.list_servings(args.workspace), statuses, args.name)
    _emit(output, [s.raw for s in servings], [str(s.serving_id) for s in servings],
          lambda: _print_servings(servings, color))
    return 0


def _cmd_serving(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    serving = client.get_serving(args.serving_id, **write_cli._where(args))
    _emit(output, serving.raw, [str(serving.serving_id)], lambda: _print_serving(serving, color))
    return 0


def _cmd_tasks(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    statuses = _parse_status_filter(args.status)
    code = _reject_unknown_statuses(statuses, TASK_STATUSES)
    if code:
        return code
    tasks = client.list_tasks(args.workspace, status=sorted(statuses) or None,
                              limit=args.limit, offset=args.offset)
    if args.name:
        tasks = [t for t in tasks if _contains(t.name, args.name)]
    _emit(output, [t.raw for t in tasks], [t.task_id for t in tasks], lambda: _print_tasks(tasks, color))
    return 0


def _cmd_task(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    task = client.get_task(args.task_id, **write_cli._where(args))
    _emit(output, task.raw, [task.task_id], lambda: _print_task(task, color))
    return 0


def _cmd_assets(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    page = client.list_assets(args.workspace, asset_type=args.asset_type, status=args.status,
                              page=args.page, page_size=args.page_size)
    assets = [a for a in page.items if _contains(a.name, args.name)] if args.name else page.items
    # json keeps the page metadata, but items are the --name filter result (the same set as table/name).
    raw = {**page.raw, "items": [a.raw for a in assets]}
    _emit(output, raw, [a.asset_id for a in assets], lambda: _print_assets(assets, page, color))
    return 0


def _cmd_asset(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    asset = client.get_asset(args.asset_id, **write_cli._where(args))
    _emit(output, asset.raw, [asset.asset_id], lambda: _print_asset(asset, color))
    return 0


def _print_saved(paths: list, color: bool) -> None:
    if not paths:
        print("No files to download.")
        return
    for path in paths:
        print(f"saved  {fmt.clean(str(path))}  {fmt.paint(fmt.bytes_human(path.stat().st_size), 'dim', color)}")
    print(fmt.paint(f"{len(paths)} file{'s' if len(paths) != 1 else ''} downloaded.", "dim", color))


def _cmd_asset_download(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    # download_asset fetches the URLs only once — for accounts without payment, daily egress is counted per issuance.
    paths = client.download_asset(args.asset_id, args.dir or fmt.folder_name(args.asset_id), paths=args.path,
                                  **write_cli._where(args))
    _emit(output, [str(p) for p in paths], [str(p) for p in paths], lambda: _print_saved(paths, color))
    return 0


def _cmd_task_outputs(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    if args.download:
        paths = client.download_task_outputs(args.task_id, args.download, **write_cli._where(args))
        _emit(output, [str(p) for p in paths], [str(p) for p in paths], lambda: _print_saved(paths, color))
        return 0
    outs = client.task_outputs(args.task_id, **write_cli._where(args))

    def show() -> None:
        if outs.expired:
            print("The outputs were deleted.")
        elif not outs.files:
            print("No output files.")
        else:
            fmt.render_table(["FILE", "SIZE"], [[f.path, fmt.bytes_human(f.size_bytes)] for f in outs.files],
                             aligns=["l", "r"], enabled=color)

    _emit(output, outs.raw, [f.path for f in outs.files], show)
    return 0


def _cmd_asset_storage(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    storage = client.get_asset_storage(args.workspace)
    # Single-value resource: -o name prints only the estimated monthly cost.
    _emit(output, storage.raw, [f"{storage.estimated_monthly_cost:.2f}"],
          lambda: _print_asset_storage(storage, color))
    return 0


def _cmd_api_keys(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    keys = client.list_api_keys()
    _emit(output, [k.raw for k in keys], [str(k.key_id) for k in keys], lambda: _print_api_keys(keys, color))
    return 0


def _cmd_activity(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    kind = "reads" if args.reads else "events"
    page = client.list_activity(kind=kind, key_id=args.key_id, outcome=args.outcome, action=args.action,
                                since=args.since, until=args.until, limit=args.limit, offset=args.offset)
    if kind == "reads":
        ids = [r.hour.isoformat() if r.hour else "" for r in page.items]  # type: ignore[union-attr]
        _emit(output, page.raw, ids, lambda: _print_activity_reads(page, color))
    else:
        _emit(output, page.raw, [str(e.id) for e in page.items],  # type: ignore[union-attr]
              lambda: _print_activity_events(page, args.offset, color))
    return 0


def _cmd_credit(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    credit = client.get_credit()
    # Single-value resource: -o name prints only the balance number (directly comparable in scripts).
    _emit(output, credit.raw, [f"{credit.balance:.2f}"], lambda: _print_credit(credit, color))
    return 0


def _cmd_credit_history(client: Meshive, args: argparse.Namespace, output: str, color: bool) -> int:
    entries = client.list_credit_history(start_date=args.since, end_date=args.until)
    _emit(output, [e.raw for e in entries], [str(e.entry_id) for e in entries],
          lambda: _print_credit_history(entries, color))
    return 0


# Command/alias → handler. Keep aliases in sync with build_parser's aliases.
_HANDLERS: dict[str, Handler] = {
    "me": _cmd_me, "whoami": _cmd_me,
    "workspaces": _cmd_workspaces, "ws": _cmd_workspaces,
    "workspace": _cmd_workspace,
    "members": _cmd_members,
    "pods": _cmd_pods,
    "pod": _cmd_pod,
    "pod-metrics": _cmd_pod_metrics,
    "transactions": _cmd_transactions, "txn": _cmd_transactions,
    "transaction": _cmd_transaction,
    "storages": _cmd_storages,
    "storage": _cmd_storage,
    "machines": _cmd_machines, "m": _cmd_machines,
    "machine": _cmd_machine,
    "machine-metrics": _cmd_machine_metrics,
    "maintenance": _cmd_maintenance,
    "machine-history": _cmd_machine_history,
    "host-messages": _cmd_host_messages,
    "earnings": _cmd_earnings,
    "payouts": _cmd_payouts,
    "gpus": _cmd_gpus,
    "cpus": _cmd_cpus,
    "templates": _cmd_templates,
    "template": _cmd_template,
    "model-sets": _cmd_model_sets,
    "servings": _cmd_servings,
    "serving": _cmd_serving,
    "tasks": _cmd_tasks,
    "task": _cmd_task,
    "assets": _cmd_assets,
    "asset": _cmd_asset,
    "asset-download": _cmd_asset_download,
    "task-outputs": _cmd_task_outputs,
    "asset-storage": _cmd_asset_storage,
    "api-keys": _cmd_api_keys, "keys": _cmd_api_keys,
    "activity": _cmd_activity,
    "credit": _cmd_credit,
    "credit-history": _cmd_credit_history,
    **write_cli.HANDLERS,
    "port-forward": forward_cli.cmd_forward,
}


_CERTIFICATE_DOCS = "https://docs.meshive.ai/sdk-cli/cli/troubleshooting/#certificate-errors"


def _certificate_hint(err: BaseException) -> str:
    """What to do when a request failed because a server's certificate wasn't accepted; "" for any other failure.

    The usual cause is a program that inspects HTTPS (an antivirus, a company proxy): it answers in the server's
    place with a certificate signed by its own root. The roots this computer trusts are trusted here too, so the
    error is left for a root that isn't among them, or for SSL_CERT_FILE / SSL_CERT_DIR naming other roots. Where
    OpenSSL says the certificate's dates or name are what is wrong, that is said instead.
    """
    chain: list[BaseException] = []
    link: BaseException | None = err
    while link is not None and link not in chain:
        chain.append(link)
        link = link.__cause__ or link.__context__
    refusal = next((exc for exc in chain if isinstance(exc, ssl.SSLCertVerificationError)), None)
    if refusal is None and not any("CERTIFICATE_VERIFY_FAILED" in str(exc) for exc in chain):
        return ""
    # OpenSSL's reason, when it did the checking. Windows and macOS report in their own words, without a code.
    code = getattr(refusal, "verify_code", None)
    named = [name for name in ("SSL_CERT_FILE", "SSL_CERT_DIR") if os.environ.get(name)]
    if code in (9, 10):         # not yet valid, expired
        fix = "Its dates don't include the time on this computer: check this computer's clock."
    elif code == 62:            # issued for another host name
        fix = ("It was issued for another host name: check MESHIVE_BASE_URL or --base-url, and whether something "
               "on this network answers in the server's place.")
    elif named:
        fix = (f"{' and '.join(named)} {'are' if len(named) > 1 else 'is'} set, so only the certificates named there "
               "are trusted: check that they include the root that signed this certificate, or unset "
               f"{'them' if len(named) > 1 else 'it'} to trust the roots this computer trusts.")
    else:
        fix = ("If an antivirus or a company proxy inspects HTTPS here, it answers with a certificate signed by its "
               "own root. Add that root to this computer's certificate store, or save it as a PEM file and set "
               "SSL_CERT_FILE to that file.")
    return f"The server's certificate was not accepted. {fix}\nSee {_CERTIFICATE_DOCS}"


def _cmd_login(args: argparse.Namespace) -> int:
    api_key = args.api_key or getpass.getpass("Meshive API key: ").strip()
    if not api_key:
        print("Error: no API key provided.", file=sys.stderr)
        return 1
    # base_url is decided *without reading* the credentials file — so a previously saved value doesn't leak into a new login.
    base_url = (args.base_url or os.getenv(_config.ENV_BASE_URL) or _config.DEFAULT_BASE_URL).rstrip("/")

    client = Meshive(api_key=api_key, base_url=base_url, timeout=args.timeout)
    try:
        me = client.me()  # validate the key before saving.
    except (MeshiveError, httpx.HTTPError) as err:
        print(fmt.clean(f"Error: could not verify API key against {base_url}: {err}"), file=sys.stderr)
        hint = _certificate_hint(err)
        if hint:
            print(hint, file=sys.stderr)
        return 1
    finally:
        client.close()

    # With the production default, base_url isn't saved (the default is implied). Only remembered for non-standard ones like dev.
    stored_base = base_url if base_url != _config.DEFAULT_BASE_URL else None
    path = _credentials.save(api_key, stored_base)
    print(fmt.clean(f"Logged in as {me.email} ({base_url})."))
    print(f"Credentials saved to {path}.")
    return 0


def _cmd_logout(args: argparse.Namespace) -> int:
    if _credentials.clear():
        print(f"Logged out. Removed {_credentials.credentials_path()}.")
    else:
        print("Not logged in (no saved credentials).")
    return 0


# Commands about the workspace itself: they never pick one for the caller.
_OWN_WORKSPACE_COMMANDS = frozenset({"workspace-update", "workspace-delete", "workspace-browser-sessions-revoke"})
# Commands that change something, spend credit or run something.
_CHANGES = re.compile(r"-(create|update|delete|stop|start|restart|submit|deploy|register|upload|import|watch|exec|connect"
                      r"|lock|unlock|preflight|roll|revoke|keep-running)$")
# Options named --workspace say where else to look, or narrow a list; leaving them out has its own meaning.


def _takes_workspace(parser: argparse.ArgumentParser) -> argparse.Action | None:
    """The command's WORKSPACE argument, when it has one that may be left out."""
    return next((a for a in parser._actions if a.dest == "workspace" and not a.option_strings), None)


class _Parser(argparse.ArgumentParser):
    """Reports a usage error as an exception while `quiet`, so that a command line can be read a second way."""
    quiet = False

    def error(self, message: str):
        if _Parser.quiet:
            raise _UsageError(self, message)
        super().error(message)


class _UsageError(Exception):
    def __init__(self, parser: argparse.ArgumentParser, message: str):
        super().__init__(message)
        self.parser, self.message = parser, message


def _commands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    return next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices


def _parse(argv: list[str]) -> argparse.Namespace:
    """The arguments, with WORKSPACE left out when the command line is one argument short: `pod-stop train-1` is the pod
    train-1 in the Personal space. A command line that names every argument is always read that way, options between
    the arguments included; only one that would be a usage error is tried again without WORKSPACE. (An optional
    positional can't do this: argparse would take NAME out of `pod-create WORKSPACE --template N NAME`.)"""
    parser = build_parser()
    _Parser.quiet = True
    try:
        if argv[:1] == ["pod-exec"] and "--" in argv:
            # What follows `--` belongs to the pod: `pod-exec train-1 -- python train.py` names no workspace
            parser.parse_args(argv[:argv.index("--")])
        return parser.parse_args(argv)
    except _UsageError as err:
        first = err
        if argv[:1] == ["ssh-key"]:             # argparse before Python 3.14 refuses FILE or ID after an option
            args, rest = build_parser().parse_known_args(argv)
            if args.target is None and len(rest) == 1 and not rest[0].startswith("-"):
                args.target = rest[0]
                return args
        short = build_parser()
        command = _commands(short).get(next((word for word in argv if not word.startswith("-")), ""))
        workspace = _takes_workspace(command) if command else None
        if workspace is not None and workspace.required and argv[0] not in _OWN_WORKSPACE_COMMANDS:
            command._actions.remove(workspace)
            command._positionals._group_actions.remove(workspace)
            command.set_defaults(workspace=None)
            try:
                return short.parse_args(argv)
            except _UsageError:
                pass                                # the first reading's error names every argument
    finally:
        _Parser.quiet = False
    first.parser.error(first.message)
    raise AssertionError("unreachable")  # pragma: no cover - error() exits


def _run_command(args: argparse.Namespace) -> int:
    if args.timeout <= 0:
        print("Error: --timeout must be greater than 0.", file=sys.stderr)
        return 2

    if args.command == "login":
        return _cmd_login(args)
    if args.command == "logout":
        return _cmd_logout(args)

    handler = _HANDLERS.get(args.command)
    if handler is None:  # pragma: no cover - unreachable (argparse rejects unknown commands)
        return 1

    output = args.output or ("json" if args.as_json else "table")
    color = fmt.color_enabled() and output == "table"
    client = Meshive(api_key=args.api_key, base_url=args.base_url, timeout=args.timeout)
    try:
        if (_takes_workspace(_commands(build_parser())[args.command]) is not None and args.workspace is None
                and not getattr(args, "all_workspaces", False)):
            # The workspace was left out: the Personal space.
            args.workspace = client._workspace_or_default(None)
            if _CHANGES.search(args.command):
                # `storage-create research` may be a forgotten argument, and with --yes no question would show where it runs
                name = getattr(client, "_default_workspace_name", None) or args.workspace
                print(fmt.clean(f"Using workspace {name}."), file=sys.stderr)
        return handler(client, args, output, color)
    except ValueError as err:
        # SDK argument validation failed (date format, --limit range, empty ID, ...) — a usage error before reaching the server.
        print(fmt.clean(f"Error: {err}"), file=sys.stderr)
        return 2
    except MeshiveError as err:
        # Includes the server's detail.message, so print it after stripping control characters.
        print(fmt.clean(f"Error: {err}"), file=sys.stderr)
        return 1
    finally:
        client.close()


# Commands whose words after `--` are a command for the pod, taken as they are. argparse's own handling of `--` with
# nargs="*" differs between Python versions (some drop a second `--` inside the command, some refuse options between
# the pod name and `--`), so the part after the first `--` is set aside before parsing; the parser has no COMMAND
# positional, so a word before `--` is still a usage error.
_COMMAND_TAIL = ("ssh",)


def _show_notices() -> None:
    """The server's notices as one line on stderr each, instead of Python's `file:line: category` form."""
    shown: set[str] = set()
    default = warnings.showwarning

    def show(message, category, *args, **kwargs):
        if not issubclass(category, MeshiveNotice):
            return default(message, category, *args, **kwargs)
        if str(message) not in shown:
            shown.add(str(message))
            print(fmt.clean(f"Note: {message}"), file=sys.stderr)
    warnings.simplefilter("always", MeshiveNotice)
    warnings.showwarning = show


def _make_output_safe(*, platform: str | None = None) -> None:
    """On Windows, output that doesn't go to a terminal is written in the computer's code page. One without `●` or a
    pod's name ended the command with an error; such a character is now a `?`. Programs in Git Bash read UTF-8."""
    if (platform or sys.platform) != "win32" or os.environ.get("PYTHONIOENCODING"):
        return
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8" if os.environ.get("MSYSTEM") else stream.encoding, errors="replace")


def main(argv: list[str] | None = None) -> int:
    _make_output_safe()
    with warnings.catch_warnings():
        _show_notices()
        return _main(argv)


def _main(argv: list[str] | None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    tail: list[str] | None = None
    if argv and argv[0] in _COMMAND_TAIL and "--" in argv:
        cut = argv.index("--")
        argv, tail = argv[:cut], argv[cut + 1:]
    args = _parse(argv)
    if tail is not None:
        args.cmd = tail

    if not args.command:
        build_parser().print_help()
        return 0

    try:
        return _run_command(args)
    except MeshiveError as err:
        # The client-construction step (bad base URL, ...) fails outside the inner try in _run_command.
        print(fmt.clean(f"Error: {err}"), file=sys.stderr)
        return 1
    except httpx.HTTPError as err:
        # Never reached the server, or the connection dropped (where a traceback used to leak through instead of a MeshiveError).
        target = getattr(getattr(err, "request", None), "url", None)
        where = f" {target}" if target else ""
        print(fmt.clean(f"Error: could not reach the Meshive API{where}: {err}"), file=sys.stderr)
        hint = _certificate_hint(err)
        if hint:
            print(hint, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130  # convention: 128 + SIGINT


if __name__ == "__main__":
    raise SystemExit(main())
