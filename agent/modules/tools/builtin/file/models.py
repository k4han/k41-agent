"""Validated contracts for coding tool invocations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from pydantic import BaseModel

from agent.modules.tools.permissions.models import AcpPermissionResume, PermissionResume, PermissionRule
from agent.modules.tools.runtime.contracts import CodingError, InvocationContext, ResultContent
from agent.modules.tools.runtime.results import ResultError, ToolResult


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_schema: type[BaseModel]
    execute: Callable[[BaseModel, InvocationContext, Any], Awaitable[ToolResult]]
    output_schema: type[ToolResult] = ToolResult
    render: Callable[[ToolResult], str | list[dict[str, Any]]] | None = None


@dataclass(frozen=True)
class CodingInvocation:
    """Validated operation boundary used when preparing a workflow batch."""

    definition: ToolDefinition
    args: dict[str, Any]
    context: InvocationContext


__all__ = [
    "AcpPermissionResume", "CodingError", "CodingInvocation", "InvocationContext", "PermissionResume",
    "PermissionRule", "ResultContent", "ResultError", "ToolDefinition", "ToolResult",
]
