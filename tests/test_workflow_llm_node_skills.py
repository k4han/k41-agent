import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
import pytest

import agent.modules.workflows.nodes.llm as llm_node_module
from agent.modules.workflows.run_config import WorkflowContext


class _FakeChatModel:
    def __init__(self, captured: dict):
        self._captured = captured

    def bind_tools(self, tools):
        self._captured["tools"] = tools
        return self

    async def ainvoke(self, messages, config=None):
        self._captured["messages"] = messages
        self._captured["config"] = config
        return AIMessage(content="ok")


def _fake_chat_model_factory(captured: dict):
    def _factory(model: str | None = None, *, provider_name: str | None = None, disable_retries: bool = False):
        captured["provider"] = provider_name
        captured["model"] = model
        return SimpleNamespace(
            model=_FakeChatModel(captured),
            provider_name=provider_name or "default",
            provider_type="openai_compatible",
            model_name=model or "default-model",
        )

    return _factory


@pytest.mark.asyncio
@pytest.mark.parametrize("command,tool_names,error", [
    ("/skill demo", [], "does not have the skill tool enabled"),
    ("/SKILL demo", [], "does not have the skill tool enabled"),
    ("/skill load", ["skill"], "Use /skill load NAME"),
    ("/skill unload", ["skill"], "Use /skill unload NAME"),
    ("/skill refresh", ["skill"], "Use /skill refresh NAME"),
])
async def test_llm_node_returns_skill_command_errors_without_calling_model(monkeypatch, tmp_path, command, tool_names, error):
    from agent.modules.tools.builtin.skill.skill import skill

    class Catalog:
        def get_agent(self, name):
            return SimpleNamespace(provider="default", model="model-x", system_prompt="Help the user.", tools=tool_names)

    async def resolve(self, agent_name, *, override_tool_names=None):
        return [skill] if "skill" in tool_names else []

    async def catalog(**kwargs):
        return "<available_skills/>"

    def unexpected_model(**kwargs):
        pytest.fail("Invalid or denied skill commands must not call the model")

    monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: Catalog())
    monkeypatch.setattr("agent.modules.skills.get_effective_skills_catalog_xml", catalog)
    monkeypatch.setattr(llm_node_module.ToolResolver, "aresolve_for_agent", resolve)
    monkeypatch.setattr(llm_node_module, "get_resolved_chat_model", unexpected_model)
    result = await llm_node_module.llm_node(
        {"messages": [HumanMessage(content=command)]},
        {"configurable": {"thread_id": "denied-skill-thread"}},
        SimpleNamespace(context=WorkflowContext(workspace=str(tmp_path), allowed_tool_names=tool_names)),
    )
    assert isinstance(result["messages"][0], AIMessage)
    assert error in result["messages"][0].content
    assert result["active_skills"] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(("with_attachment", "with_insertions"), [(False, False), (True, False), (False, True)])
async def test_llm_node_activates_explicit_skill_before_model_call(
    monkeypatch, tmp_path, isolated_container, with_attachment, with_insertions,
):
    from langchain_core.messages import utils as message_utils
    from agent.modules.agent_runtime.runner import _make_user_message
    from agent.modules.skills.repository import FilesystemSkillRepository
    from agent.modules.tools.builtin.skill.skill import skill

    loop_thread = threading.get_ident()
    count_tokens = message_utils.count_tokens_approximately
    counted = []

    def count_off_loop(messages, **kwargs):
        assert threading.get_ident() != loop_thread
        counted.append(messages)
        return count_tokens(messages, **kwargs)

    monkeypatch.setattr("agent.modules.workflows.model_context.count_tokens_approximately", count_off_loop)
    monkeypatch.setattr("agent.modules.usage.context_breakdown.count_tokens_approximately", count_off_loop)
    captured: dict = {}
    source = tmp_path / "skills" / "demo"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text(
        "---\nname: demo\ndescription: A demo skill.\n---\nFollow these durable instructions.\n",
        encoding="utf-8",
    )
    isolated_container._skill_repository = FilesystemSkillRepository(source.parent)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(name=name, provider="default", model="model-x", system_prompt="Help the user.", tools=["skill"])

    async def _fake_resolve(self, agent_name, *, override_tool_names=None):
        return [skill]

    monkeypatch.setattr(llm_node_module, "get_resolved_chat_model", _fake_chat_model_factory(captured))
    monkeypatch.setattr(llm_node_module.ToolResolver, "aresolve_for_agent", _fake_resolve)
    monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: _FakeCatalog())
    message = _make_user_message(
        "/skill demo\nProcess the input.",
        [{"kind": "text", "name": "input.txt", "content": "Attached input."}] if with_attachment else None,
    )
    runtime = SimpleNamespace(context=WorkflowContext(workspace=str(workspace), allowed_tool_names=["skill"]))
    config = {"configurable": {"thread_id": "skill-command-thread"}}
    await llm_node_module.llm_node({"messages": [HumanMessage(content="Hello")]}, config, runtime)
    initial_system = captured["messages"][0].content
    from langchain_core.utils.function_calling import convert_to_openai_tool
    initial_tools = [convert_to_openai_tool(tool) for tool in captured["tools"]]
    processed_ids = [message.id]
    if with_insertions:
        refresh = HumanMessage(content="/skill refresh demo", id="queued-refresh")
        clarification = HumanMessage(content="Include a short summary.", id="queued-clarification")
        runtime.context.chat_queue_turn = SimpleNamespace(take_insertions=AsyncMock(side_effect=[
            [refresh, clarification], [],
        ]))
        processed_ids.append(refresh.id)
    result = await llm_node_module.llm_node(
        {"messages": [message]},
        config, runtime,
    )
    runtime.context.chat_queue_turn = None

    assert "<active_skills>" not in captured["messages"][0].content
    assert "Follow these durable instructions." not in captured["messages"][0].content
    responses = [message for message in captured["messages"] if isinstance(message, ToolMessage)]
    assert len(responses) == len(processed_ids)
    assert "Follow these durable instructions." in responses[-1].content
    assert any(message.id == responses[-1].id for message in result["messages"])
    assert [entry["name"] for entry in result["active_skills"].values()] == ["demo"]
    assert result["processed_skill_messages"] == processed_ids
    assert counted
    assert captured["messages"][0].content == initial_system
    assert [convert_to_openai_tool(tool) for tool in captured["tools"]] == initial_tools
    sent = captured["messages"]
    from langgraph.graph.message import add_messages
    resumed = {**result, "messages": add_messages([message], result["messages"])}
    resumed["messages"] = add_messages(resumed["messages"], [HumanMessage(content="Continue", id="next-user")])
    next_result = await llm_node_module.llm_node(resumed, config, runtime)
    assert captured["messages"][:len(sent)] == sent
    assert len([message for message in captured["messages"] if isinstance(message, ToolMessage)]) == len(processed_ids)
    assert len(next_result["messages"]) == 1
    from agent.modules.workflows.prompt_builders import estimate_thread_prompt_breakdown
    monkeypatch.setattr("agent.modules.workspaces.get_thread_workspace_ref", AsyncMock(return_value=runtime.context.get_workspace()))
    rebuilt = await estimate_thread_prompt_breakdown("skill-command-thread", agent_name="default", state=resumed)
    assert rebuilt == captured["config"]["callbacks"][-1]._context_prompt_breakdown


@pytest.mark.asyncio
async def test_llm_node_keeps_skill_tool_for_nested_global_package(monkeypatch, tmp_path, isolated_container):
    from agent.modules.skills.repository import FilesystemSkillRepository
    from agent.modules.tools.builtin.skill.skill import skill

    captured = {}
    root = tmp_path / "skills"
    source = root / "group" / "demo"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: demo\ndescription: Nested global package.\n---\nInstructions.\n")
    isolated_container._skill_repository = FilesystemSkillRepository(root)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    class Catalog:
        def get_agent(self, name):
            return SimpleNamespace(provider="default", model="model-x", system_prompt="Help the user.", tools=["skill"])

    async def resolve(self, agent_name, *, override_tool_names=None):
        return [skill]

    monkeypatch.setattr(llm_node_module, "get_resolved_chat_model", _fake_chat_model_factory(captured))
    monkeypatch.setattr(llm_node_module.ToolResolver, "aresolve_for_agent", resolve)
    monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: Catalog())
    await llm_node_module.llm_node(
        {"messages": [HumanMessage(content="Help me with this task.")]},
        {"configurable": {"thread_id": "nested-skill-thread"}},
        SimpleNamespace(context=WorkflowContext(workspace=str(workspace), allowed_tool_names=["skill"])),
    )
    assert "<name>demo</name>" not in captured["messages"][0].content
    assert "- demo: Nested global package." in next(tool.description for tool in captured["tools"] if tool.name == "skill")
    assert "skill" in [tool.name for tool in captured["tools"]]


@pytest.mark.asyncio
async def test_llm_node_uses_prompt_builder_output_for_system_message(monkeypatch):
    captured: dict = {}
    builder_calls: dict = {}

    class _FakeCatalog:
        def get_agent(self, name: str):
            assert name == "builder-agent"
            return SimpleNamespace(
                provider="provider-x",
                model="model-x",
                system_prompt="Agent prompt: {working_dir}",
                tools=["skill", "read"],
            )

    def _fake_builder(**kwargs):
        builder_calls.update(kwargs)
        return "Prompt built elsewhere"

    monkeypatch.setattr(
        llm_node_module,
        "get_resolved_chat_model",
        _fake_chat_model_factory(captured),
    )
    monkeypatch.setattr(
        llm_node_module,
        "build_llm_system_prompt",
        _fake_builder,
    )
    async def _fake_resolve(self, agent_name, *, override_tool_names=None):
        names = list(override_tool_names) if override_tool_names else []
        return [SimpleNamespace(name=name, description="Test tool", tool_call_schema={"type": "object", "properties": {}}) for name in names]

    monkeypatch.setattr(
        llm_node_module.ToolResolver,
        "aresolve_for_agent",
        _fake_resolve,
    )
    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    skill_catalog_calls: list[dict] = []

    async def _fake_effective_skills_catalog(**kwargs):
        skill_catalog_calls.append(kwargs)
        return "<available_skills/>"

    monkeypatch.setattr(
        "agent.modules.skills.get_effective_skills_catalog_xml",
        _fake_effective_skills_catalog,
    )

    result = await llm_node_module.llm_node(
        {"messages": [HumanMessage(content="help me")]},
        {"configurable": {"thread_id": "thread-1"}},
        SimpleNamespace(
            context=WorkflowContext(
                agent_name="builder-agent",
                working_dir="D:/repo",
                context_compact_threshold=75,
                allowed_tool_names=["skill", "read"],
                allowed_skill_names=["repo-docs"],
            )
        ),
    )

    assert result["messages"][0].content == "ok"
    system_message = captured["messages"][0]
    assert isinstance(system_message, SystemMessage)
    assert system_message.content == "Prompt built elsewhere"
    assert captured["model"] == "model-x"
    assert captured["provider"] == "provider-x"
    assert [tool.name for tool in captured["tools"]] == ["skill", "read"]
    assert builder_calls["system_prompt_template"] == "Agent prompt: {working_dir}"
    assert builder_calls["working_dir"] == str(Path("D:/repo").resolve())
    assert builder_calls["agent_name"] == "builder-agent"
    assert [tool.name for tool in builder_calls["tools"]] == ["skill", "read"]
    assert builder_calls["prompt_variables"]["working_dir"] == builder_calls["working_dir"]
    assert builder_calls["prompt_variables"]["shell_name"]
    assert builder_calls["skills_catalog_xml"] == "<available_skills/>"
    assert skill_catalog_calls[0]["allowed_names"] == ["repo-docs"]
    assert skill_catalog_calls[0]["thread_id"] == "thread-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend,sandbox_locator,expected_root",
    [
        ("daytona", "sb-daytona-001", "/workspace/facebook/react"),
        ("modal", "sb-modal-001", "/workspace/facebook/react"),
    ],
)
async def test_llm_node_keeps_friendly_workspace_label_and_exposes_actual_sandbox_path(
    monkeypatch, backend, sandbox_locator, expected_root
):
    """{{workspace}} stays as the friendly label, {{working_dir}} carries the real sandbox cwd."""
    captured: dict = {}
    builder_calls: dict = {}
    from agent.modules.workflows.prompt_builders import build_llm_system_prompt

    environment = {
        "operating_system": "linux", "host_os": "linux", "shell_name": "bash",
        "shell_kind": "posix", "user_name": "sandbox-user",
    }
    client = SimpleNamespace(
        backend=SimpleNamespace(root=expected_root), ensure_started=AsyncMock(),
        call=AsyncMock(return_value=environment),
    )
    monkeypatch.setattr(
        "agent.modules.tools.builtin.file.service.get_coding_service",
        lambda: SimpleNamespace(remote=SimpleNamespace(client=AsyncMock(return_value=client))),
    )

    class _FakeCatalog:
        def get_agent(self, name: str):
            assert name == "sandbox-agent"
            return SimpleNamespace(
                provider="default",
                model="model-x",
                system_prompt=(
                    "Workspace label: {{workspace}}\n"
                    "Sandbox cwd: {{working_dir}}\n"
                    "OS: {{operating_system}} / {{host_os}}\n"
                    "Shell: {{shell_name}} / {{shell_kind}}\n"
                    "User: {{user_name}}"
                ),
                tools=[],
            )

    def _fake_builder(**kwargs):
        builder_calls.update(kwargs)
        return build_llm_system_prompt(**kwargs)

    monkeypatch.setattr(
        llm_node_module,
        "get_resolved_chat_model",
        _fake_chat_model_factory(captured),
    )
    monkeypatch.setattr(
        llm_node_module,
        "build_llm_system_prompt",
        _fake_builder,
    )
    async def _fake_resolve(self, agent_name, *, override_tool_names=None):
        return []

    monkeypatch.setattr(
        llm_node_module.ToolResolver,
        "aresolve_for_agent",
        _fake_resolve,
    )
    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )

    sandbox_workspace = {
        "backend": backend,
        "locator": sandbox_locator,
        "label": "facebook/react",
        "metadata": {
            "root": expected_root,
            "repository_full_name": "facebook/react",
            "source": "github",
        },
    }

    for _ in range(2):
        await llm_node_module.llm_node(
            {"messages": [HumanMessage(content="hi")]},
            {"configurable": {"thread_id": "thread-1"}},
            SimpleNamespace(
                context=WorkflowContext(
                    agent_name="sandbox-agent",
                    workspace=sandbox_workspace,
                    context_compact_threshold=75,
                    allowed_tool_names=[],
                )
            ),
        )

    assert builder_calls["workspace"] == "facebook/react"
    assert builder_calls["working_dir"] == expected_root
    assert captured["messages"][0].content == (
        f"Workspace label: facebook/react\nSandbox cwd: {expected_root}\n"
        "OS: linux / linux\nShell: bash / posix\nUser: sandbox-user"
    )
    client.call.assert_awaited_once_with({"operation": "environment"})


@pytest.mark.asyncio
async def test_llm_node_prefers_runtime_allowed_tool_names_before_building_prompt(monkeypatch):
    captured: dict = {}
    builder_calls: dict = {}

    async def empty_skill_catalog(**kwargs):
        return "<available_skills/>"

    monkeypatch.setattr("agent.modules.skills.get_effective_skills_catalog_xml", empty_skill_catalog)

    class _FakeCatalog:
        def get_agent(self, name: str):
            assert name == "override-agent"
            return SimpleNamespace(
                provider="default",
                model="model-y",
                system_prompt="Override prompt",
                tools=["read"],
            )

    def _fake_builder(**kwargs):
        builder_calls.update(kwargs)
        return "Prompt with overridden tools"

    monkeypatch.setattr(
        llm_node_module,
        "get_resolved_chat_model",
        _fake_chat_model_factory(captured),
    )
    monkeypatch.setattr(
        llm_node_module,
        "build_llm_system_prompt",
        _fake_builder,
    )
    async def _fake_resolve(self, agent_name, *, override_tool_names=None):
        names = list(override_tool_names) if override_tool_names else []
        return [SimpleNamespace(name=name, description="Test tool", tool_call_schema={"type": "object", "properties": {}}) for name in names]

    monkeypatch.setattr(
        llm_node_module.ToolResolver,
        "aresolve_for_agent",
        _fake_resolve,
    )
    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )

    await llm_node_module.llm_node(
        {"messages": [HumanMessage(content="hello")]},
        {"configurable": {"thread_id": "thread-1"}},
        SimpleNamespace(
            context=WorkflowContext(
                agent_name="override-agent",
                working_dir="D:/repo",
                context_compact_threshold=75,
                allowed_tool_names=["delegate_task", "skill"],
            )
        ),
    )

    assert [tool.name for tool in captured["tools"]] == ["skill", "read"]
    assert [tool.name for tool in builder_calls["tools"]] == ["delegate_task", "skill", "read"]
    assert "retained tool output" in captured["tools"][-1].description


@pytest.mark.asyncio
async def test_llm_node_normalizes_assistant_string_list_history(monkeypatch):
    captured: dict = {}

    class _FakeCatalog:
        def get_agent(self, name: str):
            assert name == "history-agent"
            return SimpleNamespace(
                provider="default",
                model="model-y",
                system_prompt="History prompt",
                tools=[],
            )

    monkeypatch.setattr(
        llm_node_module,
        "get_resolved_chat_model",
        _fake_chat_model_factory(captured),
    )
    async def _fake_resolve(self, agent_name, *, override_tool_names=None):
        return []

    monkeypatch.setattr(
        llm_node_module.ToolResolver,
        "aresolve_for_agent",
        _fake_resolve,
    )
    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )

    original_message = AIMessage(content=["first ", "second"], id="ai-history")

    await llm_node_module.llm_node(
        {
            "messages": [
                HumanMessage(content="hello"),
                original_message,
            ]
        },
        {"configurable": {"thread_id": "thread-1"}},
        SimpleNamespace(
            context=WorkflowContext(
                agent_name="history-agent",
                working_dir="D:/repo",
                context_compact_threshold=75,
                allowed_tool_names=[],
            )
        ),
    )

    normalized_message = captured["messages"][2]
    assert isinstance(normalized_message, AIMessage)
    assert normalized_message.content == "first second"
    assert normalized_message.id == "ai-history"
    assert original_message.content == ["first ", "second"]


@pytest.mark.asyncio
async def test_llm_node_prefers_runtime_model_over_agent_card_model(monkeypatch):
    captured: dict = {}

    class _FakeCatalog:
        def get_agent(self, name: str):
            assert name == "override-agent"
            return SimpleNamespace(
                provider="default",
                model="agent-card-model",
                system_prompt="Override prompt",
                tools=[],
            )

    monkeypatch.setattr(
        llm_node_module,
        "get_resolved_chat_model",
        _fake_chat_model_factory(captured),
    )
    async def _fake_resolve(self, agent_name, *, override_tool_names=None):
        return []

    monkeypatch.setattr(
        llm_node_module.ToolResolver,
        "aresolve_for_agent",
        _fake_resolve,
    )
    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )

    await llm_node_module.llm_node(
        {"messages": [HumanMessage(content="hello")]},
        {"configurable": {"thread_id": "thread-1"}},
        SimpleNamespace(
            context=WorkflowContext(
                agent_name="override-agent",
                working_dir="D:/repo",
                context_compact_threshold=75,
                allowed_tool_names=[],
                model="runtime-model",
            )
        ),
    )

    assert captured["model"] == "runtime-model"
