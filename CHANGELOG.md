# Changelog

All notable changes to the Meshive Python SDK and CLI. Each release is
published to [PyPI](https://pypi.org/project/meshive/) and to
[GitHub Releases](https://github.com/meshive/meshive-python/releases).
The Publish workflow reads the matching `## vX.Y.Z` section of this file
and uses it as the release notes, so every released version needs a section.

Upgrade with:

```bash
pip install -U meshive
```

## Unreleased

### Added

- **Run a task from a GitHub repo.** `submit_task` and `estimate_task` take a link to a repo, branch or commit:
  `project={"repo": "https://github.com/owner/name/tree/main", "entrypoint": "train.py"}`. The task runs the commit the
  link points to when you submit. For a private repo, save a token that can read it as a workspace secret and pass
  `env={"GITHUB_TOKEN": "{{secret:NAME}}"}`.
  - `meshive task-submit --repo URL --entry PATH`, with `--repo-requirements PATH` for a requirements file in the repo.
  - `TaskProject.repo`, `ref` and `commit` say what ran (None when the code is an asset). Pass `repo` back to run the
    same commit again. `asset_id` is "" for such a task. `meshive task` shows the link and the file.
- **Why a pod can't be reached.** `Pod.machine_offline`, `PodStorage.offline_since` and `PodEndpoint.connect_problem` say
  whether the machine, a network storage, Meshive or the app in the pod is the cause, and since when. Restarting helps
  with none of the first three. `meshive pod` prints it under the status.
- **What a pod runs on and runs.** `Pod.gpu_model`, `gpu_count`, `gpu_vram_gb`, `vcpu`, `ram_gib`, `min_cuda`,
  `machine_id`, `image`, `command` and `args`, and `Pod.envs`: the names of its variables and what they refer to, never
  their values. `secret_ref.missing` marks one whose saved secret was deleted, which makes the next start fail.
- **What is wrong with a pod, and what a stop, restart, delete or move loses**, in sentences you can show:
  `pod_status_notes`, `pod_stop_notes`, `pod_deletion_notes`, `pod_move_notes`, `saved_folders_note` and
  `removed_folders_note`. The CLI prints them: `pod-delete` before it asks,
  `pod-stop`, `pod-restart` and `task-stop` with the result, `pod-start` with a move.
- **Whether saved folders are really saved.** `WatchedFolder` has `status`, `pending`, `failed`, `problems` (each with a
  sentence), `last_scan_at`, `outside_storage` and `kept_on_stop`; `WatchedFolders` has `pending_files`,
  `cleared_on_stop` (folders a stop would empty), `paused`, `last_error` and `reported_at`. `Pod.uploader` says when
  uploads broke. `meshive pod-watch` shows them.
- **Moving a pod with its disks.** `Pod.disk_move`, `Storage.is_moving` and `WorkspaceBilling.disk_moves` report a move
  started in the console. `meshive pods` shows such a pod as `moving`.
- `Pod.original_node_removed_at`: when a stopped pod's machine, and the disks on it, go away for good.
- `Credit.depleted_at` and `deletion_scheduled_at`: when the credit ran out, and when the pods and volumes it paid for are
  deleted. `meshive credit` prints the date.
- `PodMetrics.system_disk_warning`, from 75% full: what happens when the system disk fills up.
- `PodExit.log_state` and `PreviousRun.log_state`: whether a run printed nothing or its log couldn't be read.
- `TaskEstimate.runtime_cost`, the compute cost of a run that lasts the whole `max_duration`, and `disk_price_per_hour`,
  what the disks it starts with cost. `meshive task-submit` asks with them instead of "an unknown amount".
- `DiskHealthIssue.top_paths`: the largest folders of a machine's full system disk. `meshive machine` lists them and says
  which folders must never be deleted.
- `meshive pods` and `meshive pod` show what a pod's disks cost per hour, also while it is stopped.
- **Why a task hasn't started yet.** `Task.start_progress` has the `stage`, the `problem` (an image that doesn't exist never
  starts, however long you wait), `start_by`, `free_until_start` and a `message`. `Task.stopping` is True while a task that
  was asked to stop is still running, and billed. `meshive task` shows both.
- `Task.refund_note` and `billing_settled_at`: a task that failed on Meshive's side is refunded by itself once billing
  settles. `meshive task` shows the refund, and what the task's own disks cost on top.
- `TaskEstimate.disk_limit_gb`: the system disk a task has for installed packages and other files.
- `PodInputAsset.files_missing` and `failure_help`: an asset that is attached but whose files weren't downloaded, and what
  a failed download needs. `meshive pod-assets` prints it.
- `Pod.unkept_folders`, `WatchedFolder.keep_error` and `kept_at`: saved folders the last stop couldn't keep, and why.
- `PodAlert.evicted_by` and `PodHistoryEvent.evicted_by`: whether the pod filled its own system disk or its machine ran low.
- `Storage.is_platform_update`, `Storage.access_warning`, and on `StorageConnection` `code`, `message`, `mount_path` and
  `files_note`: why a storage can't be opened, and where its files are once it is. `StorageConnectionError` says the reason.

### Changed

- **Uploading a folder leaves out its `.env` files** (`upload_asset`, `add_asset_files`, `meshive asset-upload`): assets
  aren't encrypted and every member can read them. `.env.example` and a file you name yourself are still uploaded.
  `skipped_env_files` counts them, and `UploadedAsset.tool_folders` lists the git history and virtual environments that
  went along.
- **`PodEndpoint.readiness` is `"unchecked"` for an internal port.** It was always `"preparing"`, because nobody checks
  those ports: code that waited for `"ready"` never finished.
- An asset a pod, a task or a serving made can change type (`update_asset`), and `asset_type="output"` is no longer refused
  before it is sent: the server decides which assets can be an output.

### Fixed

- **Importing a Hugging Face link to a file, folder or branch links only that.** The SDK cut the address to `owner/name`, so
  one file became the whole repo. `hf.co` links work too.
- **`SharedModel.model` no longer repeats `shared/`**, which made the name answer 404.
- `WatchedFolders.restart_hint` is False for a pod that saves folders outside its storage: a restart would empty them, and
  the uploader is replaced without one.
- Docs: files of a model set or a linked asset are downloaded when the pod starts, at the pod's full rate, not "before
  the pod is created". Leaving a folder out of the saved folders can empty it. A new token alone doesn't make assets of a
  deleted one downloadable again. Collections in use refuse new files. A serving's price cap covers GPU time only.

## v1.19.0

### Added

- **Remove what a pod was deployed with, without editing the pod.** `remove_pod_asset` now takes any input asset, not
  only the ones added later. Each `PodInputAsset` says how it can go in `removal`: `live` (the pod keeps running),
  `restart`, `next_start` (a stopped pod) or None (not right now, or a server that doesn't say). Failed rows and
  downloads in progress have None too; removing them clears the row or stops the download, as before.
  - A removal that needs a restart is refused (`ConflictError` "Restart Required") until you pass `restart=True`; the
    pod then restarts once and `PodAssetRemoval.transaction_id` is that restart.
  - `PodInputAsset.start_command_uses` is True when the pod's start command names the asset's folder, so the pod may
    not start without it.
  - When the restart can't be started, the change is taken back and a 503 "Restart Not Started" is raised at once
    instead of being sent again.
- **`change_pod_assets` swaps assets in one change**: `change_pod_assets(pod, ws, remove=[41], add=[{"asset": ...,
  "role": ...}])` returns a `PodAssetChange`. All of it is accepted, or none of it, with at most one restart. It is also
  the way to replace the last asset of a folder the template needs, which can't just be removed ("Folder Needs An
  Asset"). An older server answers with an error that says so.
- **`meshive pod-assets`** lists a pod's input assets and how each can be removed. `--remove` (an ID from the list or
  the asset's name) and `--add ASSET[=DIR]` with `--role` make one change; `--restart` allows the restart some removals
  need. It asks first.
- **`Pod.folder_disks`** lists the paths of the disks Meshive made for the template's folders (outputs, inputs,
  models...). Moving the pod to another machine deletes them, as it does the disks in `Pod.scratch_disks`;
  `has_unpreserved_workspace` covers only the scratch disks. `[]` when the pod has none, None from a server that
  doesn't say.

### Changed

- **A task can run for 15 minutes to 48 hours.** `max_duration` (CLI: `task-submit --max-duration`) takes 900 to 172800
  seconds, where it took 3600 to 86400. The default is still 3600 (1 hour).
- **`meshive pod-watch` says what a change to the saved folders does.** `--add` prints the starting size and price of a
  new disk before it asks, when saving the folder adds one. `--remove` says that it only stops uploads, and what stays
  on the pod. The docstring of `set_watched_folders` covers both.

### Fixed

- **Docs: plain storage can be without an access pod until you connect.** The docstrings no longer say that plain storage
  always has one running. `downloader_state` "missing" means there is no access pod right now, not that the volume is
  broken; `connect_storage` starts one, for plain and encrypted storage alike.
- **A move says every path it deletes.** The CLI named only the scratch disk, so you could agree to a move without
  hearing that folders such as `/outputs` or ComfyUI's models go too. Storage you created is not deleted.
  - `meshive pod-start` with `any_node` or `wait_any_node` lists the folders as well, and asks for the data-loss
    consent (`--allow-data-loss`) before it moves a pod that has only folders.
  - `meshive pod-start --allow-data-loss` without a placement, and `meshive pod-update` with both
    `--allow-node-migration` and `--allow-data-loss`, now warn about what a move would delete. Before, they said
    nothing.
  - The messages after "Node Migration Required" and "Data Loss Consent Required" list the folders and no longer call
    them a scratch disk.
  - The help and docstrings of these commands and of `start_pod`, `update_pod` and `estimate_pod_update` say it too.

## v1.18.0

### Added

- **`meshive cp`: copy files and folders between your computer and a pod** over your SSH key, with the `scp` on your
  computer. The pod side is `POD:PATH`, or `WORKSPACE/POD:PATH` outside your Personal space:
  `meshive cp ./data.tar research/train-1:/workspace/`, `meshive cp -r research/train-1:/workspace/out ./`.
  - It reads the pod's address the way `meshive ssh` does, and exits with scp's exit code. `--dry-run` prints the
    command instead of running it, on Windows one that you can paste into PowerShell or Command Prompt.
  - scp older than OpenSSH 9.0 runs an `scp` program inside the pod, which many images don't have. From 8.7 to 8.9
    it gets `-s` (the SFTP protocol); before 8.7 (Windows 10 ships 8.1) `sftp` copies instead.
  - It says what to do when it can't copy: no SSH key on the account (`meshive ssh-key add`), a machine not ready
    for keys yet, a pod that isn't running or needs one restart, or no scp on this computer.
- **No "authenticity of host" question, and the first connection is checked.** The server now reports the host keys
  of the SSH server a pod is reached through (`SshConnection.host_keys`, `"<type> <base64>"` each; None from older
  servers).
  - `meshive ssh`, `meshive cp` and `meshive ssh-config` put them into `~/.ssh/meshive_known_hosts` (one
    `[host]:port` line per key, replaced when the server reports other keys) and have ssh, scp and sftp trust only
    those: `UserKnownHostsFile=~/.ssh/meshive_known_hosts`, `StrictHostKeyChecking=yes`, `CheckHostIP=no`. A script
    or an agent without a terminal no longer fails with `Host key verification failed` on a machine it hasn't
    reached before, and nothing waits for a `yes`.
  - `~/.ssh/known_hosts` isn't read or changed for these hosts. Where `~/.ssh` can't be written (a container with only
    the key mounted there), the file goes into `~/.meshive`. While the server reports no host keys, the saved ones stay
    in use; without any, ssh asks as before. When a machine has a new host key, the CLI says so once.
- **Machine details and filters on the GPU and CPU lists.**
  - `GpuAvailability.machines` and `CpuLine.machines` list each machine behind a row (`RentableMachine`): what one pod
    can get on it, the host's region, the highest CUDA version its GPU driver supports, uptime and measured download
    and upload speed.
  - `list_gpus` takes `region`, `min_cuda`, `min_uptime`, `min_download_mbps` and `min_upload_mbps`; `list_cpus` takes
    the same without `min_cuda`. A row whose machines all fail a filter is left out.
  - `meshive gpus` and `meshive cpus` take `--region`, `--min-cuda` (gpus), `--min-uptime`, `--min-download` and
    `--min-upload`, and add CUDA, REGION, UPTIME, DOWN and UP columns.
  - The filters narrow the list only. To place a GPU pod by CUDA, pass `min_cuda` to `create_pod` /
    `estimate_pod` (CLI: `pod-create --min-cuda`): the pod then goes only to machines whose GPU driver supports
    that CUDA version or later, and an edit keeps it.

### Changed

- **The line under a one-time password** (`meshive ssh`, `meshive storage-connect`) now says that ssh may ask whether to
  trust the host before it asks for the password.
- **`meshive ssh-config` also prints the machine's address**, so after a pod moved you can see that its entry changed.

### Fixed

- **On Windows, a command for the pod reaches it as you typed it.** Git for Windows' ssh, when it is the first on
  `PATH`, expands `*`, `~`, `{a,b}` and `@file` in the words it gets: `meshive ssh <workspace> <pod> -- ls "*.log"`
  looked for names in the folder on your computer, and `-- curl -d @body.json ...` sent the text of a local file as part
  of the command. It also cut a word after 8,186 characters, so the end of a long script was missing.
- **On Windows, `meshive pods | ...` works in every language.** Output into a pipe or a file is written in the computer's
  code page, and one without `●` or a pod's name ended the command with `'charmap' codec can't encode character`. Such a
  character is now a `?`; in Git Bash the output is UTF-8.
- **Git Bash's changed paths are caught.** Git Bash turns a word such as `/workspace` into a Windows path before the CLI
  gets it. `meshive ssh`, `meshive cp` and `meshive pod-exec` now say so and name the way out (`MSYS_NO_PATHCONV=1`)
  instead of failing on a path you didn't type.
- **`meshive ssh <workspace> <pod> < script.sh` no longer looks like it worked.** It ran nothing, printed a one-time
  password and exited with 0. It now names the command that runs the script (`-- bash -s < script.sh`) and exits with 2.
- **`meshive ssh-config` says what it couldn't write** instead of printing a traceback, and mentions a stopped pod, which
  may start on another machine.
- **`meshive ssh-key add --name laptop FILE`** works on every Python version, not only with the file in front.
- **`meshive asset-storage` and `meshive storage-create` print the full price per GiB-month.** The price was rounded
  to 2 decimals, so $0.015 was printed as $0.02. It now has up to 4 decimals, like the console.

## v1.17.0

### Added

- **Which app asks for which sign-in value.** A pod with several apps (ComfyUI with Jupyter and VS Code, for example)
  often needs its password for only some of them.
  - `ConnectCredential.used_by_ports` lists the ports whose app asks for that value. None means unknown, `[]` that no
    app does.
  - `meshive pod` adds a USED BY column to the credentials when the template says so.
  - `TemplateEnv.used_by_ports`, and `"used_by_ports": [8888]` in an `envs` item of `create_template` and
    `update_template`, set it for your own templates. Leaving it out of an update keeps what is stored; None clears it.

### Changed

- **Cancelling a maintenance window now emails the affected workspaces.** `cancel_maintenance` and
  `meshive maintenance-cancel` say so: when a host cancels a window that hasn't started, the workspaces with pods or
  storage on the machine are emailed that it's cancelled, unless its end time had already passed. Before, they said no
  cancellation email was sent. The call itself is unchanged.

## v1.16.0

### Added

- **Pod auto-stop.** A pod can stop itself, the same way `stop_pod` stops it (its volumes stay, compute billing ends):
  a time stop for one run, after some minutes (`stop_after_minutes`, counted from when the pod starts running if it
  isn't running yet) or at a time (`stop_at`), and an idle stop that is kept across runs, after some minutes with no
  GPU, CPU, disk or network use (`idle_stop_minutes`). With both on, the first one to come stops the pod, after a
  2-minute warning in the console and in the pod's open terminals.
  - `set_auto_stop(pod, workspace, ...)` turns them on, changes them or turns them off without a restart: only what you
    pass changes, and None turns that stop off (`stop_after_minutes=None, idle_stop_minutes=None` turns both off).
  - `keep_pod_running(pod, workspace, minutes=60, kind=None)` postpones a coming stop, like the console's Keep running.
  - `create_pod` and `estimate_pod` take the same three arguments, so a pod can start with auto-stop on.
  - `Pod.auto_stop` (an `AutoStop`) says when the pod stops and why (`stop_at`, `stop_kind`), and whether it is idle
    now (`idle_state`, `idle_signals`). It is None when auto-stop is off.
  - `stop_at` needs a time zone: an aware `datetime` or an ISO 8601 string with an offset. A time without one is
    refused with `ValueError` instead of being guessed.
  - `AutoStopUnavailableError` (a `NotFoundError`) means the platform has auto-stop turned off right now
    (`reason` "disabled"; turning it off still works) or the server predates it (`reason` "unsupported"). A server
    that predates it would create a pod without it, so `create_pod` checks first and sends nothing.
  - CLI: `meshive pod-auto-stop <workspace> <pod> --stop-after 2h | --stop-at 01:00 | --idle-stop 30m` (`--timer-off`,
    `--idle-off`, `--off`; without options it shows the pod's auto-stop), `meshive pod-keep-running <workspace> <pod>
    [--for 2h] [--only timer|idle]`, and `--stop-after`, `--stop-at` and `--idle-stop` on `pod-create`. `--stop-at`
    takes this computer's local time. `meshive pod` and `meshive pods` show when a pod stops itself.

- **Monthly spending limit.** `get_spending_limit()`, `set_spending_limit(300, stop_at_limit=True)` and
  `remove_spending_limit()` (also on `AsyncMeshive`), and `meshive limits`, `meshive limits set --monthly 300
  [--email-only]` and `meshive limits remove`. Without a workspace they work on your **account** limit (what everything
  you pay for adds up to), not your Personal space; pass `workspace` (CLI: `-w`) for one space's limit, which only its
  billing user can change. A limit counts everything charged in the UTC calendar month. At 100% with
  `stop_at_limit` on, running pods stop (files kept), servings pause, running tasks stop, and new pods, tasks and
  servings are refused until the month resets or the limit is raised; storage keeps billing and nothing is deleted.
  Emails go out at 50%, 80% and 100%; with `stop_at_limit=False` (CLI `--email-only`) only the emails. The results are
  `AccountSpendingLimit` and `WorkspaceSpendingLimit`.
- **`SpendingLimitError`**, raised instead of `InsufficientCreditError` (which it subclasses, so existing handlers
  still catch it) when a pod, task or serving is refused because a limit was reached. `err.scope` is `"workspace"` or
  `"account"`. Adding credit doesn't help: raise the limit or wait for the reset.

## v1.15.0

Call things by the names you see in the console: `meshive pod-stop Personal train-1`, or just
`meshive pod-stop train-1`. IDs keep working everywhere.

### Added

- **Names instead of IDs.** Arguments that took an ID now also take the name shown in the console: workspaces, pods,
  storage, machines, assets, tasks, servings, models, templates (by name or image), connected buckets, Hugging Face
  tokens, Civitai keys, registry logins, secrets, webhooks, inference keys, access keys, SSH keys and invites (by
  email). Case and surrounding spaces don't count. The server looks the name up, so this needs no extra request.
- **`workspace=` on calls that take one resource**, such as `get_task("nightly", workspace="research")` or
  `delete_serving("Qwen3", workspace="research")` (CLI: `-w research`): where to look the name up. An ID needs none.
- **`MeshiveNotice`**, a warning for a call that worked but uses something to change, such as the name a workspace had
  before it got a number. The CLI prints it as one line on stderr.

### Changed

- **A workspace you leave out is your Personal space.** In 1.14 it was the only workspace in `list_workspaces()`. If
  your code leaves `workspace` out and means another workspace, pass its name. An account without a Personal space still
  uses its only workspace.
- **Nearly every method lets `workspace` be left out**, and so does nearly every command: `client.stop_pod("train-1")`.
  Where arguments follow it, pass None: `client.set_port_lock("train-1", None, 8888, True)`. Changing or deleting a
  workspace still needs it named.
- **A name that matches more than one thing is refused**, with the candidates in the message
  (`MeshiveAPIError` 400, code `ambiguous_name`); pass the ID of the one you mean. Nothing is guessed.
- **Submitting a task under a name that is taken adds a number** (`nightly-2`, `nightly-3`), on servers that look names
  up. `TaskSubmitted.task.name` is the name it got.
- **`meshive port-forward` sends the access key only to a port that was locked when it started.** On a port that was
  unlocked then, the key is never sent. If you lock the port while forwarding to it, requests get 401 and the
  forwarder says once that you should start it again, after which the key is sent. While a lock is still being
  applied, the key is not sent yet either.
- **`meshive ssh` and `meshive ssh-config` look for `ssh` only in the directories on PATH that are full paths**, never
  in the current directory, and on Windows take only `ssh.exe` (then the one that ships with Windows). A file named
  `ssh` in the folder you run them from is not used.

### Good to know

- A name made only of digits is read as an ID where IDs are numbers (servings, models, templates, keys).
- Renaming something cuts its old name off, so code that must survive renames can keep using IDs. For a workspace the
  error says the new name (code `workspace_renamed`).
- When you accept an invitation to a workspace with the same name as yours, yours gets a number (`research` becomes
  `research-2`) and calls by the name you shared stop with `workspace_renamed`, so nothing runs in the wrong place.
  For its other members the old name keeps working, with a `MeshiveNotice`, until another workspace they're in has it.
- `wait_for_workspace` still takes the ID that `create_workspace` returned.
- Where an output bucket is expected, `"managed"` means Meshive storage, so a bucket with that label needs its ID.
- The CLI prints `Using workspace ...` on stderr when a command that changes something was given no workspace.
- Names need a server that supports them. An older one answers not found or forbidden, as for any unknown ID.

## v1.14.0

Workspace secrets: values saved once in a workspace that a pod, task or custom template uses by name. Flexible
storage size: storage that grows as it fills. Code written for 1.13 keeps running.

### Added

- **References to saved values for an env value.** `env={"WANDB_API_KEY": meshive.secret_ref("WANDB_API_KEY")}` sends
  `"{{secret:WANDB_API_KEY}}"`, which the workload receives as the saved value when it starts;
  `meshive.hf_token_ref(token_id)` points at a saved Hugging Face token the same way. The value itself never goes
  through the API. `meshive.parse_secret_ref` and `meshive.is_secret_ref` read a value the way the server does: only a
  whole value is a reference. A reference is always stored as a secret variable, so `secret_keys` isn't needed.
- **`list_secrets`, `get_secret_usage` and `delete_secret`.** List a workspace's saved secrets by name with how many
  pods, tasks and templates use each, see which ones, and delete one. Values are saved and replaced in the console
  only; the API never returns them. Deleting a secret leaves running pods as they are, and every pod or task that
  uses it fails to start from then on. Admin or billing role; an older server says it doesn't support them.
- **`get_hf_token_references`.** What points at a saved Hugging Face token instead of a copy of it: pods, tasks and
  templates with `{{hf_token:ID}}` in their env, and the serving models registered with the token (with how many of
  their servings exist and how many are running). `get_hf_token_usage` still lists the linked assets.
- **Reference fields.** `TemplateEnv.secret_ref` and `Task.env_secret_refs` say what a reference points at and
  whether it was deleted (`missing`); a reference value is returned as is instead of `"***"`.
  `HfToken.used_by_env` and `HfToken.used_by_models` count what points at a token.
- **`Serving.scale_up_block_reason` can be `"hf_token_missing"`**: the saved Hugging Face token the model was
  registered with was deleted, so no new replica can start until the model is registered again with another token.
- **Flexible storage size.** `create_storage(name, size_mode="flexible", max_size_gb=200)` creates storage that
  starts at 10 GiB, grows as it fills and is billed at its current size; leave out `size_gb`, and leave
  `max_size_gb` out (or None) for no max size. `update_storage(..., size_mode="flexible" | "fixed")` switches an
  existing storage either way without changing its size, and `max_size_gb` changes the max size (None removes it;
  leaving it out keeps it). A pod's new local storage takes the same `size_mode` and `max_size_gb` in
  `local_volumes`, plus `delete_with_pod`, which the console uses to suggest deleting that storage with the pod.
  Where the server doesn't offer flexible storage, it answers 400 with `code` `flexible_size_unavailable`.
- **Size fields.** `Storage.size_mode`, `Storage.max_size_gb` and `Storage.delete_with_pod`, the same on
  `PodStorage`, and `StorageEstimate.size_mode` / `flexible_max_size_gb` (also on `StorageUpdateEstimate`).
  `StorageEstimate.max_size_gb` still means the largest size a storage node can take now.
- **CLI.** `meshive storage-create <workspace> <name> --flexible [--max-size 200]`,
  `meshive storage-update <workspace> <storage> --flexible | --fixed [--max-size N | --no-max-size]`, and
  `--local-volume NAME:/PATH:flexible[/MAX_GB]`. `meshive storages` marks flexible storage `(flex)` and
  `meshive storage` shows its size mode.

### Changed

- **An omitted `workspace` means your only workspace.** Methods that take an optional `workspace` use the account's
  only workspace from `list_workspaces()` and raise `MeshiveError` naming the workspaces when there are several or
  none, instead of always using the Personal space. `list_workspaces(include_personal=True)` also lists a Personal
  space the server leaves out of the default list, and `Workspace.previous_name` is the name a Personal space had
  before it was renamed. CLI: `meshive workspaces --include-personal`.
- **The usage warning is on by default for new storage** (at 90% full), on servers that turn it on by default;
  `usage_warning=False` (CLI: `storage-create --no-usage-warning`) turns it off. Flexible storage gets an email when
  it can't grow instead.

## v1.13.0

Long uploads to Asset Hub now say how far they are. Code written for 1.12 keeps running.

### Added

- **`upload_asset` takes an optional `progress(sent, total)` callback.** It is called each time a file or part has
  reached storage, with the bytes stored so far and the bytes to upload in all. A part that is sent again after an
  error counts once, so the numbers only go up.
- **`meshive asset-upload` reports progress on stderr.** While it uploads it writes a line such as
  `Uploaded 2.10 of 6.80 GiB (30%), 7.8 MiB/s` at most every 30 seconds, and once at the end, so a script, a log or
  an agent watching a long upload can tell how far it is and when it will finish. Its stdout is unchanged: with
  `-o name` it still prints only the asset id.

## v1.12.1

One fix: uploading a large file or folder to Asset Hub no longer starts over because storage or the network failed
for a moment. Code written for 1.12 keeps running.

### Fixes

- **`upload_asset`, `add_asset_files` and `meshive asset-upload` retry a file or part that fails for a moment.**
  A file over 200 MiB is sent in 100 MiB parts. Until now one HTTP 500 from storage on any part, or a dropped
  connection, stopped the upload and cancelled it, so the parts already sent were lost and a long upload over a
  slow link had to start again from the first byte. Each file or part now gets up to 5 tries: after a 429, a 5xx or
  a dropped connection the client waits 2, 4, 8 and then 16 seconds and sends it again on a fresh link. An expired
  link (HTTP 403) still gets one fresh link, as before. If every try fails, the upload is cancelled as before and
  the error names the file or part and the status. The error says the upload link expired only when storage
  answered 403.

## v1.12.0

You can reach your pods with your own SSH key. Register the public keys of your account with the SDK or
`meshive ssh-key`, and `meshive ssh` logs in with your key instead of a one-time password, runs a command on the pod
and returns its exit code. `meshive ssh-config` sets a pod up for `ssh`, scp and VS Code Remote-SSH. `Referral` also
describes the usage-based referral reward. Code written for 1.11 keeps running. The new calls need a Meshive API
server that has them; an older server answers with an error that says so, and `meshive ssh` then prints a one-time
password as before.

### New

- **SSH keys on your account.** `list_ssh_keys()` lists the public keys registered on the account (`SshKey`: `id`,
  `name`, `key_type`, `fingerprint` as `ssh-keygen -lf` prints it, and `created_at`; never the key itself).
  `add_ssh_key(public_key, name=None)` registers one key, given as the single line of a `.pub` file; without `name`
  the key's comment is used. A private key raises `ValueError` before anything is sent, and a key that is registered
  already is a `ConflictError`. `delete_ssh_key(key_id)` removes one and returns a `ResourceAction`. Adding and
  removing need a key with write access. A registered key opens a shell in every pod your account can open one in,
  and the account owner gets an email whenever a key is added. Pods take a new key within a few minutes; once a key
  is removed, new connections with it are refused within minutes, and sessions that are already open stay open.
  `AsyncMeshive` has all three. You can also manage keys in the console under Credentials › SSH keys.
- **How to reach a pod with your key.** `get_ssh_connection(pod_name, workspace)` returns an `SshConnection`: `host`,
  `port`, the SSH user name `handle`, a suggested Host name `alias`, and `key_access` (`SshKeyAccess` with `enabled`,
  `node_ready` and `user_key_count`; its `ready` property is True when `ssh -p <port> <handle>@<host>` should get in
  with a registered key). `tools` is False for a pod started before scp, sftp and VS Code were supported: restart it
  once. `ssh_command`, `config_block` and `inner_config_block` are the strings the console shows. Nothing in it is a
  secret. `host` changes when the pod moves to another machine, so read it again before each connection.
- **`meshive ssh-key`.** `meshive ssh-key list` prints the keys of your account and works with a read-only key.
  `meshive ssh-key add [FILE|-] [--name LABEL]` adds a public key: without `FILE` it reads `~/.ssh/id_ed25519.pub`,
  `id_ecdsa.pub` or `id_rsa.pub`, and `-` reads standard input. It refuses a private key file and a file with more
  than one key. `meshive ssh-key remove ID` removes one. `add` and `remove` ask first; `--yes` skips the question.
- **`meshive ssh-config <workspace> <pod>`.** Writes the pod's Host entries into `~/.ssh/meshive_config`: `<alias>`
  for `ssh` and scp, and `<alias>-vscode` for VS Code Remote-SSH. It adds `Include meshive_config` at the top of
  `~/.ssh/config` if the line isn't there, and asks first when that file exists. Run it again when the pod moves to
  another machine. With an OpenSSH client older than 9.0, `scp` needs `scp` in the pod's image: use
  `sftp`, or update OpenSSH.
- **Run a command on a pod over SSH.** `meshive ssh <workspace> <pod> -- <command>` runs the command with your key
  and exits with its exit code (`255` when ssh couldn't connect or log in). When key access isn't ready, the command
  is not run and the exit code is `1`.
- **The referral reward rule.** `Referral` gains `mode` and `reward_months`. With `mode` `"usage"`, you get
  `reward_percent` percent of what each referred person spends for `reward_months` months after they sign up, with
  no cap (`reward_cap` is None). With `"first_topup"`, or None from a server that doesn't send it, you get
  `reward_percent` percent of their first top-up, up to `reward_cap`. Both fields are None when the server doesn't
  send them.

### Changed

- **`meshive ssh` uses your SSH key when it can.** On a terminal with table output, `meshive ssh` now runs `ssh`
  with your key when your account has a key and the pod takes it, and exits with ssh's exit code. It tries the key
  once and doesn't retry, because repeated failed logins get your address refused for a while. Otherwise it says
  why and prints a one-time SSH command and password, as before. `--password` prints the one-time password, and so
  does a run whose output isn't a terminal or uses `--output json` or `name`, so scripts that read the password keep
  working. Connecting with a key needs an OpenSSH client (`ssh`) on your computer.
- **`meshive ssh` tells you when a pod can't be logged in to.** For a stopped pod, or one still waiting for a
  machine, no one can log in, so `meshive ssh` issues no password and runs no command: it says what has to happen
  first (start the pod with `meshive pod-start`, or wait until `meshive pods` shows it running) and exits with `1`.
  Nothing is printed to standard output; the one line goes to standard error. This also applies with `--password`
  and `--output json`. Before, it issued a password that couldn't be used.

## v1.11.0

Assets can be renamed, retyped and deleted, whole or file by file, and asset reads say much more: where an asset
came from, what it holds and which of its files can run code when loaded. Tasks, servings, workspaces, machines,
API keys, storages, templates and serving models type what was only in `.raw` before. Files, connected buckets,
custom templates, pod input assets, task and serving writes, inference requests, webhooks, inference keys, saved
credentials, members and invitations, billing, the account and hosted machines' fan curves get new calls. Code
written for 1.10 keeps running. The new calls need a Meshive API server that has them; an older server answers with
an error that says so, except the new `list_assets` filters, the `update_pod` input-asset arguments and the new
serving and task arguments (output bucket, sharing, input modalities, registry login, file picks), which an older
server ignores (see below).

### New

- **Rename or retype an asset.** `update_asset(asset_id, name=..., asset_type=...)` changes only what you pass and
  returns an `AssetUpdated`. Output assets keep their type, and no asset can be made an output (`asset_type="output"`
  raises `ValueError` before any request). A name another live asset has is a `ConflictError`.
- **Delete an asset.** `delete_asset(asset_id)` deletes the whole asset. Files kept in Meshive storage are removed for
  good and stop being billed; a linked asset only loses the link. An asset in use by a pod or an unfinished task, one
  a running pod still saves files into, and one the platform froze are refused.
- **Delete some files of assets.** `preview_asset_file_delete(workspace, ...)` shows what would go and changes
  nothing; `delete_asset_files(workspace, ...)` deletes. Pick the files with `file_ids` (up to 1000, from any assets of
  the workspace) or with `asset_id` and `paths` globs over that asset's files (`"renders/*"`, `"*.png"`). Pass the
  preview's `deletable_file_count` as `expected_file_count` so that nothing is deleted when the files matching the
  selection changed in between. Selecting every file of a collection is refused: delete the asset instead. The result
  lists every file with its path and outcome (`AssetFilesDeleted.deleted`, `.blocked`, `.failed`).
- **Filter the asset list.** `list_assets(..., collection=True)` lists only folder (collection) assets, `False` only
  single files. Assets a model set or catalog import added on its own are left out as before; `include_catalog=True`
  lists them too, and `AssetPage.catalog_hidden` (page 1) counts the ones left out. `Asset.from_catalog` marks them.
  An older server ignores `collection` and `include_catalog` without an error and returns the unfiltered list.
- **More about each asset.** `Asset` gains `source` (`AssetSource`: Hugging Face repo and pinned commit, the CivitAI or
  download URL without its query string, the pod and folder it was saved from, or the asset it was copied out of),
  `reference` (`AssetReference`, for an asset that points at its source instead of holding copies), `active_upload`,
  `child_type_summary`, `weight_formats`, `has_root_config`, `pickle_flag` and `has_unverified_format`. Each
  `AssetFile` gains `ext`, `file_type`, `media_kind`, `detected_format`, `pickle_flag` and `format_unverified`.
  `pickle_flag` ("detected" or "suspected") marks pickle files, which can run code when they are loaded. Against an
  older server the new fields keep their defaults.
- **Which bucket an asset reads through.** An asset in a connected bucket (a file registered from it or a linked
  folder) now says which bucket connection it uses: `Asset.bucket_id` (the `credential_id` that
  `list_storage_credentials` gives), `bucket_label` and `bucket_status` (`"ok"`, or `"removed"` once that connection
  was removed). For a linked folder, `reference.credential_label` and `reference.credential_status` carry the same
  connection. They are None for an asset in Meshive storage and against an older server.
- **How a task was submitted.** `get_task` now types what was in `.raw`: `script`, `requirements`, `args`, `env`
  (secret values come as `"***"`) and `secret_env_keys`, `project` (`TaskProject`), `output_bucket_id` (None =
  Meshive storage), the split of the hourly price (`compute_rate_per_hour`, `storage_rate_per_hour`,
  `total_rate_per_hour`, `task_storage_gb`, `disk_billed_separately`) and `log_retention_days`; these are None in
  `list_tasks` items. `script`, `requirements` and `env` are read-only properties over `.raw`, not dataclass fields,
  so `repr()` and serializers built on `dataclasses.fields()` don't carry them. Every `Task` also gains `template_id`, `gpu_vram_gb`, `cpu_preset`, `max_duration_seconds`,
  `webhook_url`, `refunded_amount`, `fault_class`, `failure_stage` ("fetch" or "run"), `live_metrics` and the input
  download's `fetch_started_at`, `fetch_completed_at` and `fetch_progress`. `TaskInputAsset` gains `paths`,
  `strip_prefix` and `is_project`.
- **Serving replicas, failures and metrics.** `Serving.replicas` is a list of `ServingReplica` (status, stage,
  GPU, price, model download progress, live `metrics`, and `pod_name` for a replica whose log `get_pod_logs` reads),
  `Serving.metrics` the serving's live numbers, and `Serving.failure` / `ServingReplica.failure`
  (`ServingFailure`: OOM kind, reason, container states, events, download log) why a deployment or replica failed.
  The two `failure` attributes are read-only properties over `.raw` (they can hold the program's own output), so
  `repr()` and serializers built on `dataclasses.fields()` don't carry them.
  `failed_replica` and `stopped_replicas` name the replica whose last run can still be read. `Serving` also gains
  `registration_id`, `model_retiring`, `is_official`, `endpoint_type`, `modality`, `input_modalities`,
  `output_bucket_id`, `output_bucket_label`, idle-capacity sharing (`share_idle_capacity`, `sharing_state`,
  `shared_earned_this_month`), `scale_up_blocked` with its reason and target, `cap_migration`, and the properties
  `has_failure` and `replica(index)`.
- **Workspace maintenance and host conversations.** `WorkspaceDetail.maintenance` lists the hosts' maintenance
  windows that touch the workspace's pods and volumes (`WorkspaceMaintenance`, with `status` and, from servers that
  send them, `machine_id` and `is_emergency`), and `WorkspaceDetail.host_messages` its messages with hosts
  (`WorkspaceMessage`, with `machine_id` and `direction` "in" or "out").
- **Machine price, setup and specs.** `Machine` gains `price` (`MachinePrice`), `setup` (`MachineSetupState`: stage,
  stage state, step of steps, the agent's log), `specs` (`MachineSpecs` with `MachineDisk` and `MachineGpuSlot`),
  `ip`, `gpu_supported`, `earning_daily` and `pending_payout` (earned but not paid out yet). `MachineMetrics` gains
  `disk_temperatures`, `network_interface` and `network_ip`.
- **Which API key is in use.** `ApiKey.is_current` is True for the key the client is using (None from a server
  that doesn't say), and `ApiKey.expired` says a listed key is past its expiry.
- **Storage details.** `Storage` gains `usage_warning`, `usage_warning_threshold`, `maintenance_start`,
  `maintenance_end`, `upcoming_maintenance` (`MaintenanceWindowInfo`), `location`, `downloader_state` and
  `downloader_restarts` (`StorageAccessRestart`).
- **Template spec.** `Template` gains `envs` (`TemplateEnv`; a secret value is never returned: `value` is None and
  `value_set` says one is stored), `ports` (`TemplatePort`, with the author's `locked` default), `volume_mounts`,
  `semantic_paths`, `command`, `command_argv`, `args`, `volume_required` and `registry_login` (`RegistryLogin`).
- **Serving model details.** `ServingModel` gains `modality`, `input_modalities`, `is_official`, `workspace`,
  `endpoint_type`, `recommended_context_length`, `display_vram_gb`, the image and video model limits, and the
  properties `takes_image` and `can_share_idle_capacity`.
- **Connected buckets.** `list_storage_credentials(workspace)` lists the S3-compatible buckets connected to a
  workspace (`StorageCredential`: id, label, provider, bucket, default prefix, `verified`; never the keys;
  `include_deleted=True` adds removed connections). `browse_bucket(credential_id, workspace, prefix=...)` lists one
  folder level (`BucketListing` with `folders` and `objects`; pass `next_continuation_token` back for more).
  `get_asset_storage_setting(workspace)` says where task outputs go by default (`AssetStorageSetting.managed` is
  Meshive storage).
- **Registry logins.** `list_registry_logins(workspace)` lists the container registry logins saved in a workspace
  (`RegistryLogin`: id, label, server, user name; never the password).
- **File views.** `list_asset_files(workspace, view=...)` lists files across the workspace's assets like the
  console's file views (model, adapter, checkpoint, config, file, output), with `search`, `pod`, `task_id` and
  `include_catalog`, paged by cursor (`AssetFilePage` of `WorkspaceFile`). Each `WorkspaceFile` carries
  `pickle_flag` ("detected" or "suspected": a pickle file, which can run code when loaded) and `detected_format`, both
  `None` when the server doesn't send them. `list_asset_detail_files(asset_id, ...)`
  pages one asset's files, narrowed by `paths` globs, `media_kind` and `file_type` (`AssetFileList`).
- **Download links by file id.** `asset_file_download_urls(workspace, file_ids)` signs up to 500 files from any
  assets of the workspace (`FileDownload`; each `FileDownloadItem` is a `DownloadFile` with its asset).
  `skipped_file_count` counts files that couldn't be linked.
- **Export an asset.** `export_asset(asset_id, workspace=..., bucket_id=...)` copies an asset kept in Meshive storage
  to a connected bucket, and `upload_asset_to_hf(asset_id, workspace=..., hf_repo=..., hf_token_id=...)` to a
  Hugging Face repo (created private unless `private=False`). Both run in the background and nothing reports when
  they finish (`AssetExport`, `AssetHfUpload` with `repo_url` and `license_notice`).
- **Add files to a collection.** `add_asset_files(asset_id, path)` adds a local file or a folder's files to a
  collection kept in Meshive storage, big files in parts, and cancels the upload if anything fails. Adding never
  replaces: a path the collection has already is a `ConflictError` ('File Path Already Exists'). The steps are
  public too: `start_asset_file_upload`, `asset_file_upload_part_urls`, `complete_asset_file_upload`,
  `abort_asset_file_upload`. The upload's token and links (`FileUploadBatch.upload_token`,
  `BatchUploadTarget.url`) are kept out of `repr()` and `.raw`. `add_asset_files` is on `Meshive` only, like
  `upload_asset`.
- **The whole open-asset catalog.** `list_open_assets(workspace)` returns every catalog file (`OpenAssetEntry`, with
  its `default_role` and `existing_asset_id`) and every model set, not only the ones a template takes.
  `import_open_assets(workspace, entries=[...])` or `import_open_assets(workspace, model_set=...)` makes them linked
  assets (nothing copied, no storage charge). Some entries can fail while the rest are imported
  (`OpenAssetImport.failed`); calling again retries those. Gated Hugging Face files need `hf_token_id`.
- **Assets a pod uploaded, and ComfyUI layouts.** `list_assets(..., pod=...)` keeps the assets a pod uploaded from its
  watched folders (an older server ignores it and returns the whole list). `get_comfy_layout(asset_id)` says how an
  asset's folders map to ComfyUI model roles (`ComfyLayout`; `enabled=False` with a `reason` when there is no
  confident layout).
- **A pod's input assets.** `get_pod_assets(pod_name, workspace)` returns what the console's Assets tab shows
  (`PodAssets`): each input asset (`PodInputAsset` with its `connection_id`, `origin` deploy or injection, `status`,
  the selected files, download `failure_cause`, and `failure_reason` as a read-only property over `.raw`), the pod's
  `input_slots` (`PodInputSlot`; `PodAssets.slot_for(role=..., target_dir=...)` picks one), download progress
  (`fetch_progress`, None when nothing was reported), whether it `receives_assets_while_running`, its asset volumes
  with their hourly price (`PodAssetVolumes`, `AssetVolumeUsage`) and `config_version`.
- **Add or remove an asset without a restart.** `add_pod_asset(pod_name, workspace, asset, role=...)` adds an asset,
  or some of its files (`paths`, `strip_prefix`), to an existing pod like the console's Inject: a running pod gets it
  within moments, a stopped pod at its next start (`AssetInjection.scheduled`). `remove_pod_asset(pod_name,
  workspace, connection_id)` removes one added that way, stops a download or clears a failed row
  (`PodAssetRemoval`). `plan_asset_attach(asset_id, selections)` counts the files and bytes file selections would
  place (`AttachPlan`).
- **Change a pod's input assets with a restart.** `update_pod` and `estimate_pod_update` take `add_input_assets`
  (create_pod's `input_assets` items) and `remove_input_assets` (connection ids). An older server ignores them; a
  change made only of them is refused there as having nothing to change.
- **Serve-check an asset.** `asset_serve_facts(asset_id)` says whether a model kept in Asset Hub can be served
  (`AssetServeFacts`, with the same names as `detect_model`; `ready=False` while it is still uploading).
  `ModelDetection` gains `engine`, `weight_formats`, `has_config` and `fit` (`ModelFit`: weights in GiB, KV cache
  bytes per token, maximum context).
- **Write to a host as a renter.** `message_host(workspace, title=..., pod=...)` (or `machine_id=...`) sends a
  message from a workspace to the host of a machine it uses; the host is notified by email
  (`MessageToHostSent`). `mark_workspace_messages_read(workspace, message_ids)` marks messages from hosts read
  (`WorkspaceMessagesRead`). Read the conversation in `get_workspace(...).host_messages`.
- **Platform notices.** `list_platform_notices()` returns the incidents and maintenance the Meshive team announced,
  as the console's banner shows them (`PlatformNotice` with `status`, times, `affected_services` and
  `user_guidance`).
- **Storage operations.** `list_storage_transactions(workspace)` lists volumes being created, grown or deleted, and
  `get_storage_transaction(transaction_id, workspace)` reads one, such as `create_storage`'s `transaction_id`
  (`StorageTransaction`: a `Transaction` with `capacity` in MiB and `storage_type`).
- **Read an image's settings.** `inspect_image(image, workspace=...)` returns what an image declares, like the
  console's Load button (`ImageConfig`: env, entrypoint, cmd, exposed ports, volumes, working directory); a private
  image takes `registry_login_id`.
- **Custom templates.** `create_template(name, image, workspace=..., ...)` and `update_template(template_id,
  workspace, ...)` save a custom pod template (`TemplateSaved`, a `Template` with `removed_envs` and
  `removed_ports`); each list argument replaces the stored one, and a secret env sent without a value keeps the
  stored value. Public ports without their own `locked` are saved locked unless `lock_public_ports=False`.
  `update_template(..., registry_login_id=None)` detaches the registry login. `delete_template(template_id,
  workspace)` deletes one; pods created from it keep their settings.
- **Machine disk and network diagnostics.** `MachineDetail` gains `network_status` (`NetworkStatus`: interfaces with
  link, speed and duplex, warnings, and recent automatic fixes as `NetworkEvent`s, whose `detail` is a read-only
  property over `.raw`) and `disk_health` (`DiskHealth`: each disk's state, the system disk's usage, the alert
  thresholds and the issues, recovering stalls included; None when disk monitoring isn't on). `disk_warnings` still
  lists active issues only.
- **Where a serving's outputs go, and idle-capacity sharing.** `deploy_serving(..., output_bucket_id=...)` sends an
  image or video serving's outputs to a connected bucket (None = Meshive storage). `scale_serving` takes
  `output_bucket_id`, `managed_output=True` (back to Meshive storage; the two can't be combined) and
  `share_idle_capacity` (True lets other workspaces use the serving's idle capacity and credits you what guests pay;
  official text models on vLLM only; False turns it off). `meshive.SHARING_CONSENT` lists what the user agrees to
  when turning sharing on, as the console's dialog does, and `Serving.sharing_needs_consent(share_idle_capacity)` says
  whether a change turns it on. An older server ignores these arguments.
- **Register a model that takes images.** `register_model(..., input_modalities=["text", "image"])` says what a
  model takes when its Hugging Face repo doesn't. When neither `framework` nor `input_modalities` is passed, the
  server now works both out from the repo, as the console does: a repo that doesn't say what it takes is a 422
  ('Modality Required'), and an image or video repo is refused with a 400 that says why.
- **Logs of every serving replica.** `get_serving_replica_logs(serving_id, replica_id)` reads a replica whose log is
  collected outside a pod, by its `ServingReplica.log_replica_id` (a replica with a `pod_name` is read with
  `get_pod_logs`). It returns `Logs`, with the run before in `previous` when there is one.
- **The official model catalog and GPU availability.** `list_official_models()` lists the models anyone can deploy.
  `get_model_availability(registration_id, workspace=..., max_context_tokens=...)` says which GPUs can serve a model
  now and what a replica costs (`ModelAvailability`: `status` available, unavailable or error, the price range,
  `suggested_cap_per_hour`, the memory it needs and `gpu_candidates` as `GpuCandidate`s; `within_cap(cap)` keeps
  the available ones under a price cap). It needs the admin or billing role and can take a few seconds.
- **More ways to submit a task.** `submit_task` and `estimate_task` take `project` (`{"asset", "entrypoint",
  "requirements_path"}`: run an uploaded folder from its entry file) instead of `script`, which is now optional
  (pass exactly one), `registry_login_id` for a private `image`, and `output_bucket` (None = the workspace's default,
  `"managed"` = Meshive storage, or a bucket id). `input_assets` items take `paths` and `strip_prefix` as in
  `create_pod`; an unknown key in an item now raises `ValueError` instead of being dropped. An older server
  ignores `registry_login_id`, `output_bucket` and the file picks, and refuses a task without a script.
- **Delete finished tasks.** `delete_tasks(workspace, task_ids)` deletes up to 100 finished tasks (`TasksDeleted`):
  they disappear from lists, details and logs and their script, requirements, env and args are erased; output
  assets and billing history stay. Tasks that can't go yet are in `skipped` (`TaskDeleteSkip` with `reason`
  not_found, active, finalizing or uploading).
- **Stop saving a task's outputs.** `discard_task_outputs(task_id)` stops an upload of /outputs that is still running
  (`TaskOutputsDiscarded`); files already uploaded stay. When nothing is uploading any more it is a `ConflictError`
  with `raw["detail"]["code"] == "upload_not_active"`.
- **Task GPUs and counts.** `list_task_gpus()` lists the GPUs a task can get now (`TaskGpu`: per-GPU hourly price,
  the most per task, vCPUs and RAM per GPU); tasks use another pool than pods. `get_task_counts(workspace)` counts a
  workspace's tasks per status (`TaskCounts`).
- **The shared model catalog.** `list_shared_models()` returns the models other workspaces opened up
  (`SharedModelList`: `items` as `SharedModel` with per-million-token prices, `availability` and host tiers, and the
  `base_url` to call them at). `SharedModel.model` is the `model` name to send, `shared/<api_model_id>`; calling
  one needs an inference key.
- **Inference requests.** `list_inference_requests(workspace, status=..., modality=..., limit=...)` lists a
  workspace's queued and finished requests, newest first (up to 200). `get_inference_request(request_id)` returns
  one, with `download_urls` (signed links to the result, about an hour each) once it succeeded.
  `cancel_inference_request(request_id)` cancels a queued one; anything else is a `ConflictError`.
  `InferenceRequest.error_message` is a read-only property over `.raw` (it comes from the model or the engine).
- **Webhooks.** `list_webhooks(workspace)`, `list_webhook_deliveries(workspace, webhook_id=..., request_id=...)` and
  `list_webhook_event_types()` read endpoints (`WebhookEndpoint`, with `platform` and `signed`), what was sent to them
  (`WebhookDelivery`) and the events there are (`WebhookEventType`). `create_webhook(workspace, url, event_types)`,
  `update_webhook(webhook_id, ...)`, `delete_webhook(webhook_id)` (its `ResourceAction.workspace` names the endpoint's
  workspace) and `test_webhook(webhook_id)` (sends the fixed test event; `WebhookTestResult`) change them. Events keep
  going to an endpoint until it is deleted, also after the API key that made it is revoked. A webhook URL is kept whole
  but left out of `repr()`; `WebhookDelivery.last_error` and `.request_body` and `WebhookTestResult.error` are
  read-only properties over `.raw`. They need the admin or billing role.
- **Inference keys.** `list_inference_keys(workspace)` lists your keys, or every key of the workspace for an admin
  or billing member (`InferenceKey`, with `created_by`, `is_mine` and `creator_is_member`).
  `create_inference_key(workspace, name=..., expires_in_days=...)` and `roll_inference_key(key_id, workspace)`
  return the value once in `InferenceKeyCreated.inference_key` (left out of `repr()` and `.raw`) and are never resent
  once the server may have started on them. A key doesn't expire unless `expires_in_days` is given, and it keeps
  working after the API key that created it is revoked or expires. A roll stops the old value at once and gives the
  key a new id. `revoke_inference_key(key_id, workspace)` revokes one.
- **Assets from a connected bucket.** `register_bucket_objects(credential_id, object_keys, workspace=..., name=...)`
  makes objects of a connected bucket one asset (`base_prefix` keeps their paths below a folder), and
  `register_bucket_prefix(credential_id, prefix, workspace=...)` links a whole folder as a reference asset
  (`BucketAssetRegistered`). Nothing is copied and Meshive doesn't bill their storage. A linked folder can be browsed
  and copied into Meshive storage (below), but it can't be used as a pod or task input directly; the objects
  registered with `register_bucket_objects` can. Object keys and folders are sent exactly as given.
- **Reference assets.** `browse_reference_objects(asset_id, sub_prefix=...)` lists the bucket folder behind a
  reference asset (`BucketListing`, now with `asset_id`, `sub_prefix` and `BucketObject.relative_path`).
  `preview_reference_subset(asset_id, include=..., exclude=...)` shows which files a copy would take (`SubsetPreview`),
  and `fetch_reference_subset(asset_id, include=... | object_keys=..., name=...)` copies them into a new asset kept in
  Meshive storage, billed per GiB-month (`AssetSubsetCopy`, "uploading" until done).
- **Saved credentials.** `get_hf_token_usage(token_id, workspace)` and `get_civitai_key_usage(key_id, workspace)` list
  the assets linked with a token or key (`CredentialUsage`), `get_registry_login_usage(registry_login_id, workspace)`
  the templates, pods and tasks that use a registry login (`RegistryLoginUsage`).
  `delete_hf_token`, `delete_civitai_key`, `delete_registry_login` and `delete_storage_credential` (each
  `(id, workspace)`) delete them; `check_storage_credential_delete(credential_id, workspace)` shows first what removing
  a bucket connection touches (`StorageCredentialDeleteCheck`). Removing a bucket connection deletes nothing in the
  bucket.
- **Default output bucket.** `set_asset_storage_setting(workspace, credential_id)` sets where task outputs go by default:
  a verified bucket, or None for Meshive storage. `AssetStorageSetting.replayed` is set on a replayed call.
- **Pod history.** `get_pod_history(pod_name, workspace, event_type=..., limit=..., offset=...)` returns a pod's
  history like the console's State history tab (`PodHistoryPage` of `PodHistoryEvent`): container exits the system
  detected, with `oom_kind`, `cause` and `summary`, and actions taken on the pod, with `action_status`.
  `get_pod_timeline(pod_name, workspace, start=..., end=...)` returns how long it was running, waiting and terminated
  (`PodTimeline`), and `list_pod_alerts(workspace=None, unread_only=...)` the recent alerts across pods (`PodAlert`).
  They need the admin or billing role. An entry's `message` is a property over `.raw`: it is what the container
  printed.
- **Invitations and removing members.** `list_invites(workspace)` lists the invitations sent in the last 24 hours
  (`Invite`) and `cancel_invite(invite_id, workspace)` cancels one. `check_member_removal(workspace, user)` says
  whether a member can be removed and counts the inference keys and port access keys that keep working after it
  (`MemberRemovalCheck`); `remove_member(workspace, user)` removes them. Inviting people and changing roles stay in
  the console.
- **Workspace billing.** `get_workspace_billing(workspace)` returns the console's Billing page (`WorkspaceBilling`:
  hourly price, 7-day average, charges per day for the workspace's whole life, this month's shared-model spend and
  credits), and `get_shared_earnings(workspace, start_date=..., end_date=...)` what sharing a serving's idle capacity
  earned (`SharedEarnings`: settlements and totals per model). Amounts are `Decimal`, except the per-day `history`
  rows, which are `DailyCost` (floats) as in workspace detail.
- **Account.** `get_referral()` returns your referral link, what it earned and the reward rule (`Referral`; the first
  call creates the referral code), `get_email_preferences()` whether the account gets product update mail
  (`EmailPreferences`), and `update_profile(username=...)` changes the account's display name (`AccountUpdated`).
- **Fan curves.** `get_fan_curve(machine_id)` returns a GPU machine's fan curve (`FanCurve`: mode `default`,
  `custom` or `driver`, the curve it follows, the saved custom curve, the default curve and the limits a curve must
  keep; points are `(temperature_c, fan_percent)` tuples), and `get_fan_status(machine_id)` each GPU's temperature
  and fans read from the machine now (`FanStatus`; a 503 'Fan status unavailable' is raised at once, not resent,
  since each attempt asks the machine again). `estimate_fan_curve(machine_id, mode=..., points=...)` checks a curve
  without saving it, and `set_fan_curve(machine_id, mode=..., points=...)` saves it (`FanCurveUpdate`; when the
  machine can't take it now, `applied` is False and it picks the curve up within about 5 minutes).

### Changed

- **Port access keys from an API key always expire.** The API refuses a key that never expires (`expires_in_days=0`)
  from an API key, and a roll of one: such keys are made and rolled in the web console. `create_access_key` documents
  30, 90 (default) or 365 days, `meshive port-key-create --expires` no longer takes `never`, and `deploy_serving`
  says that with autoscale off a new serving starts at most 10 replicas.

## v1.10.3

One fix: `meshive port-forward` now tells an HTTP/1.0 client when an answer sent in chunks broke off. Code
written for 1.10 keeps running.

### Fixes

- **`meshive port-forward`: an HTTP/1.0 client is told when an answer sent in chunks broke off.** Such a client
  can't read chunks, so it gets the data without them and reads until its connection closes. 1.10.2 reset that
  connection only for an answer that runs until the endpoint's own connection closes. An answer in chunks that
  ended without its last chunk was still closed in the ordinary way, so the client took it for whole (the
  forwarder's log line said `(cut short)`). The connection is now reset in both cases. As before, the reset can't
  be relied on on Windows; the log line says so there. Clients that speak HTTP/1.1 were never affected.

## v1.10.2

Fixes only: `meshive port-forward` no longer takes a cut connection for the end of an answer, and a refused
certificate is reported at once instead of after retries. Code written for 1.10 keeps running.

### Fixes

- **`meshive port-forward` no longer takes a cut connection for the end of an answer.** An answer without a
  `Content-Length` and without chunks runs until the endpoint closes its connection. The forwarder passed such an
  answer on as complete whenever the connection closed in the ordinary way, also when TLS's closing message was
  missing. Anyone on the network path can close a TCP connection; only the endpoint can send that message. Without
  it the answer now counts as cut short: it is not given its last chunk, and the log line says `(cut short)`.
  Answers with a length or in chunks were never affected.
- **An HTTP/1.0 client is told when such an answer broke off.** It reads until its connection closes, so the
  forwarder now resets its connection instead of closing it. That can't be relied on on Windows, where a
  connection is ended in the ordinary way before it is closed; the forwarder's log line says so there.
- **A refused certificate is reported at once.** The SDK and CLI treated it like any other connection failure and
  tried again, with the usual waits, before giving up. The same certificate would be refused each time, so the
  first refusal is now the answer.

## v1.10.1

The CLI and SDK now connect on computers where an antivirus or a company proxy inspects HTTPS. Code written for
1.10.0 keeps running. Installing this release adds one package, `truststore`.

### Fixes

- **The CLI and SDK connect on computers where HTTPS is inspected.** An antivirus or a company proxy that inspects
  HTTPS answers in the server's place with a certificate signed by its own root, which it adds to the operating
  system's certificate store. Only the roots in the `certifi` bundle were trusted, so every command failed with
  `CERTIFICATE_VERIFY_FAILED ... unable to get local issuer certificate` while browsers on the same computer worked.
  The roots your operating system trusts are now trusted as well: the Windows certificate store, the macOS keychain
  and the system CA files on Linux. The `certifi` roots stay trusted next to them, so a setup that worked keeps
  working, and the certificate and host name are checked as before.

### Changes

- **`truststore` is a new dependency**, and `certifi` (which `httpx` already installed) is now named as one. The
  operating system checks the certificate through `truststore`. Where it can't be loaded, the roots Python's `ssl`
  module reads from the system are added to the `certifi` bundle instead; that covers Windows and Linux, not the
  macOS keychain.
- **`SSL_CERT_FILE` and `SSL_CERT_DIR` work as before**: when one is set, only the certificates it names are
  trusted. A client given its own `transport=` still takes its certificate settings from that transport.
- **`meshive port-forward` trusts the same roots for the pod's address** as the SDK does for the API. It used
  Python's default, which finds no roots on a macOS Python whose certificates were never installed. With
  `SSL_CERT_FILE` or `SSL_CERT_DIR` set it now also trusts only what they name.
- **A certificate error says what to do.** When a command fails because the certificate isn't trusted, the CLI adds
  what usually causes it and how to fix it (add the inspecting program's root to the computer's certificate store,
  or point `SSL_CERT_FILE` at it), or names the variable that narrowed the trusted roots. When the certificate's
  dates or host name are what is wrong, it says that instead. On Windows and macOS the text of the error itself
  now comes from the operating system, so it no longer reads `CERTIFICATE_VERIFY_FAILED` there.
- **On Windows and macOS the operating system checks each new connection's certificate.** That can take longer
  than the in-memory check did when the system looks a certificate up over the network, and a client shared
  between threads opens its connections one at a time.

## v1.10.0

A pod's public ports can be locked, and from this release new pods are created with them locked. A locked port lets
in only workspace members signed in to the console, and programs that send one of the port's access keys. Code
written for 1.0 to 1.9 keeps running, but read "Changed" below: the public ports it creates are now locked. The new
calls need a Meshive API server that has them; an older server answers with an error that says so.

This release also shows why a pod keeps restarting or failed to be created, lists disk warnings for hosts and the
scratch disks a pod create, edit or move affects, and lets you send feedback to the Meshive team.

### Changed

- **New pods get locked public ports.** `create_pod` and `meshive pod-create` now create every port that is exposed
  over HTTPS locked: the ports you open with `ports`, and the ports the template opens (those follow the template
  author's choice when there is one). Until 1.9 they were open to anyone with the URL. A script that creates a pod
  and then calls its public URL without a key now gets `401`: create an access key for the port and send it (see
  below), or keep the old behavior:
  - `create_pod(..., lock_public_ports=False)` or `meshive pod-create ... --no-lock` creates every public port open;
  - `ports=[{"port": 8888, "locked": False}]`, a `template_ports` item with `"locked": False`, or
    `--unlock-port 8888` leaves one port open.

- **Ports an update newly makes public are locked too.** `update_pod` and `meshive pod-update` lock a new public
  port (`ports`), a port the pod keeps internal that the update exposes (`template_ports` with `"external": True`)
  and, when the pod moves to another template, the public ports that template adds. `lock_public_ports=False`,
  `"locked": False` on the port, `--no-lock` or `--unlock-port` leave them open, as above.
- **Ports that are public already are never touched.** Pods that exist keep their ports as they are, and an update
  leaves the lock of a port that is public already alone, whether it is locked or was unlocked on purpose. Only
  naming the port changes it: `"locked"` on its `template_ports` item, `--lock-port` / `--unlock-port`, or
  `set_port_lock`. An update that makes no port public sends no lock value and makes no extra request.
- **Extra read requests.** `create_pod` and `estimate_pod` read the template first, so that each port it exposes is
  sent with a lock value, and check that the server can lock ports before they send a lock: one or two reads per
  call. `update_pod` and `estimate_pod_update` read the pod when the change exposes a port or moves the pod to
  another template (to tell which ports are public already), the new template in the latter case, and make the
  same check before they send a lock: up to three reads, none for a change that makes nothing public.
- **Two hosting commands are renamed.** `meshive machine-list` is now `meshive machine-list-for-rent`: it puts
  a machine up for rent without asking, which its old name didn't say (other tools use `list` to show things). To see
  your machines, use `meshive machines`. `meshive host-messages-read` is now `meshive host-messages-mark-read`: it
  marks messages read without showing them (`meshive host-messages` shows them). The old names keep working and
  print a note on stderr; the output, `-o json` and the exit code are unchanged. They will be removed in 2.0.
- **A port is never opened by mistake.** When the server can't lock ports, because the platform has locking
  turned off or the server predates it, `create_pod`, `estimate_pod`, `update_pod` and `estimate_pod_update` raise
  `EndpointLockUnavailableError` (a `ConflictError`) and nothing is created or changed. The message says how to go
  ahead with open ports. The SDK does not retry with open ports by itself.

- **`Transaction.failure_reason` no longer quotes a Normal event.** When a failed step has no failure reason, only a
  Warning event's message is used, then the step's detail; a Normal event only narrates what happened.

### What's new

- **Lock state on pods.** `PodEndpoint.locked` is the lock chosen for a public port, `access` is `"internal"`,
  `"locked"` or `"unlocked"`, and `access_key_count` counts the keys that work now. `meshive pod` shows an ACCESS
  column. `PodEstimate.port_locks` and `PodCreated.port_locks` list the lock each public port is created with
  (`PodUpdateEstimate.port_locks` and `PodUpdated.port_locks` list what an update sends), and
  `wait_for_new_pod(..., port_locks=created.port_locks)` checks the new pod against it (`PortNotLockedError` if a
  port that should be locked is open).
- **Lock or unlock a port.** `set_port_lock(pod, workspace, port, True)` locks a public port and `False` unlocks
  it, without restarting the pod. Unlocking keeps the port's access keys; they work again when it is locked again.
- **Access keys for programs.** `create_access_key(pod, workspace, port, name)` returns an `AccessKeyCreated`
  whose `access_key` is the key's value. It is returned this once and can't be read again. Programs send it as
  `Authorization: Bearer <key>`, or as `X-Meshive-Key: <key>` when the app uses `Authorization` itself. A key lasts
  90 days by default (`expires_in_days` 30, 90 or 365, or 0 for a key that never expires). `list_access_keys` lists a
  port's keys by name and first characters, never their values. `roll_access_key` replaces a key's value and keeps
  the old one working for `overlap_seconds` (an hour by default) so clients can be moved; `revoke_access_key` stops
  a key within seconds. A connection that is already open stays open until it closes. The value is left out of
  `repr` and of `.raw`.
- **Creating and rolling a key are not resent.** Each call issues a new value, so after a timeout the SDK does not
  send the request again; check `list_access_keys` first.
- **CLI.** `meshive port-lock` and `meshive port-unlock <workspace> <pod> <port>`; `meshive port-keys`,
  `meshive port-key-create --name NAME [--expires DAYS|never]`, `meshive port-key-roll KEY_ID [--overlap now|1h|24h|7d]`
  and `meshive port-key-revoke KEY_ID`. `port-key-create` prints the value once (`-o name` prints only the value).
  `meshive port-keys` shows when each key was last used (LAST USED: `2 hours ago`, or `never`). Unlocking, rolling
  and revoking ask first; `pod-create` and `pod-update` say which ports would be locked and which open before they
  ask. Both take `--no-lock`, `--lock-port` and `--unlock-port`.
- **`meshive port-forward` for apps that can't send a key.** `meshive port-forward <workspace> <pod> <port>` listens on
  `http://127.0.0.1:<port>` and passes every request on to the port's public address with the access key added
  (as `X-Meshive-Key`; your app's own `Authorization` is left alone). Point an app that only takes an address at
  it: a ComfyUI client, a browser, a library with no way to set a header. WebSockets, streamed answers and uploads
  go through. The key is read from the `MESHIVE_ACCESS_KEY` environment variable or from `--key-file`, never from
  the command line, and a port that isn't locked needs none. It answers only on 127.0.0.1 and refuses requests
  made by web pages on other sites (`--allow-origin` names a page that may use it), but programs on your computer
  reach the port through it without a key. `--listen PORT` picks another local port and `-v` prints one line per
  request. It runs until Ctrl+C and uses only the Python standard library.
- **Waiting for a lock to take effect.** A lock choice can take a few seconds to reach every route of the port, and
  until it does a locked port may still be reachable without a key. `PodEndpoint.lock_state` and `PortLock.state`
  are `"locked"`, `"locking"`, `"unlocked"` or `"unlocking"` (`None` from a server that doesn't report it);
  `locked` and `access` still say what was chosen. `wait_for_port_lock(pod, workspace, port, timeout=60, interval=1)`
  reads the pod until the state is `"locked"` or `"unlocked"` and returns the endpoint. Like `wait_for_pod`, it
  raises `WaitTimeoutError` when the time runs out; the error's `last` is the endpoint as last read. A server that
  doesn't report lock states returns at once. `meshive port-lock` and `meshive port-unlock` wait by default (up to
  60 seconds, progress on stderr) and exit with code 1 when the choice isn't confirmed by then, or when the check
  fails; they still print the state (`access: Locking… (…)`). `--no-wait` skips the wait and exits 0. `meshive pod`
  shows `Locking…` or `Unlocking…` in the ACCESS column meanwhile.
- **Expired access keys.** An expired key stays in `list_access_keys` for 30 days, with `AccessKey.expired` set, and
  it can be rolled or revoked. Rolling an expired key ignores `overlap_seconds`, and `previous_value_valid_until`
  is `None`. `meshive port-keys` shows `expired 3 days ago (2026-11-13 09:00 UTC)` in the EXPIRES column, and
  `meshive port-key-roll` says the key has expired instead of the overlap warning.
- **When a key was last used.** `AccessKey.last_used_at` is when a program last got through with the key (with its
  previous value too, while that still works after a roll), or `None` when it hasn't been used. It is updated every
  few minutes, so a key used just now may show an older time. Use it to find keys nobody uses any more, and revoke
  them.
- **Pages on other sites (preflight requests).** A browser asks a locked port with a CORS preflight request
  (`OPTIONS`) before a page on another site calls it, and that request carries no key, so the lock refuses it.
  `set_port_preflight(pod, workspace, port, True)` lets those preflight requests reach the app without a key;
  every other request still needs one, and the app's own CORS settings decide which sites may call it. It is off for
  every port until you turn it on, and it is kept when the port is unlocked and locked again.
  `PodEndpoint.allow_preflight` says whether it is on (`None` for an internal port and from a server that doesn't
  report it). On the command line: `meshive port-preflight <workspace> <pod> <port> on|off`; `on` asks first,
  because a key put in a web page is visible to everyone who opens that page. `meshive pod` lists the locked ports
  that let preflight requests through, below the endpoint table.
- **Sign out browser sessions.** Workspace members who open a locked port in a browser stay signed in there for 7
  days. `revoke_browser_sessions(pod, workspace)` (`meshive pod-browser-sessions-revoke <workspace> <pod>`, which
  asks first) signs out those sessions on every public port of the pod within seconds; members enter again through
  the console. Access keys keep working, and connections that are already open stay open. It returns a
  `BrowserSessionsRevoked` with the number of public ports and when the sessions were cut.
  `revoke_workspace_browser_sessions(workspace)` (`meshive workspace-browser-sessions-revoke <workspace>`) does the
  same for every pod in the workspace at once.
- **Permissions.** Locking, unlocking, the preflight setting, signing out browser sessions, and creating, rolling
  and revoking keys need a read & write key from a workspace admin or billing member. Listing keys works with a
  read-only key.

- **Disk warnings for hosts.** `MachineDetail.disk_warnings` lists the disk problems the console shows for a machine,
  each as `{"kind", "device", "since", "value", "threshold"}`: `stall` (a disk stopped responding; new workloads on
  the machine are paused and its listing is turned off), `slow` (writes are slow even when the disk is lightly
  loaded; `value` is milliseconds per write) or `full` (the system disk, device `/`, is almost full; `value` is the
  percent used). `meshive machine <id>` adds a `disk` line to its Diagnostics block, for example
  `nvme0n1 not responding` or `/ 92% used`. From a server that doesn't send them yet the list is empty.
- **Why a pod stopped.** `get_pod` now returns `Pod.recent_exits`: the times the pod's main container ended
  abnormally, newest first (up to 5), each with `at`, `reason` (as Kubernetes reports it: `OOMKilled`, `Error`,
  `ContainerCannotRun`, ...), `oom_kind` (`"ram"` when it went over its RAM limit, `"vram"` when the GPU ran out of
  memory), `exit_code` and `message`. A clean exit (code 0) is listed only when the pod restarted after it. For a GPU out-of-memory error, `message` is
  the error line the program logged; any `message` can come from the pod, so treat it as untrusted text (credentials
  and signed URLs are taken out, and it is at most 300 characters). `meshive pod <workspace> <pod>` shows them in an
  EXITED table. Pods from `list_pods` and from a server that doesn't send them have `recent_exits=None`.
- **Send feedback.** `send_feedback(summary, kind=..., details=..., tool=..., error_code=...)` and
  `meshive feedback "one line" [--kind bug|idea|complaint] [--details TEXT]` send a bug report, an idea or a
  complaint to the Meshive team, as the console's Send feedback does. It needs a key with the write scope. `tool` and
  `error_code` name a call that failed and the code it returned; the server keeps them only as lowercase
  identifiers. Leave secrets, environment values, log output and resource names out of the text. The team reviews
  every report. When the server isn't taking feedback it answers `NotFoundError` (title `Feedback Unavailable`); an
  account that sends several in a short time gets `RateLimitError` (title `Too Many Reports`; `retry_after` says when
  to send again).
- **Scratch disk warnings.** `Pod.scratch_disks` lists the platform disks at the template's workspace folders
  (`[{"path", "size_gib", "price_per_hour"}]`); a move to another machine deletes them with their files.
  `PodEstimate` and `PodUpdateEstimate` add `scratch_disk` (the disk after the request: `price_per_hour` for the
  disks the request creates, `total_price_per_hour` for all of them, `None` from a server that doesn't send it) and
  `warnings` (`[{"code", "message"}]`, such as a scratch disk the change deletes or erases on spot). `pod-create` and
  `pod-update` print each as a `warning:` line before asking (on stderr for json and name output), the move and
  consent messages of `pod-start` and `pod-update` name the scratch disk and its path instead of "unpreserved
  workspace files", `meshive pod` adds a `scratch` line with each disk's path, size and price per hour, and
  `pod-watch` shows a folder that overlaps one of your volumes as `blocked (your volume)`.
  From a server that doesn't send them yet, `scratch_disks` and `scratch_disk` are `None` and `warnings` is empty.
- **Why a pod keeps restarting or failed.** The server now classifies a failure into a fixed `cause` (such as
  `gpu_out_of_memory`, `command_not_found` or `image_not_found`) with a `summary` sentence, and gives the line the
  program printed separately as `output`/`message` (untrusted text, at most 300 characters).
  - `Pod.restart_count` counts the main container's restarts in the current run, and `Pod.last_exit` (a `PodExit`)
    is its last exit while that matters: within the last 30 minutes of the current run, while the status is error,
    shortly before the system stopped the pod for failing repeatedly, or behind a failed creation. Both are on `list_pods` items too. `status` can
    stay `running` while the container keeps ending, so read these instead.
  - `PodExit` adds `cause`, `summary` and `current_run` (whether a `recent_exits` item belongs to the current run).
    `recent_exits` now also lists a clean exit (code 0) that the pod restarted.
  - `Pod.creation_failure` and `Transaction.failure` are a new `Failure` (`cause`, `summary`, `output`, `exit_code`,
    `at`, `ref`). `Transaction.failure_reason` uses `failure.summary` when it is there.
  - `Logs.previous` is a new `PreviousRun`: the main container's last run that ended, kept apart from the current
    run's `lines` (`ended_at`, `reason`, `exit_code`, `cause`, `summary`, `output`, `lines`, `truncated`,
    `unavailable`, and `text`).
  - `PodCreated.pod_name` is set right away, and `get_pod(pod_name)` answers from the start: status `creating` while
    it is created, `terminated` with `creation_failure` when the creation failed; such a pod has no record yet and
    carries its create transaction as `Pod.transaction_id`. `list_pods(workspace, name=...)`
    finds a pod by its display name, including one being created or whose creation failed in the last 24 hours.
    `wait_for_new_pod(..., pod_name=created.pod_name)` finds the new pod by it, and a pod that isn't found yet while
    waiting is waited for.
  - `meshive pod` prints a line under the status, such as `Restarted 3 times · The GPU ran out of memory. · 2
    minutes ago` or `Create failed: The command was not found (exit code 127).`, with the program's line under it.
    `meshive logs` prints the run that ended first, between `--- previous run (...) ---` and `--- current run ---`.
    `meshive pod-create` prints the pod name the server returned.

  From a server that doesn't send them yet, the new fields are `None`, `list_pods(name=...)` filters the full list
  itself, and `pod_name` stays `None`.

### Fixed

- **CLI: the OWNER column of `meshive workspaces` is the last column.** In 1.9.0 it came between ID and ROLE, so a
  script that reads the table by position got an email where it read the role, and a workspace with several owners
  shifted the following columns once more. NAME, ID, ROLE, STATUS, PODS and PRICE/HR are back where they were before
  1.9.0, and several owners are joined with `,` and no space. `-o json` stays the format meant for scripts.

- **`pod-start` and `pod-update` mention local storage only when the pod has it.** The move and consent messages
  added "Attached local hostPath storage stays on the old node." for every pod.
- **`pod-update` previews name a new local volume.** The `volumes` line showed it as `None→/path`; it now reads
  `name (new local)→/path`.

## v1.9.0

You can run commands in a running pod and upload files from your computer to Asset Hub, without SSH or the console.
Code written for 1.0 to 1.8 keeps working. The new calls need a Meshive API server that has them; an older server
answers with an error that says so.

### What's new

- **Resource display names.** Pods expose their template name and attached storage names through
  `template_id`, `template_name` and `linked_storages` (`PodStorage`). Storage exposes attached Pod names through
  `linked_pod_details` (`StoragePod`); `linked_pods` retains the original lookup keys. CLI Pod and storage details
  print these names, and `pods --all` shows workspace names.
- **Workspace owners.** `Workspace.owner_emails` lists the current billing members. The CLI workspaces table
  shows owners alongside your role, so workspaces with the same name can be distinguished.
- **Run a command in a pod.** `run_command(pod, workspace, command)` runs it with `sh -c` in the pod's main container
  and returns its exit code, stdout and stderr (`CommandResult`, 64 KiB of output at most). It waits up to `timeout`
  seconds (1 to 25). For longer work pass `background=True`: it returns a `run_id` at once, and
  `get_command_run(pod, workspace, run_id)` returns a `CommandRun` with its state (running, exited or lost), exit code
  and the end of its output. A run is lost when the pod restarts. It needs a read & write key, like `ssh_access`.
  Calling it again runs the command again, so a failed call is resent only when the server surely never ran it.
- **Upload files to Asset Hub.** `upload_asset(path, workspace=...)` uploads a file, or a folder with everything in it,
  as a new asset and returns an `UploadedAsset`. Files over 200 MiB go up in parts. If it fails, the upload is
  cancelled. Symbolic links in a folder are skipped. The steps are also available on their own, on both clients:
  `start_asset_upload`, `asset_upload_part_urls`, `complete_asset_upload` and `abort_asset_upload`. Upload links are
  sent without your API key.
- **Stop a background run.** A background `CommandResult`, and a `CommandRun` while it is running, carry
  `stop_command`: run it with `run_command` to stop the run and everything it started (the run then ends as exited
  with code 143). The CLI prints it as a ready `meshive pod-exec` line.
- **CLI.** `meshive pod-exec <workspace> <pod> -- <command>` prints the command's output and exits with its exit code
  (124 when it was stopped at `--max-seconds`). `--background` starts it detached; `meshive pod-exec-status
  <workspace> <pod> <run-id> --wait` follows it. `meshive asset-upload <workspace> <path>` uploads a file or folder.

## v1.8.0

Hosts can now run their machines from the SDK and CLI: maintenance windows, listing, setup retries, removal,
messages with the workspaces that use a machine, and payouts. You can also see what your API keys did, with the
result of each request. Tasks also report whether their outputs were saved, and how far saving has got, as the console shows it.
Code written for 1.0 to 1.7 keeps working.

### What's new

- **See who uses a machine.** `get_machine` returns a `MachineDetail`, which is a `Machine` with the other users'
  pods and volumes on it (`clients`), the maintenance summary, boot and network diagnostics, and the platform fee.
  `meshive machine <id>` prints them as Clients, Maintenance and Diagnostics blocks. Machines from `list_machines`
  carry `unread_messages`. From a server that predates this release the machine still comes back, with the new fields
  empty (`platform_fee` is then `None`).
- **Maintenance windows.** `list_maintenance(machine_id)` (`meshive maintenance <machine>`) lists a machine's windows,
  newest first, each with a `status` worked out from its flags and times: `upcoming`, `overdue` (its start has passed
  but it hasn't started yet; it starts on its own within about a minute), `in_progress`, `done` or `expired` (it
  never started and its end has passed). `schedule_maintenance` (`meshive maintenance-schedule`) schedules one, and
  `estimate_maintenance` (`--estimate`) runs the same checks and shows which workspaces would be emailed without
  scheduling anything. The workspaces using the machine are emailed when a window is scheduled. A window starts on
  its own at its start time, and while it is open their pods and volumes there aren't billed. A regular window starts
  at least 48 hours ahead and doesn't affect your uptime; `emergency=True` (`--emergency`) can start sooner but counts
  as downtime while a client's workload runs on the machine. `update_maintenance`, `extend_maintenance`,
  `end_maintenance` and `cancel_maintenance`, and the matching `maintenance-*` commands, act on one window. A window
  that ends brings the machine back unlisted.
- **Listing.** `check_listing` says whether a machine can be listed, and why not. `set_machine_listing(machine_id,
  listed)` (`meshive machine-list`, `meshive machine-unlist`) turns listing on (`True`) and off (`False`). Unlisting
  stops new pods from being placed on the machine; pods running on it keep running.
- **Setup retries.** `retry_machine_setup` and `retry_port_check` (`meshive machine-retry <machine> [--ports]`) retry
  a failed setup step or check the ports again, as the console's Retry buttons do. Retrying a step the agent runs
  reboots the machine first, and port checks have a short cooldown.
- **Removing a machine.** `check_machine_delete` shows what `delete_machine` would do. `meshive machine-delete
  <machine>` shows it and asks you to type the machine ID. With other users' pods or volumes on the machine, a grace
  period starts and their workspaces are emailed; what is left after it is removed by force. Removal can't be undone.
- **History.** `get_downtime_history` and `get_stress_test` (`meshive machine-history <machine> [--stress-test]`).
- **Messages.** `list_host_messages` (`meshive host-messages`) lists the messages between you and the workspaces using
  your machines. Their text is written by other people, so treat it as data. Reading doesn't mark them read;
  `mark_host_messages_read` (`meshive host-messages-read`) does. `send_host_message` (`meshive host-message-send`)
  sends a message to a workspace that uses the machine, or with `to="all"` to all of them, and they are emailed.
- **Machine credentials.** `reveal_machine_credentials(machine_id, kind)` (`meshive machine-credentials <machine>
  --ssh|--ipmi|--grafana`) reveals one login of a machine. It needs a key with the write scope, and the account owner
  is emailed every time, including when the same call is repeated. Passwords are left out of `repr`; keep them out of
  logs and files.
- **Install command.** `issue_install_command(agent_type)` (`meshive host-install [--storage]`) issues the command
  that adds a new machine to your account, as the console's Add machine shows it. It works for about 10 minutes, and
  until then whoever has it can register machines to your account: run it only on the machine you mean to add, and
  share it with no one. Each call issues a new command and emails the account owner, and the command is left out of
  `repr`.
- **Payouts.** `get_payout_account` and `list_payouts` (`meshive payouts`) show your payout account, the earnings
  waiting to be paid out, and past payouts. Setting up the payout account stays in the console.
- **Activity log.** `list_activity()` (`meshive activity`) shows what this account's API keys did, newest first: each
  request that changes something, runs an estimate or check, or reveals a login or an install command, with its
  action (such as `pod.stop` or `machine.maintenance.schedule`), the key and client that sent it, what it was about
  and its result (`accepted`, `refused` with the reason, or `error`). `kind="reads"` (`--reads`) shows read requests
  as hourly counts. Filter by key (`key_id`, `--key`) and time (`since`, `until`; the last 30 days by default, at
  most 180 days per call), and page with `limit` and `offset`. Requests can also be filtered by result (`outcome`,
  `--outcome`: `accepted`, `refused` or `error`) and by action (`action`, `--action`): one action such as
  `pod.delete`, or every action under a prefix that ends in `.`, such as `machine.`. Request contents are never
  recorded, and activity is kept for 180 days. The console shows the same under Account → API keys → Activity, where you can also revoke a key.
  It returns an `ActivityPage` of `ActivityEvent` or `ReadActivity` items.

Every new method is on `AsyncMeshive` too. Reads, estimates, checks and the activity log need the read scope; the rest
needs the write scope. A machine that isn't yours is a `NotFoundError`, like a missing one, and a server that predates
a method answers with `NotFoundError` ("does not support … yet").

The CLI asks before anything that reaches other users or reveals a secret (scheduling or changing maintenance,
unlisting, removing a machine, sending a message, revealing credentials, getting an install command) unless you pass
`--yes`. `machine-list`, `machine-retry` and `host-messages-read` change only your own machine and don't ask, as in the
console.
- **`Task.outputs`** is a `TaskOutputsStatus`: what happened to the files the task wrote to `/outputs`, worked out by
  the server. Its `phase` is `running` until the task ends, then `preparing`, `uploading`, `retrying` or
  `registering` (being added to Assets) while the files are saved (`saving` is `True`), and in the end `saved`,
  `partially_saved`, `not_saved`, `discarded` or `empty`. While saving, progress is `files_so_far` of
  `files_to_upload` files and `bytes_so_far` of `bytes_total` bytes. `files_total` also counts the files over the
  task's file limit (`files_over_limit` of them, over `files_limit`), which aren't uploaded, so use `files_to_upload`
  for progress. Some tasks don't report a total while they are saved: `files_total`, `bytes_total` and
  `files_to_upload` are then `None`. Once saved, `asset_id` and `asset_name` name the asset. `partially_saved` means
  `files_not_saved` files are missing; `last_error` says why an upload failed. `list_tasks`, `get_task` and
  `submit_task` return it. From a server that predates it, `outputs` is `None`, and the `output_*` fields are still
  there.
- **`meshive task <id>`** shows it on the `outputs:` line: the progress while saving
  (`uploading · 48/126 files · 41.2 of 108.6 MiB`, or
  `uploading · 48 files so far · 41.2 MiB · total not known yet`), the asset once saved
  (`saved to Assets as my-run (asset_...) · 126 files · 108.6 MiB`), and for a partial save how many files are
  missing (`Only 2,000 of 2,431 output files were saved — 431 were over the 2,000-file limit.`). `meshive tasks` adds
  an OUTPUTS column when the server sends the status.

### Changes

- **A write cut off mid-request can be looked up like one that timed out.** When the connection broke after a write
  was sent (`httpx.RemoteProtocolError` "Server disconnected without sending a response.", `httpx.ReadError`,
  `httpx.WriteError`, ...) or its answer couldn't be decoded (`httpx.DecodingError`), the error came without
  `idempotency_key`, `operation_method` and `operation_path`, so a generated key was lost. Every `httpx.RequestError`
  a write ends with now carries them, as timeouts and API errors already did: pass them to `get_operation` to see
  whether it was applied. Which errors are resent hasn't changed; these still are not, since the server may have
  applied the write.
- **`framework="sglang"` is no longer accepted.** Meshive serves text models with vLLM, and image and video models
  with ComfyUI. `register_model(..., framework="sglang")` now gets a 400 from the server (`MeshiveAPIError`) that says
  so; older SDK versions get the same answer. Leave `framework` out or pass `"vllm"`. Models you registered with
  SGLang before stay registered.
- **`meshive model-register --framework`** accepts only `vllm`, the default.
- **The server checks `framework`.** The SDK no longer keeps its own list of engines: it only checks that
  `framework` is a non-empty string (`ValueError` otherwise), and the server answers an engine it doesn't serve with a
  400.
- **`meshive task <id>` says `log: deleted …` where it said `outputs: deleted …`.** After its retention period only a
  task's log is deleted; its outputs stay in Assets. `Task.outputs_purged_at` is when the log was deleted.
- **A write the server already answered says so.** When a write is sent with an `idempotency_key` the server has
  already answered (a retry, or a key used again), the server returns its first answer and does nothing new. The
  result used to look like a fresh success; it now has `replayed=True`: the write was done once, by the earlier
  request. Every result of a write that takes `idempotency_key` has the field, except `connect_storage`, which
  returns the storage's connection state (`ResourceAction`, `PodCreated`, `PodUpdated`, `StorageCreated`,
  `StorageUpdated`, `WorkspaceCreated`, `WorkspaceUpdated`, `TaskSubmitted`, `AssetImported`, `WatchedFolders`,
  `MaintenanceAction`, `ListingResult`, `RetryResult`, `MachineDeleted`, `MessageSent` and `MessagesRead`), and it is
  `False` when this request did the write. To do it again as a new write, use a new key.

## v1.7.0

Creating a client is much cheaper, and clients can share connections. Code written for 1.0 to 1.6 keeps working.

### What's new

- **Share connections between clients.** Code that creates many clients, such as a server with one per request and
  API key, can create one transport and pass it to each:

  ```python
  transport = httpx.AsyncHTTPTransport()                         # once, at startup
  async with AsyncMeshive(key, transport=transport) as client:   # per request
      ...
  await transport.aclose()                                       # at shutdown
  ```

  `Meshive` takes an `httpx.HTTPTransport` the same way. Only the connections are shared. Every client still sends
  its own key and headers with each request, keeps its own cookies and applies its own `timeout`, so nothing one
  client receives reaches another. `close()` and leaving a `with` block don't close the transport; you do. All the
  clients wait for the same pool, so size it for them (`limits=httpx.Limits(...)`), and use an async transport from
  one event loop only. Proxy and certificate settings come from the transport as well (`proxy=`, `verify=`):
  `HTTPS_PROXY` and the other proxy variables aren't read for it. With many requests in flight at once, separate
  clients can use less CPU than one shared pool, so measure before you switch.

### Changes

- **Creating a client is cheaper.** Each client used to build its own SSL context, which loads the whole CA bundle
  and took a few milliseconds of CPU, most of the cost of a client. Clients now reuse one per thread, built the same
  way, so the same certificates are trusted. It is built again when `SSL_CERT_FILE` or `SSL_CERT_DIR` changes or
  `truststore.inject_into_ssl()` runs. Other changes to the CA files reach only threads that haven't created a client
  yet.
- **A long-running create is resent when no connection was free.** `create_pod` with a model set or a Hugging Face
  token treated `httpx.PoolTimeout` like a timeout whose outcome is unknown. Nothing had been sent, so it is now
  resent like a refused connection.

## v1.6.0

You can now create, rename and delete workspaces from the SDK and CLI, and wait until a new one is ready to use. Code
written for 1.0 to 1.5 keeps working.

### What's new

- **Create a workspace.** `create_workspace("research")` and `meshive workspace-create research` create an empty
  workspace and return its ID (`created.workspace`) at once. A workspace costs nothing by itself; the pods, storage
  and tasks in it are billed as usual, so the command doesn't ask for confirmation. Leave the name out and the server
  generates one (like `my-workspace-ab12`). A name is up to 63 characters and must be unique among your workspaces: a
  taken one raises `ConflictError` ("Name Taken"). API keys work across your whole account, so the key that created
  the workspace can use it once it is running. `estimate_workspace` and `meshive workspace-create --estimate` check
  the name and create nothing; a read-only key can run them. `AsyncMeshive` has the same methods.
- **Wait until it is running.** A new workspace is `creating` while it is set up, and pods and tasks are refused
  until it is `running`. Storage and serving don't check, so they can fail if you use them earlier.
  `wait_for_workspace(created.workspace)` and `meshive workspace-create --wait` poll until the workspace is
  `running` (up to 180 seconds by default; `--wait-timeout SECONDS` on the command line). Status `error` raises
  `MeshiveError` at once. A workspace that isn't in your workspace list yet, or is listed as `terminated`, is waited
  for like `creating`, because the list can lag a moment behind a create. If the time runs out, `WaitTimeoutError`
  names the workspace and the last status seen; a workspace that is still `terminated` then failed to set up.
- **Rename a workspace.** `update_workspace(workspace, name="research-2")` and
  `meshive workspace-update <workspace> --name research-2` change its name. The ID stays the same, so whatever uses it
  keeps working, and every member sees the new name. The admin and billing roles can rename; a viewer gets
  `PermissionDeniedError`. The rules for a new name are the ones for a new workspace, a taken name raises
  `ConflictError` ("Name Taken"), and a blank one raises `ValueError`. `estimate_workspace_update` and
  `meshive workspace-update --estimate` show the current and new name and change nothing; a read-only key can run
  them, with the same roles. The command asks before renaming unless you pass `--yes`.
- **Delete an empty workspace.** `delete_workspace(workspace)` and `meshive workspace-delete <workspace>` delete a
  workspace that holds nothing, which can't be undone. The same admin and billing roles can do this. Anything still in
  it refuses the delete with `ConflictError` ("Workspace Not Empty"), and `err.raw["detail"]["blockers"]` counts what
  is left: pods, storage, servings, tasks (finished ones too), task outputs still being saved, assets, custom templates
  and models, credentials, webhooks, inference keys, other members, open invitations, payouts still pending and
  operations in progress. `check_workspace_delete(workspace)` and `meshive workspace-delete <workspace> --check` show
  the same list and delete nothing; a read-only key can run them, with the same roles, and `--check` exits 1 if the
  workspace can't be deleted. A person can still delete a workspace that holds things in the console, which removes
  what's in it for good. The deletion runs in the background: the workspace leaves your list within a moment, and its
  name stays taken for a while.
- **Older servers.** A server that predates this release answers with `NotFoundError`, saying it doesn't support
  workspace creation, renaming or deletion yet.

### Changes

- **`meshive ssh` and `meshive storage-connect` no longer print a browser terminal link.** The browser terminal now
  gets its login from the console, so the link can't connect on its own. Open it from the console with **Connect →
  Open Web Terminal**. Both commands still print the ssh command and the one-time password. `SshAccess.web_url` is
  still there, but it no longer connects by itself.

## v1.5.0

A task can now keep only some of the files it writes to `/outputs`, as the console's submit form does: the rest are
not uploaded and don't become part of the task's output asset. Code written for 1.0 to 1.4 keeps working.

### What's new

- **Output filter for tasks.** `submit_task(..., output_include=["*.safetensors", "samples/*.png"])` and
  `meshive task-submit ... --output-include '*.safetensors' --output-include 'samples/*.png'` upload only the files
  in `/outputs` that match. Patterns are relative to `/outputs` and case-sensitive: `*.png` matches at any depth and
  `samples/*.png` only from `/outputs` (a slash anchors a pattern; a trailing one doesn't). A trailing slash takes
  whole folders: `checkpoints/` matches every folder named `checkpoints`, at any depth, with everything in it.
  Leaving it out uploads every file, as before. `estimate_task` takes the same argument, and the server explains a
  pattern it can't use. Files left out still use the `/outputs` disk while the task runs and are discarded when it
  ends. If no file matches, the task still succeeds and creates no output asset.
- **See a task's filter.** `Task.output_include` lists its patterns (`None` = every file), and `meshive task` prints
  them as `output filter:`. A server that predates the filter accepts the task and uploads every file;
  `submit_task` then issues a `RuntimeWarning` that names the task (it is submitted either way), and
  `meshive task-submit` prints a warning.

## v1.4.0

Pods made from templates without an output folder (for example NIM or vLLM) can now save files from your own folders,
and a template's output folder can be moved when you create a pod. Code written for 1.0 to 1.3 keeps working.

### What's new

- **Folders on any pod with storage.** `create_pod(..., watched_folders=[...])` and `meshive pod-create --watch PATH`
  work on templates that don't declare an output folder, as long as the pod has storage to hold the folders (a
  volume, or local storage). `set_watched_folders` / `meshive pod-watch --add` add them to a running pod without a
  restart.
- **Move the template's output folder.** `watched_template_folders={"/workspace/output": {"path": "/workspace/results"}}`
  or `meshive pod-create --watch-move /workspace/output=/workspace/results` puts the template's output folder
  somewhere else. `$MESHIVE_OUTPUT_DIR` and the folder's storage follow. Only output folders move; a running pod's
  template folders can't be moved (turn one off and add a folder of yours instead).
- **Turn on folder saving for an older pod.** Pods made before this release on such templates have no uploader:
  `get_watched_folders` reports `editable_reason == "no_sidecar"`, and `WatchedFolders.can_enable_saving` is true
  when the pod has storage for folders. `update_pod(..., enable_folder_saving=True)` or
  `meshive pod-update --enable-folder-saving` adds it (a running pod restarts once). A pod that already has the
  uploader, or has no storage for folders, is refused before anything restarts. `meshive pod-watch --add` on such
  a pod says which of the two to do first.

## v1.3.0

Quick Deploy model sets that are gated on Hugging Face can now be deployed from the SDK and CLI, with your own
Hugging Face token, as in the console's Quick Deploy panel. Code written for 1.0 to 1.2 keeps working.

### What's new

- **Gated model sets.** Some model sets (for example FLUX 3 Image Klein) come from Hugging Face repos that ask you to
  accept a license first. Their files download with your own workspace token: accept the license on the model page
  with your Hugging Face account, then pass that account's token to `create_pod(..., hf_token_id=...)` or
  `meshive pod-create ... --hf-token ID` on the set's Quick Deploy template. `list_hf_tokens` /
  `meshive hf-tokens WORKSPACE` list the token IDs; tokens are added in the console.
- **`list_model_sets` shows which sets are gated.** `ModelSet.hf_token_required` is true for them,
  `ModelSet.gated_sources` lists each repo with the page where you accept its license (`mode` is `"auto"` when
  accepting is enough, `"manual"` when the repo owner approves each account), and `ModelSetItem.hf_gated` marks the
  gated files. `meshive model-sets` prints where to accept the license.

### Changes

- A create with `hf_token_id` waits for the server to link the set's files, like `model_set`, and isn't resent after
  a timeout.
- Refusals name what to fix: `Hugging Face token required` (no token), `License not accepted` or
  `Access not approved` (the token's account hasn't accepted the license or isn't approved yet),
  `Hugging Face token rejected` (the token is invalid or expired). A gated set passed as `model_set` on another
  template is refused with `Model Set Needs a Token`. The CLI prints the next step for each.

## v1.2.0

Pods and storage can now be changed after they are created, storage can be opened over SSH, and pods can start with
a model set, all as in the web console. Code written for 1.0 and 1.1 keeps working.

### What's new

- **Edit pods.** `update_pod(pod_name, workspace, ...)` and `meshive pod-update WORKSPACE POD` change a pod's
  name, template, GPU, vCPU and RAM, CPU line, rental type, environment variables, ports, command and storage, like
  the console's edit screen. Only what you pass changes. `estimate_pod_update` (`--estimate`) lists the changes, the
  new hourly price and whether the running pod restarts; a rename alone applies without a restart. If the pod's
  machine can't fit the change, the update is refused until you allow a move with `allow_node_migration`
  (`--allow-node-migration`), plus `allow_data_loss` (`--allow-data-loss`) when the pod has unpreserved files. A
  change that removes watched folders needs `drop_watched_folders` (`--drop-watched-folder`). The CLI says what to
  rerun with.
- **Edit storage.** `update_storage(pv_name, workspace, ...)` and `meshive storage-update WORKSPACE STORAGE` rename a
  storage (a name another volume in the workspace uses is refused, as in the console), grow it (`size_gb`,
  `--size`; storage can't shrink) and turn its usage warning on or off
  (`--usage-warning [PERCENT]`, `--no-usage-warning`). `estimate_storage_update` shows the new price first.
- **SSH into storage.** `connect_storage(pv_name, workspace)` and `meshive storage-connect WORKSPACE STORAGE` open a
  storage for SSH and SFTP, like the console's Connect button: they wait until it is ready and return a one-time SSH
  command and password. Encrypted storage is unlocked for this and locks again automatically after a while.
  `get_storage_connection` (`--no-wait`) only reads the status.
- **Model sets.** `list_model_sets(workspace, template_id)` and `meshive model-sets WORKSPACE --template ID`
  list the model sets a template can start with: their files, size, minimum VRAM, licenses and workflows. Pass a
  set's slug to `create_pod(model_set=...)` or `meshive pod-create --model-set SLUG`, and the estimate shows it. The
  server fetches the set's files before it answers, which can take minutes, so this create waits up to 15 minutes
  and is not resent automatically after a timeout (the pod may still be created; check before trying again).
- **Watched folders and input assets as on the console's create screen.** `create_pod` and `estimate_pod` take
  `watched_template_folders` to turn off the template's own watched folders or change their patterns from the start
  (`{"/outputs": {"enabled": False}}`; `meshive pod-create --watch-off PATH`). A folder in `watched_folders` can be
  added turned off with `"enabled": False`, and an input asset with `paths` takes `strip_prefix`: `""` keeps the
  folder structure of the chosen files, like the console's Keep structure.

### Changes

- An `input_assets` item with a key the SDK doesn't know, such as `include_paths` instead of `paths`, now raises
  `ValueError` instead of being ignored, which attached the whole asset.
- A pod created from a template that declares no output folders now keeps the default `/outputs` rule it was created
  with, as console-created pods do, so a later change to the template doesn't change it when the pod is edited.
- Changing a pod's template with `update_pod(template_id=...)` starts it from the new template's variables, ports and
  command; the estimate's `changes` now lists what you added that doesn't carry over.
- In `input_assets`, a `paths` entry that matches no file of the asset is now refused instead of skipped while the
  other entries are attached, and a Korean or other accented name typed in a different Unicode form (NFC or NFD)
  than the stored file name now attaches that file instead of leaving it out.
- Reading a pod now returns `***` for secret variables, as reading a task already did. Keys with write scope still
  get the logins shown on Connect, such as `ACCESS_PASSWORD`, so `meshive pod --show-secrets` needs one; with a
  read-only key the CLI says so.
- Pods and storage on a machine whose host has an open maintenance window aren't billed until the window ends. For
  such a pod, `is_maintenance` is `True`, `billing_active` is `False` and `price_per_hour` is `0`, and the workspace
  price leaves it out. `meshive pod` and `meshive storage` now say "host maintenance: not billed while the window is
  open" instead of "under maintenance".

## v1.1.0

Pods can now get local storage of their own, CPU pods can choose their CPU line, and a pod that fails to come up
tells you why as soon as it happens. Creating and starting pods now follows the same rules as the web console. Code
written for 1.0 keeps working.

### What's new

- **Local storage with a pod.** You can now create local storage on a pod's machine together with the pod:
  `create_pod(local_volumes=[{"name": "scratch", "mount_path": "/scratch", "size_gb": 50}])`, or
  `meshive pod-create --local-volume scratch:/scratch:50` (add `:encrypted` to encrypt it). The estimate includes
  its price. Not available for spot pods.
- **CPU lines.** `list_cpus()` and `meshive cpus` list the CPU lines you can rent, with prices per vCPU and per GiB
  of RAM. Pass one to `create_pod(cpu_line=...)` or `pod-create --cpu-line` to choose where a CPU pod runs; without
  it, the cheapest line that fits is used.
- **Starts that wait for room.** `start_pod` and `meshive pod-start --placement` now take `wait_same_node` and
  `wait_any_node`: the pod waits until a machine has room, then starts. `wait_any_node` needs the same data-loss
  consent as `any_node`.
- **Failed creations reported right away.** Pass `transaction_id=created.transaction_id` to `wait_for_new_pod` and a
  creation that fails ends the wait at once with the reason, such as an image that can't be pulled, instead of
  running into the timeout. `meshive pod-create --wait` does this for you.
- **Template ports can be changed.** `create_pod(template_ports=[{"port": 8080, "name": "ide"}])` or
  `meshive pod-create --template-port 8080:ide` renames a port the template opens; `new_port` (`8080::8443`) gives it
  another number and `external` (`8080:::internal`) exposes or hides it, as on the console's deploy screen. Template
  ports can't be removed. `estimate_pod` takes the same argument.
- **Storage usage warnings.** `create_storage(usage_warning=True, usage_warning_threshold=0.8)` or
  `meshive storage-create --usage-warning 80` emails you when the storage is more than 80% full (90% if you leave
  out the threshold), like the console's usage warning.
- **One operation by ID.** `get_transaction(transaction_id, workspace)` and `meshive transaction WORKSPACE ID`
  show a pod operation's status, steps and failure reason, even after it has dropped out of `transactions`.

### Changed

- **Pod creation follows the console's rules.** vCPU and RAM must be values the console offers, a port the
  template already opens or a port listed twice is refused, required environment variables of the template need a
  value, and a command can be at most 4096 characters. The error says what is allowed. CPU pods now default to
  8 vCPU and 32 GiB of RAM (or the nearest the line offers), as in the console, instead of 2 vCPU and 4 GiB.
- **Storage is at least 10 GiB**, as in the console. A smaller size is refused with an error.
- **Starting without a placement picks what the console would.** `start_pod` without `placement` and
  `meshive pod-start` without `--placement` used to mean `same_node`. Now the server chooses: `same_node`, or
  `wait_same_node` when the pod's machine has no room right now; `any_node` or `wait_any_node` when that machine can
  no longer run the pod's configuration. The result's `placement` and the CLI output say which one was used. A choice
  that moves the pod still needs data-loss consent: without it the start is refused, and the CLI tells you which
  `--placement` to rerun with. Pass `placement="same_node"` (`--placement same_node`) to keep the old behavior.
- **Local storage is created only together with a pod.** Creating local (`hostPath`) storage on its own is refused,
  and a new pod's `volumes` can attach existing network storage only. Use network storage, or `local_volumes`.
- The SDK and CLI no longer check placements, storage types, disk types or the GPU count themselves. The server
  decides, so new values work without upgrading.

### Deprecated

These are still accepted but ignored by the server. They warn with a `DeprecationWarning` (the CLI prints a note)
and will be removed in 2.0.

- `region` on `create_pod`, `estimate_pod`, `create_storage` and `estimate_storage`, and `--region` on `pod-create`
  and `storage-create`. Pods and storage are placed without a region.
- `disk_type` on `create_storage` and `estimate_storage`, and `--disk` on `storage-create`. Storage is always NVMe.

## v1.0.0

The first stable release of the Meshive Python SDK and the `meshive` command. Everything you can do in the
Meshive console can be scripted: find GPUs, launch and manage pods, run serverless tasks, serve models and move
files in and out of Asset Hub. From here on the package follows semantic versioning, so upgrades within 1.x
don't break your code.

If you used a pre-1.0 release, change your pin to `meshive>=1,<2` and reinstall. No code changes are needed.

**Pre-1.0 releases on PyPI.** 0.1.4 stays available. 0.0.1 to 0.1.0 were removed on October 13, 2026; 0.1.1 is removed
on November 12, 2026, and 0.1.2 and 0.1.3 on January 11, 2027. Environments that already have one installed keep
working, but a fresh install pinned to a removed version fails; change the pin to `meshive>=1,<2`.

### What's included

- **Account and workspaces:** your account, workspaces and members, API keys, credit balance and history, and
  daily spending per workspace.
- **GPUs and templates:** GPUs you can rent right now with hourly prices, and the templates to start from.
- **Pods:** estimate, create, start, stop, restart and delete. Wait for a pod to come up, see its URLs and login,
  watch its metrics and logs, open a one-time SSH session, and see why it is still creating. A pod that fails to
  start says why.
- **Storage:** create and delete volumes, with the price before you commit.
- **Serving:** check whether a Hugging Face model can be served, register it, deploy it behind an API, and scale,
  pause or delete the deployment.
- **Serverless tasks:** run a script on a GPU or CPU, follow its logs and download its outputs.
- **Asset Hub:** list and inspect assets, link models and datasets from Hugging Face, CivitAI or a URL, download
  files, attach assets to pods, and upload new files from a pod's watched folders.
- **Hosting:** your machines, their live metrics, and your earnings.

### Built in

- **Asks before spending.** CLI commands that cost money or delete something show the price or a summary and wait
  for your confirmation. `--estimate` shows the price only; `--yes` skips the question in scripts.
- **Price caps.** `max_price_per_hour` / `--max-price` refuses a pod that would cost more than you set.
- **Safe retries.** Rate limits and network errors are retried automatically, and every write carries an
  idempotency key, so a retried request is never applied twice.
- **Amounts as the console shows them.** `format_hourly` and `format_usd` round prices the same way the console
  does, and sizes use the console's units (GiB, MiB; GPU memory in GB).
- **Scripting output.** `-o json` prints the full response and `-o name` prints only IDs.
- **Typed.** Sync (`Meshive`) and async (`AsyncMeshive`) clients with the same methods, typed models and a
  specific exception for each kind of error.

### Deprecated

- `Asset.versions`, `Asset.latest_version` and `Asset.version_count` warn with a `DeprecationWarning` and will be
  removed in 2.0. Assets no longer have versions; use `Asset.size_bytes`, `file_count`, `upload_status` and
  `files`.

## v1.0.0rc2

Second release candidate for 1.0.0. Requires httpx below 1.0. Same code as 1.0.0.

## v1.0.0rc1

Release candidate for 1.0.0, published to check the release before the final version. Same code as 1.0.0.
