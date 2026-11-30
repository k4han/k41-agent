"""Validated permission rules and approval responses."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PermissionRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(default="*", min_length=1)
    resource: str = Field(default="*", min_length=1)
    effect: Literal["allow", "ask", "deny"]


class PermissionResume(BaseModel):
    action: Literal["permission"]
    request_id: str
    decision: Literal["allow_once", "allow_thread", "deny"]


class AcpPermissionResume(BaseModel):
    """Answer to an ACP agent's permission request.

    Deliberately separate from PermissionResume. Its consumer treats anything
    other than ``deny`` as approval, so ACP's free-form option ids must never be
    able to reach it.
    """

    action: Literal["acp_permission"]
    request_id: str
    option_id: str
