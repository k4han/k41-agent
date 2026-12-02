"""Validated permission rules and approval responses."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PermissionRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(default="*", min_length=1)
    resource: str = Field(default="*", min_length=1)
    effect: Literal["allow", "ask", "deny"]


PermissionDecision = Literal["allow_once", "allow_thread", "allow_command_family", "allow_tool", "deny"]
EXACT_PERMISSION_DECISIONS = frozenset({"allow_once", "allow_thread", "deny"})
REUSABLE_PERMISSION_DECISIONS = frozenset({"allow_command_family", "allow_tool"})


def reusable_option(request: dict) -> dict[str, str] | None:
    option = request.get("reusable_option")
    if (isinstance(option, dict) and isinstance(option.get("id"), str)
            and option["id"] in REUSABLE_PERMISSION_DECISIONS and isinstance(option.get("label"), str)):
        return {"id": option["id"], "label": option["label"]}
    return None


def offered_decision(request: dict, decision: PermissionDecision) -> bool:
    option = reusable_option(request)
    return decision in EXACT_PERMISSION_DECISIONS or (option is not None and option["id"] == decision)


class PermissionResume(BaseModel):
    action: Literal["permission"]
    request_id: str
    decision: PermissionDecision


class AcpPermissionResume(BaseModel):
    """Answer to an ACP agent's request using its provider-specific option ID."""

    action: Literal["acp_permission"]
    request_id: str
    option_id: str
