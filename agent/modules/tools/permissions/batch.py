"""Authorize a whole tool batch before entering checkpointed execution."""

from types import SimpleNamespace

from pydantic import BaseModel

from agent.modules.tools.decorators import registered_descriptor
from agent.modules.tools.domain import ToolSource
from agent.modules.tools.permissions.authorization import authorize_tool
from agent.modules.tools.permissions.risk import RiskLevel


async def prepare_permissions(tools, calls, runtime):
    """Authorize non-coding tools supplied by a caller without a run catalog."""
    available = {tool.name: tool for tool in tools}
    planned = (
        (call, tool) for call in calls if (tool := available.get(call["name"])) is not None
        and getattr(tool, "coding_definition", None) is None
    )
    await authorize_calls(planned, runtime, describe=registered_descriptor)


async def authorize_calls(planned, runtime, *, describe):
    for call, tool in planned:
        descriptor = describe(tool)
        risk = descriptor.risk if descriptor else (tool.metadata or {}).get("permission_risk")
        prepare = descriptor.prepare_permissions if descriptor and descriptor.self_authorizing else None
        scoped = SimpleNamespace(context=runtime.context, state=runtime.state, config=runtime.config,
                                 tool_call_id=call["id"])
        arguments = dict(call.get("args") or {})
        if prepare is not None:
            schema = tool.tool_call_schema
            if isinstance(schema, type) and issubclass(schema, BaseModel):
                arguments = dict(schema.model_validate(arguments))
            await prepare(scoped, call["name"], arguments)
        else:
            grant_tool = descriptor.name if descriptor and descriptor.source == ToolSource.BUILTIN else None
            authorize_tool(scoped, call["name"], "*", risk=risk or RiskLevel.DANGEROUS,
                           grant_tool=grant_tool, arguments=arguments)
