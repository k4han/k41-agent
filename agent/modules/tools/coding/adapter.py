"""LangChain adapter preserving structured artifacts and error status."""

import os
from dataclasses import replace
from typing import Annotated, Any

from langchain_core.messages import ToolMessage
from langchain_core.tools import InjectedToolArg, StructuredTool
from langgraph.prebuilt import ToolRuntime
from pydantic import Field, create_model

from agent.modules.tools.coding.models import CodingError, CodingInvocation, InvocationContext, PermissionRule, ToolDefinition, ToolResult
from agent.modules.tools.coding.schemas import (EditInput, ExecInput, GlobInput, GrepInput, ListInput,
    ProcessInput, ProcessReadInput, ProcessWriteInput, ReadInput, WriteInput)
from agent.modules.tools.coding.service import get_coding_service
from agent.modules.tools.coding.storage import bounded_text
from agent.modules.tools.runtime.context import get_context_value, get_thread_id


SCHEMAS = {"bash": ExecInput, "read_process_output": ProcessReadInput,
           "write_process_input": ProcessWriteInput, "stop_process": ProcessInput,
           "read": ReadInput, "list_dir": ListInput, "edit": EditInput,
           "write": WriteInput, "glob": GlobInput, "grep": GrepInput}
DESCRIPTIONS = {
    "bash": "Run an isolated workspace shell command using the configured shell. Despite the tool name, Windows normally uses PowerShell: use the shell syntax reported in context, and do not assume POSIX commands such as head exist. Specify workdir explicitly; cwd and environment changes do not persist. Activated skills provide K41_SKILL_* environment variables and K41_WORKSPACE_ROOT. Long commands return process_id; observe with read_process_output. timeout_seconds kills the process tree; yield_time_ms only limits the initial wait. Use dedicated file tools for reading/searching/editing.",
    "read_process_output": "Observe a workspace process using its explicit byte cursor. Returns next cursor, state and exit code; no implicit output consumption.",
    "write_process_input": "Send exact stdin text to an owned workspace process. Include newline explicitly when required. Returns process state and new output.",
    "stop_process": "Stop an owned workspace process and its descendants; wait for bounded pipe cleanup.",
    "read": "Read a bounded UTF-8 text page with line numbers, next_offset and content version, or view a supported image. When a tool result is shortened, read its returned output path in pages. Use byte_offset=0 and next_byte_offset to read long lines without loss.",
    "list_dir": "List a bounded page of workspace directory entries with next_offset.",
    "edit": "Replace exact text in an existing file. Read the file first. Copy old_string from the file without line-number prefixes; preserve whitespace and include enough context for a unique match. Set replace_all=True only to replace every exact occurrence. Empty matches and unchanged replacements are rejected. Returns change counts and a new version; diffs are displayed in the UI.",
    "write": "Create or rewrite a text file, optionally append. Read existing files before rewriting them. Existing BOM, newline style and mode are preserved.",
    "glob": "Find workspace paths by glob pattern, including brace alternatives. Results are bounded; ignored directories and external symlinks are excluded.",
    "grep": "Search file contents using regex or fixed_strings. Invalid regex is an error. Returns bounded file/line matches and search-engine metadata.",
}
TARGET_NOTE = (
    "target: ID of an auxiliary machine created in this conversation; omit for the main workspace. "
    "Auxiliary machines run Linux with a POSIX shell, paths are relative to that machine's root, and their files "
    "are temporary until copied back with copy_files. Processes and retained output paths live on the machine "
    "that produced them: pass the same target to read them."
)
TARGET_DESCRIPTION = "ID of an auxiliary machine created in this conversation. Omit for the main workspace."


def invocation_context(runtime: Any, *, skill_overrides=None) -> InvocationContext:
    from agent.modules.tools.builtin.workspace import get_workspace
    from agent.modules.agents import get_catalog_service
    from agent.shared.config.service import get_config_service

    from agent.modules.tools.permissions.modes import resolve_mode

    raw = getattr(runtime, "context", None)
    workspace = get_workspace(runtime)
    agent_name = get_context_value(raw, "agent_name", "default")
    agent = get_catalog_service().get_agent(agent_name)
    rules = get_config_service().get("tools.permissions", []) or []
    if agent is not None and getattr(agent, "tool_permissions", None) is not None:
        rules = agent.tool_permissions
    configurable = (getattr(runtime, "config", None) or {}).get("configurable", {})
    root = os.path.realpath(workspace.locator) if workspace.backend == "local" else str(workspace.metadata.get("root") or "")
    from agent.modules.skills import get_skill_packages
    packages = get_skill_packages()
    state = getattr(runtime, "state", None) or {}
    active = [item for item in state.get("active_skills", {}).values()
              if packages.authorize_active(item, workspace=workspace, agent_name=agent_name,
                                           allowed_names=get_context_value(raw, "allowed_skill_names", None),
                                           overrides=skill_overrides)]
    skill_roots = tuple(item["skill_root"] for item in active)
    skill_environment = tuple((item["environment_variable"], item["skill_root"]) for item in active if item.get("environment_variable"))
    if len(active) == 1:
        skill_environment += (("K41_SKILL_ROOT", active[0]["skill_root"]),)
    return InvocationContext(agent_name=agent_name, workspace=root,
        backend=workspace.backend, locator=workspace.locator,
        thread_id=get_thread_id(getattr(runtime, "config", None)) or "",
        message_id=str(configurable.get("coding_message_id", "")),
        tool_call_id=str(getattr(runtime, "tool_call_id", "") or ""),
        approval_supported=bool(get_context_value(raw, "approval_supported", configurable.get("approval_supported", False))),
        permission_mode=resolve_mode(get_context_value(raw, "permission_mode", None), agent, get_config_service()),
        permission_rules=tuple(PermissionRule.model_validate(rule) for rule in rules),
        skill_roots=skill_roots, skill_environment=skill_environment,
        skill_cache_root=str(packages.cache_root) if workspace.backend == "local" else "")


def apply_target(context: InvocationContext, target: Any) -> InvocationContext:
    """Point an invocation at an auxiliary machine, outside project and skill state."""
    if not target.auxiliary:
        return context
    return replace(context, backend=target.backend, locator=target.locator, workspace=target.root,
                   auxiliary=True, skill_roots=(), skill_environment=(), skill_cache_root="",
                   project_id=None, project_workspace_id=None, runtime_generation=None)


async def _runtime_skill_overrides(runtime: Any):
    if not (getattr(runtime, "state", None) or {}).get("active_skills"):
        return {}
    from agent.modules.projects.skill_overrides import resolve_skill_overrides
    from agent.modules.tools.builtin.workspace import get_workspace

    _, overrides = await resolve_skill_overrides(get_workspace(runtime), thread_id=get_thread_id(runtime.config))
    return overrides


async def resolve_invocation_context(runtime: Any, *, skill_overrides=None) -> InvocationContext:
    if skill_overrides is None:
        skill_overrides = await _runtime_skill_overrides(runtime)
    if not skill_overrides:
        return invocation_context(runtime)
    return invocation_context(runtime, skill_overrides=skill_overrides)


async def targeted_context(runtime: Any, target: str | None, *, skill_overrides=None) -> InvocationContext:
    context = await resolve_invocation_context(runtime, skill_overrides=skill_overrides)
    if not target:
        return context
    from agent.modules.tools.result import ToolError
    from agent.modules.tools.runtime.targets import resolve_target
    try:
        resolved = await resolve_target(runtime, target)
    except ToolError as exc:
        raise CodingError("permission_denied", exc.message) from None
    return apply_target(context, resolved)


def targeted_schema(name: str):
    base = SCHEMAS[name]
    return create_model(f"Targeted{base.__name__}", __base__=base,
                        target=(str | None, Field(default=None, description=TARGET_DESCRIPTION)))


def _target_hints(name: str, result: ToolResult, target: str | None) -> ToolResult:
    """Remind the model which machine owns processes and outputs."""
    if target:
        result.data["target"] = target
        if result.status == "running" and result.data.get("process_id") and isinstance(result.content, str):
            result.content += f"\n[target] The process runs on {target}; pass target={target} to observe or stop it."
        elif result.output_paths and isinstance(result.content, str):
            result.content += f"\n[target] Output paths are on {target}; pass target={target} to read them."
    elif (name in {"read_process_output", "write_process_input", "stop_process"} and result.error is not None
          and result.error.code == "not_found" and isinstance(result.content, str)):
        result.content += "\nIf the process was started on an auxiliary machine, pass its target."
    return result


class CodingStructuredTool(StructuredTool):
    """Validate model input independently of graph-injected runtime values."""

    def _parse_input(self, tool_input, tool_call_id):
        if isinstance(tool_input, dict):
            payload = dict(tool_input)
            injected = {key: payload.pop(key) for key in self._injected_args_keys if key in payload}
            parsed = super()._parse_input(payload, tool_call_id)
            return {**parsed, **injected}
        return super()._parse_input(tool_input, tool_call_id)


def coding_message_for_model(message: ToolMessage) -> ToolMessage:
    """Keep coding UI artifacts outside model messages."""
    name = message.name
    if name not in SCHEMAS:
        return message
    artifact = message.artifact
    content = message.content
    if not isinstance(artifact, dict):
        return message
    if not {"status", "data", "output_refs", "capture_truncated", "output_truncated"}.issubset(artifact):
        return message
    try:
        result = ToolResult.model_validate({**artifact, "content": content})
    except ValueError:
        return message
    content = result.model_content(name)
    if isinstance(content, str):
        content, _ = bounded_text(content)
    return message.model_copy(update={"content": content, "artifact": None})


async def prepare_tool_batch(tools, calls, runtime, *, dispatched=None) -> ToolResult | None:
    """Translate graph calls into coding invocations without exposing storage."""
    from types import SimpleNamespace

    by_name = {tool.name: tool for tool in tools}
    dispatched = dispatched or {}
    planned = [(call, dispatched.get(call.get("id"), by_name.get(call["name"]))) for call in calls]
    if not any(getattr(tool, "coding_definition", None) for _, tool in planned):
        return None
    service = get_coding_service()
    invocations = []
    try:
        state = getattr(runtime, "state", None) or {}
        from agent.modules.tools.builtin.workspace import get_workspace
        overrides = await _runtime_skill_overrides(runtime)
        if state.get("active_skills") and get_workspace(runtime).backend != "local":
            from agent.modules.skills import get_skill_packages
            from agent.modules.tools.runtime.context import ToolContext
            packages = get_skill_packages()
            tool_context = ToolContext.from_runtime(runtime)
            active = dict(state["active_skills"])
            for key, entry in active.items():
                if packages.authorize_active(entry, workspace=tool_context.workspace_or_dir, agent_name=tool_context.agent_name,
                                             allowed_names=get_context_value(getattr(runtime, "context", None), "allowed_skill_names", None),
                                             overrides=overrides):
                    active[key] = await packages.restore(entry, workspace=tool_context.workspace_or_dir,
                                                         thread_id=tool_context.thread_id or "")
            state["active_skills"] = active
        for call, tool in planned:
            definition = getattr(tool, "coding_definition", None)
            if definition is not None:
                args = dict(call["args"] or {})
                target = args.pop("target", None) if getattr(tool, "coding_targeted", False) else None
                context = await targeted_context(SimpleNamespace(
                    context=runtime.context, state=runtime.state,
                    config=runtime.config, tool_call_id=call["id"],
                ), target, skill_overrides=overrides)
                invocations.append(CodingInvocation(definition, args, context))
    except (CodingError, ValueError, OSError) as exc:
        result = service.failure(exc)
        result.data["batch_stopped_before_execution"] = True
        result.content = f"[error] Batch stopped before execution: {exc}"
        return result
    except Exception as exc:
        import asyncio

        from langgraph.errors import GraphInterrupt

        if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, GraphInterrupt)):
            raise
        result = service.failure(exc)
        result.data["batch_stopped_before_execution"] = True
        result.content = f"[error] Batch stopped before execution: {exc}"
        return result
    return await service.prepare_batch(invocations)


def make_coding_tool(name: str, *, retained_only: bool = False, targeted: bool = False) -> StructuredTool:
    async def execute(params: Any, context: InvocationContext, service: Any) -> ToolResult:
        if retained_only:
            import posixpath
            from agent.modules.tools.coding.models import CodingError
            path = posixpath.normpath(params.path.replace("\\", "/"))
            if not path.startswith(".k41-agent/outputs/"):
                raise CodingError("permission_denied", "This read tool can only read retained tool output.")
        return await service.execute(name, params.model_dump(), context)

    description = DESCRIPTIONS[name] if not retained_only else "Read retained tool output under .k41-agent/outputs/ only. Use offset/limit or byte_offset and next_byte_offset for long lines."
    # Journals and fingerprints keep the base schema; target only selects the machine.
    definition = ToolDefinition(name, description, SCHEMAS[name], execute)
    if targeted:
        description = f"{description} {TARGET_NOTE}"

    async def invoke(runtime: Annotated[ToolRuntime[Any, Any], InjectedToolArg], **kwargs: Any) -> Any:
        service = get_coding_service()
        target = kwargs.pop("target", None) if targeted else None
        try:
            context = await targeted_context(runtime, target)
            result = await service.invoke(definition, kwargs, context)
        except (ValueError, OSError) as exc:
            result = service.failure(exc)
        except Exception as exc:
            from agent.modules.tools.coding.models import CodingError
            if not isinstance(exc, CodingError):
                raise
            result = service.failure(exc)
        if targeted:
            result = _target_hints(name, result, target)
        call_id = getattr(runtime, "tool_call_id", None)
        if call_id:
            return ToolMessage(content=result.content, artifact=result.model_dump(exclude={"content"}),
                               name=name, tool_call_id=call_id,
                               status="error" if result.status in {"error", "partial_failure"} else "success")
        return result.content

    tool = CodingStructuredTool.from_function(name=name, description=description, coroutine=invoke,
                                       args_schema=targeted_schema(name) if targeted else SCHEMAS[name],
                                       infer_schema=False)
    from agent.modules.tools.permissions.risk import RiskLevel
    tool.metadata = {**(tool.metadata or {}), "permission_self_authorizing": True,
                     "parallel_safe": name in {"read", "list_dir", "glob", "grep"},
                     "permission_may_interrupt": False,
                     "permission_risk": RiskLevel.MUTATING if name in {"bash", "edit", "write", "stop_process", "write_process_input"} else RiskLevel.SAFE}
    object.__setattr__(tool, "coding_definition", definition)
    object.__setattr__(tool, "coding_targeted", targeted)
    return tool
