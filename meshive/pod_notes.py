"""What is wrong with a pod now, and what it loses or keeps costing when it is stopped, restarted, deleted or moved.

The CLI, the MCP server and your own tools say these things from here, in the same words. Each function takes a `Pod` (or
its saved folders) and returns sentences; [] or "" means there is nothing to say.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone

from .formatting import MISSING, _usd, format_hourly
from .models import Pod, PodStorage, WatchedFolders

__all__ = ["pod_deletion_notes", "pod_move_notes", "pod_status_notes", "pod_stop_notes", "removed_folders_note",
           "saved_folders_note"]

_NAMED_PATHS = 3


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _paths(paths: Iterable[str]) -> str:
    """Up to three paths by name, output folders first because results are what people miss, and how many more."""
    found = sorted(dict.fromkeys(p for p in paths if p), key=lambda p: not p.rstrip("/").endswith(("/output", "/outputs")))
    more = len(found) - _NAMED_PATHS
    return _and(found if more <= 0 else [*found[:_NAMED_PATHS], f"{more} other folder{'s' if more > 1 else ''}"])


def _disk_paths(pod: Pod) -> list[str]:
    """The paths of the disks Meshive made for the pod."""
    return [*(d["path"] for d in pod.scratch_disks or []), *(pod.folder_disks or [])]


def _unlisted_disk(pod: Pod) -> bool:
    """An older server: it says the pod has a scratch disk, but not where."""
    return pod.scratch_disks is None and bool(pod.has_unpreserved_workspace)


def _local(pod: Pod, leave_out: Iterable[str] = ()) -> list[PodStorage]:
    skip = set(leave_out)
    return [s for s in pod.linked_storages if s.storage_type == "hostPath" and s.pv_name not in skip]


def _label(storage: PodStorage) -> str:
    """'name' (10 GiB); capacity is MiB."""
    size = f" ({storage.capacity / 1024:g} GiB)" if storage.capacity else ""
    return f"'{storage.user_alias or storage.pv_name}'{size}"


def _at(moment: datetime | None, word: str = "at") -> str:
    """' at 2027-01-02 03:04 UTC', or "" when the moment isn't known."""
    if moment is None:
        return ""
    moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return f" {word} {moment.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC"


def _uploads_stopped(pod: Pod) -> str:
    if pod.uploader is None or pod.uploader.state != "down":
        return ""
    return f"File uploads on this pod stopped{_at(pod.uploader.since)}: files saved since then may exist only on its disks."


def _move_status(pod: Pod) -> str:
    move = pod.disk_move
    if move is None:
        return ""
    if move.active:
        left = f", about {max(1, round(move.eta_seconds / 60))} min left" if move.eta_seconds else ""
        return (f"It is moving to another machine with its disks ({move.percent or 0:.0f}% done{left}): it can't be started, "
                "edited or deleted until that ends.")
    return move.failure_message or ("The move to another machine didn't finish; its disks are still on the original one."
                                    if move.state == "failed" else
                                    "Its disks moved to another machine, but the pod didn't start.")


def pod_status_notes(pod: Pod) -> list[str]:
    """Why the pod can't be reached, started or relied on right now, as far as the server says, and what helps."""
    notes = [_move_status(pod)]
    if pod.machine_offline is not None and pod.status == "unreachable":
        emailed = ", and its owner is emailed then" if pod.machine_offline.email_on_return else ""
        notes.append(f"Its machine is disconnected{_at(pod.machine_offline.since, 'since')}. Restarting doesn't help: the pod "
                     f"comes back when the machine does{emailed}.")
    offline = [s for s in pod.linked_storages if s.offline_since is not None]
    if offline:
        names = _and([f"'{s.user_alias or s.pv_name}'" for s in offline])
        notes.append(f"Its storage {names} is offline{_at(min(s.offline_since for s in offline), 'since')}: files there may not "
                     "open until the storage's machine reconnects. Restarting doesn't help.")
    blocked = [e for e in pod.endpoints if e.connect_problem is not None and e.connect_problem.side == "platform"]
    if blocked:
        notes.append("Connections to it are blocked by a problem on Meshive's side, not in the pod. Restarting doesn't help."
                     + (" The Meshive team has been alerted." if any(e.connect_problem.alerted for e in blocked) else ""))
    silent = [f"{e.port} ({e.name})" if e.name else str(e.port) for e in pod.endpoints
              if e.connect_problem is not None and e.connect_problem.side == "app"]
    if silent:
        notes.append(f"Nothing answers on port{'s' if len(silent) > 1 else ''} {_and(silent)}. Requests reach the pod, so check "
                     "its logs, and whether the program uses another port or listens only on 127.0.0.1.")
    if pod.uploader is not None and pod.uploader.notify and (stopped := _uploads_stopped(pod)):
        notes.append(f"{stopped} Meshive is restarting the uploader. Don't delete the pod or move it to another machine until "
                     "uploads are back.")
    if pod.original_node_removed_at is not None:
        notes.append("The host is removing the machine it ran on. Disks left there are deleted"
                     f"{_at(pod.original_node_removed_at)}: move the pod or copy its files before then; waiting for the machine "
                     "loses them.")
    if pod.stop_reason_code == "system_credit_depleted":
        notes.append("It was stopped because the workspace's credit ran out. Unless credit is added, the pod and its storage are "
                     "deleted for good 7 days after that.")
    if pod.status == "stopped":
        notes += _unkept_notes(pod)
    gone = [e.key for e in pod.envs or [] if e.secret_ref is not None and e.secret_ref.missing]
    if gone:
        notes.append(f"{_and(gone)} {'points' if len(gone) == 1 else 'point'} at a saved secret that was deleted: the next "
                     "start fails until that variable is changed.")
    return [note for note in notes if note]


def _unkept_notes(pod: Pod) -> list[str]:
    """What the last stop couldn't keep of the saved folders outside the pod's storage; folders with one cause together."""
    causes: dict[str, list[str]] = {}
    for folder in pod.unkept_folders:
        if folder.reason == "tail_missing":
            lost = f"changes made{_at(folder.kept_at, 'after')}" if folder.kept_at else "some of the changes"
        else:
            lost = "the files" + (" (not enough disk space)" if folder.reason == "no_room" else " (the copy didn't finish)")
        causes.setdefault(lost, []).append(folder.path)
    return [f"The last stop didn't keep {lost} in {_paths(paths)}. Files uploaded before it are in Assets."
            for lost, paths in causes.items()]


def pod_stop_notes(pod: Pod, *, restart: bool = False) -> list[str]:
    """What stopping (or, with restart=True, restarting) this pod erases, what its disks cost meanwhile, and what it
    can lose if its machine fills up before it is started again."""
    disks = _disk_paths(pod)
    kept = [*(s.mount_path for s in pod.linked_storages), *disks]
    verb = "Restarting" if restart else "Stopping"
    if _unlisted_disk(pod):
        where = "outside its scratch disk and attached storage"
    else:
        where = f"outside {_paths(kept)}" if kept else "on its system disk, and it has no other"
    notes = [f"{verb} erases the files {where}: installed packages, /root and so on."]
    if restart:
        return notes
    try:
        rate = float(pod.storage_rate_per_hour)
    except (TypeError, ValueError):
        rate = 0.0
    if rate > 0:
        notes.append(f"While it is stopped, its disks cost {format_hourly(pod.storage_rate_per_hour)}/hour.")
    if disks or _unlisted_disk(pod):
        files = f"the files at {_paths(disks)}" if disks else "the files on its scratch disk"
        notes.append("If its machine has no room when you start it again, it has to start on another one, which deletes "
                     f"{files}.")
    return notes


def pod_deletion_notes(pod: Pod, watched: WatchedFolders | None = None, *,
                       delete_local_storages: Iterable[str] = ()) -> list[str]:
    """What deleting this pod loses and what stays billed afterwards. Pass the running pod's get_watched_folders result
    as `watched` to include the files that aren't uploaded yet, and the local storages (pv_names) you delete with it."""
    disks = _disk_paths(pod)
    including = f", the ones at {_paths(disks)} included" if disks else ""
    notes = [f"This erases every file that isn't on attached storage{including}."]
    if stopped := _uploads_stopped(pod):
        notes.append(stopped)
    elif watched is not None and watched.pending_files and pod.status == "running":
        count = watched.pending_files
        notes.append(f"{count} file{'s' if count > 1 else ''} in its saved folders "
                     f"{'are' if count > 1 else 'is'} not uploaded to Assets yet.")
    if disks or _unlisted_disk(pod):
        notes.append(f"{'Leaving it stopped' if pod.status == 'stopped' else 'Stopping it instead'} keeps its disks, "
                     "billed by size.")
    kept = _local(pod, delete_local_storages)
    if len(kept) == 1:
        notes.append(f"Its local volume {_label(kept[0])} is kept and stays billed until it is deleted.")
    elif kept:
        notes.append(f"Its local volumes {_and([_label(s) for s in kept])} are kept and stay billed until they are deleted.")
    chosen = [s for s in kept if s.delete_with_pod]
    if chosen:
        notes.append(f"{_and([_label(s) for s in chosen])} {'was' if len(chosen) == 1 else 'were'} set to be deleted with "
                     "the pod when created, which happens only if you ask for it now.")
    return notes


def pod_move_notes(pod: Pod) -> list[str]:
    """What to know, besides the deleted disks, before this pod starts on another machine without them: files that exist
    only there, local storage left behind, and the way to take the disks along."""
    notes = []
    if stopped := _uploads_stopped(pod):
        notes.append(stopped)
    local = _local(pod)
    if len(local) == 1:
        notes.append(f"Its local volume {_label(local[0])} stays on the old machine: the pod can't use it from another one, "
                     "and it stays billed until it is deleted.")
    elif local:
        notes.append(f"Its local volumes {_and([_label(s) for s in local])} stay on the old machine: the pod can't use them "
                     "from another one, and they stay billed until they are deleted.")
    if pod.status == "stopped" and pod.rental_type == "demand" and (_disk_paths(pod) or _unlisted_disk(pod) or local):
        notes.append("To take its disks along instead, start it in the console and choose Move everything, offered when "
                     "the pod can be moved.")
    return notes


def _per_gib(value: object) -> str:
    """A storage price per GiB per month: '$0.015', 2 to 4 decimals like the console."""
    text = _usd(value, 4)
    return text if text == MISSING else text[:-2] + text[-2:].rstrip("0")


def saved_folders_note(watched: WatchedFolders, paths: Iterable[str]) -> str:
    """Before set_watched_folders saves new folders at `paths`: the billed disk the pod gets when one is outside its
    storage, or that such a folder is emptied by a stop because its machine can't make one. "" when the pod has a disk
    that keeps such folders. The server doesn't say beforehand whether a new folder is outside, hence the "if"."""
    outside = watched.raw.get("outsideFolders")
    outside = outside if isinstance(outside, dict) else {}
    on_storage = {folder.path for folder in watched.folders or [] if folder.outside_storage is False}
    new = [path for path in paths if path not in on_storage]
    if not new or not outside.get("allowed") or outside.get("keptOnStop") is not False:
        return ""
    lead, disk = f"If {' or '.join(new)} is outside the pod's storage,", outside.get("folderDisk")
    if not isinstance(disk, dict):
        return f"{lead} a stop empties the folder: only the files already saved to Assets remain."
    if disk.get("exists") is not False:
        return ""
    return (f"{lead} the pod also gets a new scratch disk, which keeps the folder's files when the pod stops. The disk "
            f"starts at {disk['sizeGib']:g} GiB, grows with the files and costs {_per_gib(disk['pricePerGibMonth'])} per "
            "GiB per month, also while the pod is stopped.")


def removed_folders_note(watched: WatchedFolders, removed: Iterable[str]) -> str:
    """What dropping `removed` from the saved folders does to the ones outside the pod's storage whose files a disk
    keeps. "" when there is none."""
    outside = watched.raw.get("outsideFolders")
    outside = outside if isinstance(outside, dict) else {}
    gone = set(removed)
    paths = [folder.path for folder in watched.folders or [] if folder.outside_storage and folder.path in gone]
    disk = outside.get("folderDisk")
    if not paths or not (outside.get("keptOnStop") or isinstance(disk, dict) and disk.get("exists")):
        return ""
    it = "it" if len(paths) == 1 else "them"
    note = (f"Without {_and(paths)} in the list, {'that folder opens' if len(paths) == 1 else 'those folders open'} empty from "
            f"the pod's next start: files already copied to its scratch disk stay there, out of sight, until you add {it} again, "
            f"and the disk stays billed while it holds them. To only stop uploads, turn {it} off instead.")
    if outside.get("canErase"):
        note += (" Only the console can delete them: add the folder again under Folders to save on the pod's Data flow tab "
                 "and save, then remove it there and choose Remove and delete files.")
    return note
