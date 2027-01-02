"""Meshive SDK exception hierarchy.

Server error format: {"detail": {"title": ..., "message": ...}}.
HTTP status codes are mapped to exceptions in _client._raise_for_status.
"""
from __future__ import annotations


class MeshiveError(Exception):
    """Base class of every Meshive SDK exception."""


class MeshiveNotice(UserWarning):
    """Shown with `warnings` when a call worked but something in it should be changed, such as a workspace called by the
    name it had before it got a number. The call's result is returned as usual."""


class ConfigurationError(MeshiveError):
    """Client configuration problem such as a missing API key (raised before any request is sent)."""


class WaitTimeoutError(MeshiveError, TimeoutError):
    """A wait_for_* call did not reach the target state within the time limit. The message names the last state
    read; `last` holds what was read last when the wait has it (wait_for_port_lock: the PodEndpoint), else None.

    It is also a built-in TimeoutError, so both `except MeshiveError` and `except TimeoutError`
    catch it.
    """

    def __init__(self, *args: object, last: object = None) -> None:
        super().__init__(*args)
        self.last = last


class PodCreationFailedError(MeshiveError):
    """Creating the pod failed: wait_for_pod saw the pod end because of it, or wait_for_new_pod(transaction_id=...)
    saw the creation transaction fail or get cancelled. `reason` is the server's explanation."""

    def __init__(self, pod_name: str, reason: str):
        super().__init__(f"Pod {pod_name} failed to start and was cleaned up: {reason}")
        self.pod_name = pod_name
        self.reason = reason


class StorageConnectionError(MeshiveError):
    """connect_storage: the server reported phase "error" — the storage's access pod could not be prepared.
    `connection` is the StorageConnection as last read."""

    def __init__(self, pv_name: str, connection: object = None):
        why = getattr(connection, "message", None) or "Try connecting again in a moment."
        super().__init__(f"Storage {pv_name} could not be opened for SSH access (phase: error). {why}")
        self.pv_name = pv_name
        self.connection = connection


class MeshiveAPIError(MeshiveError):
    """The server returned a 4xx/5xx.

    status_code: HTTP status code
    title/message: the server's detail.title / detail.message (if present)
    raw: the whole parsed response body (dict | str | None)
    """

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        title: str | None = None,
        raw: object = None,
    ) -> None:
        self.status_code = status_code
        self.title = title
        self.message = message
        self.raw = raw
        prefix = f"[{status_code}]"
        if title:
            prefix += f" {title}"
        super().__init__(f"{prefix}: {message}")


class AuthenticationError(MeshiveAPIError):
    """401 — API key missing, invalid or expired, or the account is inactive."""


class PermissionDeniedError(MeshiveAPIError):
    """403 — the key lacks the required scope."""


class NotFoundError(MeshiveAPIError):
    """404 — resource (pod, user, ...) not found."""


class AutoStopUnavailableError(NotFoundError):
    """Auto-stop can't be turned on here: the platform has it turned off right now (`reason` "disabled", the
    server's 404), or the server predates it (`reason` "unsupported"). Nothing was created or changed. For create_pod
    and estimate_pod the SDK finds an older server before anything is sent, because such a server would create the pod
    without auto-stop. While auto-stop is turned off, turning it off for a pod and reading it still work."""

    def __init__(self, message: str, *, reason: str, title: str | None = "Auto-stop Unavailable",
                 raw: object = None) -> None:
        self.reason = reason
        super().__init__(404, message, title=title, raw=raw)


class InsufficientCreditError(MeshiveAPIError):
    """402 — the workspace's billing account doesn't have enough credit (when creating/starting pods, storage, tasks)."""


class SpendingLimitError(InsufficientCreditError):
    """402 with code `spending_limit_reached` — a monthly spending limit with "stop at limit" on has been reached, so
    a new pod, task or serving is refused (starting, restarting and resuming too). It is an InsufficientCreditError,
    so `except InsufficientCreditError` still catches it; check for this class first to tell the two apart.
    `scope` is "workspace" (the space's own limit) or "account" (the billing user's account limit). Raise the limit
    (set_spending_limit, `meshive limits set`, or the console) or wait for the month to reset (UTC, first of the
    month); adding credit does not help."""

    def __init__(self, status_code: int, message: str, *, title: str | None = None, raw: object = None,
                 scope: str | None = None) -> None:
        self.scope = scope
        super().__init__(status_code, message, title=title, raw=raw)


class ConflictError(MeshiveAPIError):
    """409 — conflicts with the current state: no capacity (No Capacity), duplicate name (Name Taken), price over the cap (Price Exceeds Cap),
    storage in use (Storage In Use), a request with the same Idempotency-Key still in progress (Request In Progress), etc.
    Tell them apart by `title`; `raw["detail"]` carries extra info such as availability/pricePerHourUsd."""


class EndpointLockUnavailableError(ConflictError):
    """A pod create, update or estimate asked for a locked port, and this server can't lock ports: the platform has
    locking turned off right now (`reason` "disabled", the server's 409), or the server predates port locks (`reason`
    "unsupported", found by the SDK before anything was sent). Nothing was created or changed, and the SDK never
    falls back to open ports by itself: pass lock_public_ports=False (or locked=False on a port) to go ahead with
    the ports open, or try again later."""

    def __init__(self, message: str, *, reason: str, title: str | None = "Endpoint Lock Unavailable",
                 raw: object = None) -> None:
        self.reason = reason
        super().__init__(409, message, title=title, raw=raw)


class PortNotLockedError(MeshiveError):
    """wait_for_new_pod(port_locks=...): the pod is up, but a port that was created to be locked is exposed without
    the lock, so anyone with its URL gets through. `pod` is the Pod as last read and `ports` the port numbers. Lock
    them with set_port_lock(pod_name, workspace, port, True), or delete the pod."""

    def __init__(self, pod: object, ports: list[int]):
        name = getattr(pod, "pod_name", "") or "?"
        listed = ", ".join(str(port) for port in ports)
        super().__init__(f"Pod {name} was created, but port {listed} is exposed without the lock that was asked for: "
                         "anyone with the URL gets through. Lock it with set_port_lock (`meshive port-lock`), or "
                         "delete the pod.")
        self.pod = pod
        self.pod_name = name
        self.ports = ports


class RateLimitError(MeshiveAPIError):
    """429 — per-user rate limit exceeded. Exposes retry_after (seconds) when present."""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        title: str | None = None,
        raw: object = None,
        retry_after: float | None = None,
    ) -> None:
        self.retry_after = retry_after
        super().__init__(status_code, message, title=title, raw=raw)
