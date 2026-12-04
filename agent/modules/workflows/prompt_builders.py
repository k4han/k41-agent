"""Helpers for assembling LangGraph system prompts."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

from agent.modules.skills import get_skills_catalog_xml
from agent.modules.tools import build_tool_catalogs
from agent.modules.tools import is_browser_tool
from agent.modules.workspaces import build_workspace_context

_WORKSPACE_STORAGE_TOOL_NAMES = frozenset(
    {"list_dir", "read", "write", "edit", "glob", "grep", "generate_image", "bash"}
)
BROWSER_REPORTING_RULES = (
    "When reporting on a website, state only what its page shows to a user: the accessibility snapshot, "
    "visible text or a screenshot. Data from script elements, page source or configuration objects does "
    "not show that a feature or option is available; if you mention it, say it came from page source and "
    "is unconfirmed. Do not add descriptions, capabilities or comparisons that you did not observe. "
    "If you could not confirm something, say so."
)


def with_browser_reporting_rules(prompt: str, tool_names: Iterable[str]) -> str:
    """Add the reporting rules for an agent that can read web pages."""
    if not any(is_browser_tool(name) for name in tool_names):
        return prompt
    return f"{prompt}\n\n{BROWSER_REPORTING_RULES}" if prompt.strip() else BROWSER_REPORTING_RULES


def prompt_tool_names(tools: Sequence | None, *, deferred: Iterable[str] = ()) -> list[str]:
    """Include on-demand browser capabilities when selecting and caching prompt rules."""
    names = [getattr(tool, "name", "") for tool in tools or ()]
    names.extend(name for name in deferred if is_browser_tool(name))
    return names


def _has_workspace_storage_tool(tools: Sequence[object] | None) -> bool:
    if not tools:
        return False
    return any(
        getattr(tool, "name", "") in _WORKSPACE_STORAGE_TOOL_NAMES
        for tool in tools
    )

_PROMPT_VARIABLE_RE = re.compile(r"\{\{([A-Za-z][A-Za-z0-9_-]{0,63})\}\}")


def _has_tool(tools: Sequence[object] | None, tool_name: str) -> bool:
    return any(getattr(tool, "name", "") == tool_name for tool in tools or ())


def git_commit_attribution_context(tools: Sequence[object] | None, *, deferred: Iterable[str] = ()) -> str:
    if not _has_tool(tools, "bash") and "bash" not in deferred:
        return ""
    from agent.modules.workspaces.git_attribution import get_git_commit_preferences

    mode, bot_coauthor = get_git_commit_preferences()
    if mode != "user_and_bot":
        return ""
    return (
        "\n\nWhen you are asked to create a Git commit in a Chat workspace, use the workspace's "
        "configured Git author. Pass the following as one quoted `--trailer` argument to `git commit` "
        f"unless the commit message already contains it: `Co-authored-by: {bot_coauthor}`."
    )


def resolve_prompt_variables(
    template: str,
    prompt_variables: dict[str, str] | None,
) -> str:
    """Replace {{name}} placeholders with configured prompt variable values."""
    variables = prompt_variables or {}

    def replace_match(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            return match.group(0)
        return variables[name]

    return _PROMPT_VARIABLE_RE.sub(replace_match, template)


def replace_known_prompt_placeholders(
    template: str,
    values: dict[str, str],
) -> str:
    """Replace known single-brace placeholders without touching {{variables}}."""
    resolved = template
    for name, value in values.items():
        pattern = re.compile(rf"(?<!\{{)\{{{re.escape(name)}\}}(?!\}})")
        resolved = pattern.sub(lambda _match, v=value: v, resolved)
    return resolved


def get_system_default_variables(working_dir: str = "", workspace: str = "") -> dict[str, str]:
    from agent.modules.prompt_variables import get_execution_environment

    return {
        **get_execution_environment(),
        "workspace": workspace or working_dir or "",
        "working_dir": working_dir or "",
    }


async def get_run_project_instructions(context, *, thread_id: str | None = None) -> str:
    """Share the workspace instruction snapshot across the model calls in a run."""
    from agent.modules.projects import project_instructions_context

    if getattr(context, "project_instructions", None) is None:
        context.project_instructions = await project_instructions_context(context.get_workspace(), thread_id=thread_id)
    return context.project_instructions


def build_llm_system_prompt(
    *,
    system_prompt_template: str,
    working_dir: str,
    workspace: str = "",
    agent_name: str,
    tools: Sequence[object] | None,
    catalog: Any,
    prompt_variables: dict[str, str] | None = None,
    skills_catalog_xml: str | None = None,
    scratchpad_path: str | None = None,
    sections: dict[str, str] | None = None,
    deferred_tool_names: Iterable[str] = (),
) -> str:
    """Render agent/workspace context and collect catalogs for tool descriptions."""
    system_defaults = get_system_default_variables(
        working_dir=working_dir,
        workspace=workspace or working_dir,
    )
    merged_vars = {**system_defaults, **(prompt_variables or {})}

    system_prompt = resolve_prompt_variables(
        system_prompt_template,
        merged_vars,
    )
    system_prompt = replace_known_prompt_placeholders(
        system_prompt,
        {
            "working_dir": working_dir,
            "workspace": workspace or working_dir,
        },
    )

    if sections is not None:
        skills_xml = skills_catalog_xml
        if skills_xml is None and _has_tool(tools, "skill"):
            skills_xml = get_skills_catalog_xml()
        sections.update(build_tool_catalogs(
            tools=tools, agent_name=agent_name, catalog=catalog,
            skills_catalog_xml=skills_xml or "<available_skills/>",
        ))

    system_prompt = with_browser_reporting_rules(system_prompt, prompt_tool_names(tools, deferred=deferred_tool_names))

    if _has_workspace_storage_tool(tools):
        system_prompt += "\n\n" + build_workspace_context(scratchpad_path)

    return system_prompt


async def estimate_thread_prompt_breakdown(thread_id: str, *, agent_name: str, state: dict) -> dict[str, int]:
    """Rebuild fixed prompt estimates for checkpoints predating prompt metadata."""
    import asyncio
    from langchain_core.messages import SystemMessage
    from agent.modules.agents import get_catalog_service
    from agent.modules.prompt_variables import get_runtime_prompt_variable_values
    from agent.modules.projects import project_secret_context
    from agent.modules.skills import get_effective_skills_catalog_xml, get_repository_skill_dir
    from agent.modules.tools import ToolResolver
    from agent.modules.tools import bind_tool_catalogs
    from agent.modules.usage import estimate_context_breakdown
    from agent.modules.workflows.run_config import WorkflowContext
    from agent.modules.workspaces import get_thread_workspace_ref

    catalog = get_catalog_service()
    card = catalog.get_agent(agent_name) or catalog.get_agent("default")
    resolved_name = card.name if card is not None else (agent_name or "default")
    context = WorkflowContext(agent_name=resolved_name, workspace=await get_thread_workspace_ref(thread_id))
    workspace = context.get_workspace()
    run_tools = await ToolResolver().resolve_for_run(
        resolved_name, workspace=workspace, config={"configurable": {"thread_id": thread_id}},
    )
    from agent.modules.workflows.decision_context import bind_decision_context_tool
    tools = bind_decision_context_tool(run_tools.direct, state)
    variables = await get_runtime_prompt_variable_values(workspace, thread_id=thread_id)
    skills_xml = await get_effective_skills_catalog_xml(workspace=workspace,
        repository_dir=get_repository_skill_dir(), thread_id=thread_id) if any(tool.name == "skill" for tool in tools) else ""
    sections = {}
    prompt = build_llm_system_prompt(system_prompt_template=card.system_prompt,
        working_dir=variables.get("working_dir", context.get_working_dir()), workspace=workspace.display_label(),
        agent_name=card.name, tools=tools, deferred_tool_names=run_tools.deferred, catalog=catalog, prompt_variables=variables,
        skills_catalog_xml=skills_xml, scratchpad_path=".k41-agent/scratchpad/", sections=sections)
    prompt += await get_run_project_instructions(context, thread_id=thread_id)
    prompt += await project_secret_context(workspace, thread_id=thread_id)
    prompt += git_commit_attribution_context(tools, deferred=run_tools.deferred)
    return await asyncio.to_thread(estimate_context_breakdown, [SystemMessage(content=prompt)],
        tools=bind_tool_catalogs(tools, sections, keep_skill=True), prompt_sections=sections)


__all__ = [
    "BROWSER_REPORTING_RULES",
    "build_llm_system_prompt",
    "replace_known_prompt_placeholders",
    "resolve_prompt_variables",
    "with_browser_reporting_rules",
]
