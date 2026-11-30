"""Runtime utilities for tools."""

from agent.modules.tools.runtime.sandbox import build_safe_env

def __getattr__(name: str):
    if name == "get_tool_runtime":
        from agent.modules.tools.runtime.services import get_tool_runtime

        return get_tool_runtime
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["build_safe_env", "get_tool_runtime"]
