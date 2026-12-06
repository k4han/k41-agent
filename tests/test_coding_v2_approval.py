"""Approval transport, replay correlation, and migration contracts."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from agent.modules.tools.builtin.file.models import CodingError, InvocationContext, PermissionRule
from agent.modules.tools.permissions import Permissions, pending_permission_requests, permission_request_event
from agent.modules.tools.permissions.models import PermissionResume
from agent.modules.tools.permissions.risk import RiskLevel
from agent.modules.tools.builtin.file.storage import OutputStore, digest


@pytest.mark.asyncio
async def test_wrong_resume_cannot_authorize_an_operation(tmp_path):
    permissions = Permissions(OutputStore(tmp_path / "artifacts"))
    context = InvocationContext("default", str(tmp_path), "thread", tool_call_id="call", approval_supported=True,
                                permission_rules=(PermissionRule(action="edit", effect="ask"),))
    writes = []
    def operation(state):
        permissions.assert_allowed(context, "edit", str(tmp_path / "target.txt"))
        writes.append("effect")
        return {"done": True}
    graph = StateGraph(dict)
    graph.add_node("operation", operation)
    graph.add_edge(START, "operation")
    graph.add_edge("operation", END)
    compiled = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "thread"}}
    first = await compiled.ainvoke({}, config)
    request_id = first["__interrupt__"][0].value["request_id"]
    second = await compiled.ainvoke(Command(resume={"action": "permission", "request_id": "unrelated", "decision": "allow_thread"}), config)
    assert not writes and "__interrupt__" in second
    result = await compiled.ainvoke(Command(resume={"action": "permission", "request_id": request_id, "decision": "allow_once"}), config)
    assert result["done"] and writes == ["effect"]


def test_permission_projection_has_fixed_choices_and_no_free_text():
    request = {"request_id": "request", "tool_call_id": "call", "action": "shell", "resource": "echo test",
               "metadata": {"shell": "pwsh", "workdir": "workspace"}}
    event = permission_request_event(request, "interrupt")
    assert event["tool_call_id"] == "call" and event["interrupt_id"] == "interrupt"
    question = event["questions"][0]
    assert question["id"] == "permission:request"
    assert question["free_text"]["enabled"] is False
    assert [option["id"] for option in question["options"]] == ["allow_once", "allow_thread", "deny"]


def test_scoped_approval_projects_the_server_option_and_rejects_unoffered_scopes(tmp_path):
    permissions = Permissions(OutputStore(tmp_path))
    request = {"request_id": "request", "tool_call_id": "call", "action": "shell", "resource": "git status --short",
               "reusable_option": {"id": "allow_command_family", "label": "Allow git status"}}
    options = permission_request_event(request)["questions"][0]["options"]
    assert options[2] == request["reusable_option"]
    with pytest.raises(ValueError, match="scope was not offered"):
        permissions.record_reply("thread", request,
                                 PermissionResume(action="permission", request_id="request", decision="allow_tool"))


def test_legacy_pending_reply_applies_to_its_original_message(tmp_path):
    permissions = Permissions(OutputStore(tmp_path / "artifacts"))
    context = InvocationContext("default", str(tmp_path), "thread", message_id="message", tool_call_id="call",
                                permission_mode="full_access", approval_supported=True)
    key = permissions.grant_key(context, "edit", "file.txt", {})
    request_id = digest(f"call\0{key}")
    permissions.record_reply("thread", {"request_id": request_id, "tool_call_id": "call"},
                             PermissionResume(action="permission", request_id=request_id, decision="deny"),
                             message_id="message")
    with pytest.raises(CodingError, match="User denied edit: file.txt"):
        permissions.assert_allowed(context, "edit", "file.txt")
    permissions.assert_allowed(replace(context, message_id="next-message"), "edit", "file.txt")


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["deny", "allow_once"])
async def test_explicit_reply_survives_a_permission_mode_change(tmp_path, monkeypatch, decision):
    from agent.modules.agent_runtime.runner import _tool_permission_resume

    permissions = Permissions(OutputStore(tmp_path / "artifacts"))
    monkeypatch.setattr("agent.modules.tools.permissions.get_permissions", lambda: permissions)
    context = InvocationContext("default", str(tmp_path), "thread", message_id="message", approval_supported=True)
    effects = []

    def node(state, config: RunnableConfig):
        policy = replace(context, permission_mode=config["configurable"]["mode"])
        permissions.assert_allowed(replace(policy, tool_call_id="first"), "edit", "first.txt")
        permissions.assert_allowed(replace(policy, tool_call_id="second"), "edit", "second.txt", risk=RiskLevel.DANGEROUS)
        effects.append("completed")
        return {"done": True}

    graph = StateGraph(dict)
    graph.add_node("tools", node)
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    compiled = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "thread", "mode": "auto"}}
    first = await compiled.ainvoke({}, config)
    assert first["__interrupt__"][0].value["tool_call_id"] == "second"
    snapshot = await compiled.aget_state(config)
    with pytest.raises(ValueError, match="Answer the pending permission request"):
        _tool_permission_resume("thread", snapshot, None)
    command = _tool_permission_resume("thread", snapshot, PermissionResume(
        action="permission", request_id=snapshot.interrupts[0].value["request_id"], decision=decision))
    if decision == "deny":
        config["configurable"]["mode"] = "full_access"
        with pytest.raises(CodingError, match="User denied edit: second.txt"):
            await compiled.ainvoke(command, config)
        assert not effects
        return

    config["configurable"]["mode"] = "ask"
    second = await compiled.ainvoke(command, config)
    assert second["__interrupt__"][0].value["tool_call_id"] == "first"
    snapshot = await compiled.aget_state(config)
    answer = PermissionResume(action="permission", request_id=snapshot.interrupts[0].value["request_id"], decision="allow_once")
    with pytest.raises(ValueError, match="does not match"):
        _tool_permission_resume("thread", snapshot, answer.model_copy(update={"request_id": "stale"}))
    result = await compiled.ainvoke(_tool_permission_resume("thread", snapshot, answer), config)
    assert result["done"] and effects == ["completed"]


@pytest.mark.asyncio
async def test_git_family_grant_matches_only_eligible_commands_in_the_same_runtime(tmp_path):
    permissions = Permissions(OutputStore(tmp_path / "artifacts"))
    context = InvocationContext("default", str(tmp_path), "thread", tool_call_id="first", approval_supported=True,
                                permission_mode="ask")

    def node(state):
        permissions.assert_allowed(context, "shell", "git status --short", shell="pwsh", workdir=str(tmp_path))
        return {"done": True}

    graph = StateGraph(dict)
    graph.add_node("tools", node)
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    compiled = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "thread"}}
    first = await compiled.ainvoke({}, config)
    request = first["__interrupt__"][0].value
    assert request["reusable_option"]["id"] == "allow_command_family"
    result = await compiled.ainvoke(Command(resume={
        "action": "permission", "request_id": request["request_id"], "decision": "allow_command_family",
    }), config)
    assert result["done"]

    scope = replace(context, tool_call_id="next", approval_supported=False)
    permissions.assert_allowed(scope, "shell", "git status --branch", shell="pwsh", workdir=str(tmp_path))
    for command, shell, workdir in (
        ("git diff", "pwsh", str(tmp_path)),
        ("git status --short && git diff", "pwsh", str(tmp_path)),
        ("git status --short > report.txt", "pwsh", str(tmp_path)),
        ("git status --short\ngit diff", "pwsh", str(tmp_path)),
        ("git status --short", "bash", str(tmp_path)),
        ("git status --short", "pwsh", str(tmp_path / "other")),
    ):
        with pytest.raises(CodingError, match="does not support tool permission approval"):
            permissions.assert_allowed(scope, "shell", command, shell=shell, workdir=workdir)
    with pytest.raises(CodingError, match="does not support tool permission approval"):
        permissions.assert_allowed(replace(scope, thread_id="other"), "shell", "git status", shell="pwsh", workdir=str(tmp_path))


@pytest.mark.asyncio
async def test_pending_permission_requests_are_restored_from_checkpoint(monkeypatch):
    request = {"type": "permission_request", "request_id": "pending", "action": "edit", "resource": "file.txt"}
    seen = []
    async def state(config):
        seen.append(config)
        return SimpleNamespace(tasks=[SimpleNamespace(interrupts=[SimpleNamespace(id="interrupt", value=request)])])
    monkeypatch.setattr("agent.modules.workflows.get_workflow_graph", lambda name: SimpleNamespace(aget_state=state))
    monkeypatch.setattr("agent.modules.workflows.make_run_config", lambda **kwargs: {"configurable": kwargs})
    result = await pending_permission_requests("thread", "checkpoint")
    assert result[0]["questions"][0]["id"] == "permission:pending"
    assert seen[0]["configurable"] == {"thread_id": "thread", "checkpoint_id": "checkpoint"}


def test_permission_resume_transport_preserves_correlation():
    from agent.modules.agent_runtime.runner import _normalize_human_resume_payload, _user_input_request_events_from_value_event
    payload = _normalize_human_resume_payload({"action": "permission", "request_id": "request", "decision": "deny"})
    assert payload.model_dump() == {"action": "permission", "request_id": "request", "decision": "deny"}
    event = _user_input_request_events_from_value_event({"__interrupt__": [SimpleNamespace(value={
        "type": "permission_request", "request_id": "request", "action": "read", "resource": "file", "tool_call_id": "call"}, id="interrupt")]})
    assert event[0]["questions"][0]["id"] == "permission:request"


def test_agent_permissions_roundtrip_ignores_retired_profile():
    from agent.modules.agents.models import AgentCard, AgentConfig
    from agent.modules.agents.parser import parse_agent_markdown_content, serialize_agent_config
    config = AgentConfig(name="coder", graph_type="react_agent", provider="default", tool_profile="legacy",
                         tool_permissions=[{"action": "shell", "resource": "*", "effect": "ask"}])
    restored = parse_agent_markdown_content(serialize_agent_config(config))
    assert restored.tool_permissions == config.tool_permissions
    assert "tool_profile" not in serialize_agent_config(config)
    assert "tool_profile" not in restored.model_dump()
    assert AgentCard.from_config(config, source="user", path="coder.md", editable=True).to_agent_config().tool_permissions == config.tool_permissions


def test_global_coding_keys_are_runtime_database_settings():
    from agent.shared.config.constants import KNOWN_RUNTIME_KEYS, is_database_runtime_key, is_runtime_key
    for key in ("tools.permission_mode", "tools.permissions", "tools.shell", "tools.storage_root"):
        assert key in KNOWN_RUNTIME_KEYS and is_runtime_key(key) and is_database_runtime_key(key)


def test_incomplete_valid_json_journal_is_an_unknown_outcome(tmp_path):
    from agent.modules.tools.builtin.file.models import CodingError
    storage = OutputStore(tmp_path / "outputs")
    context = InvocationContext("default", str(tmp_path), "thread", tool_call_id="call")
    storage.journal_path(context).write_text("{}", encoding="utf-8")
    with pytest.raises(CodingError) as caught:
        storage.begin(context, "fingerprint")
    assert caught.value.code == "unknown_outcome"


def test_global_permission_editor_validates_json_and_rules():
    from agent.modules.tools import normalize_tool_setting_value
    assert normalize_tool_setting_value("tools.permissions", '[{"action":"shell","effect":"ask"}]') == [
        {"action": "shell", "resource": "*", "effect": "ask"}]
    for invalid in ('{"effect":"allow"}', "[", '[{"effect":"allow","resorce":"typo"}]'):
        with pytest.raises(ValueError):
            normalize_tool_setting_value("tools.permissions", invalid)
