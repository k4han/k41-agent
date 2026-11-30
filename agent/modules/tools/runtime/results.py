"""Validated results at the application boundary."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from agent.modules.tools.runtime.contracts import ResultContent


class ResultError(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ToolResult(ResultContent, BaseModel):
    status: Literal["success", "running", "error", "partial_failure"] = "success"
    data: dict[str, Any] = Field(default_factory=dict)
    content: str | list[dict[str, Any]] = ""
    display_content: str | None = None
    display_truncated: bool = False
    output_refs: list[str] = Field(default_factory=list)
    output_paths: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: ResultError | None = None
    capture_truncated: bool = False
    output_truncated: bool = False
