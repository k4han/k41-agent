"""Identify the operations eligible for reusable conversation approvals."""

from dataclasses import dataclass
import re
from typing import Literal


_GIT_FLAGS = {
    "status": frozenset({"--short", "--branch", "--porcelain"}),
    "diff": frozenset({"--stat", "--name-only", "--name-status", "--cached"}),
}
_SUPPORTED_SHELLS = frozenset({"bash", "sh", "dash", "zsh", "pwsh", "powershell", "cmd"})


@dataclass(frozen=True)
class ReusableGrant:
    decision: Literal["allow_command_family", "allow_tool"]
    subject: str
    binding: dict

    @property
    def label(self) -> str:
        kind = "command family" if self.decision == "allow_command_family" else "tool"
        return f"Allow the {self.subject} {kind} in this conversation"


def command_family(command: str, *, shell: str) -> str | None:
    """Recognize only literal Git commands with an approved set of flags."""
    shell_name = shell.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if not shell.startswith("acp:") and shell_name not in _SUPPORTED_SHELLS:
        return None
    words = re.split(r"[ \t]+", command.strip(" \t"))
    if words[0] != "git":
        return None
    prefix_length = 3 if words[1:2] == ["--no-pager"] else 2
    if len(words) < prefix_length:
        return None
    flags = _GIT_FLAGS.get(words[prefix_length - 1])
    if flags is None or not flags.issuperset(words[prefix_length:]):
        return None
    return " ".join(words[:prefix_length])
