"""References to values saved in a workspace, for the value of an environment variable.

A Pod, task or custom template env value can point at a saved value instead of holding it:

    {{secret:NAME}}     a workspace secret, saved under Settings > Keys > Secrets in the console
    {{hf_token:ID}}     a saved Hugging Face token (its id from Meshive.list_hf_tokens)

The value is filled in when the workload starts; it is never returned by the API. Only a whole value is a reference
(surrounding whitespace is ignored): a reference inside a longer string is plain text. A value that looks like a
reference but is malformed (wrong kind, bad name or id) is refused by the server rather than passed through.

Saving and replacing a secret's value happen in the console only; the API lists, inspects and deletes them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["SecretRef", "parse_secret_ref", "is_secret_ref", "secret_ref", "hf_token_ref"]

KIND_SECRET = "secret"
KIND_HF_TOKEN = "hf_token"

_SECRET_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_SECRET_REF = re.compile(r"^\{\{\s*secret\s*:\s*([A-Za-z_][A-Za-z0-9_]{0,127})\s*\}\}$")
_HF_TOKEN_REF = re.compile(r"^\{\{\s*hf_token\s*:\s*([1-9][0-9]{0,9})\s*\}\}$")


@dataclass(frozen=True)
class SecretRef:
    """A parsed reference: `kind` is "secret" or "hf_token", `key` the secret name or the token id as text."""

    kind: str
    key: str

    @property
    def canonical(self) -> str:
        """The reference without spaces, e.g. "{{secret:WANDB_API_KEY}}"."""
        return "{{" + self.kind + ":" + self.key + "}}"

    @property
    def hf_token_id(self) -> int | None:
        return int(self.key) if self.kind == KIND_HF_TOKEN else None


def parse_secret_ref(value: object) -> SecretRef | None:
    """The reference a value holds, or None for any other value (plain text or a malformed reference)."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    matched = _SECRET_REF.match(text)
    if matched:
        return SecretRef(KIND_SECRET, matched.group(1))
    matched = _HF_TOKEN_REF.match(text)
    if matched:
        return SecretRef(KIND_HF_TOKEN, matched.group(1))
    return None


def is_secret_ref(value: object) -> bool:
    """Whether a value is a reference to a saved value (so showing it reveals a name, not a secret)."""
    return parse_secret_ref(value) is not None


def secret_ref(name: str) -> str:
    """The env value that points at a workspace secret: secret_ref("WANDB_API_KEY") -> "{{secret:WANDB_API_KEY}}".
    A name is letters, digits and underscores, starts with a letter or underscore, and is up to 128 characters."""
    if not isinstance(name, str) or not _SECRET_NAME.match(name):
        raise ValueError("a secret name is letters, digits and underscores, starts with a letter or underscore, "
                         "and is up to 128 characters")
    return "{{" + KIND_SECRET + ":" + name + "}}"


def hf_token_ref(token_id: int) -> str:
    """The env value that points at a saved Hugging Face token: hf_token_ref(12) -> "{{hf_token:12}}"."""
    if isinstance(token_id, bool) or not isinstance(token_id, int) or not 0 < token_id < 10 ** 10:
        raise ValueError("token_id must be a saved Hugging Face token id (a positive integer)")
    return "{{" + KIND_HF_TOKEN + ":" + str(token_id) + "}}"
