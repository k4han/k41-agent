"""Workspace command discovery and argument rendering."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.delivery.cli.commands import COMMANDS
from agent.delivery.cli import repl
from agent.delivery.http.dashboard.router import router as dashboard_router
from agent.modules.admin_auth import get_current_admin
from agent.modules.workspaces.markdown_commands import (
    RESERVED_COMMAND_NAMES,
    expand_workspace_command,
    list_workspace_commands,
)
from agent.shared.infrastructure.errors import WorkspaceCommandError, classify_agent_error


def write_command(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf-8"))


@pytest.mark.asyncio
async def test_workspace_catalog_and_command_precedence(tmp_path, isolated_container, monkeypatch):
    root = tmp_path / "repo"
    outside = tmp_path / "outside"
    defaults = isolated_container.config_service.get
    monkeypatch.setattr(isolated_container.config_service, "get", lambda key, default=None, **kwargs:
        [".cursor\\commands", "../outside", str(outside)] if key == "slash_commands.additional_roots"
        else defaults(key, default, **kwargs))
    write_command(root, ".agent/commands/nested/Release.md", "---\ndescription: Native release\n---\nNative $ARGUMENTS")
    write_command(root, ".agent/commands/z/Release.md", "Later path")
    write_command(root, ".claude/commands/release.md", "Claude $ARGUMENTS")
    write_command(root, ".github/prompts/speckit.plan.prompt.md", "Plan")
    write_command(root, ".github/prompts/skill.prompt.md", "Reserved")
    write_command(root, ".claude/commands/help.md", "Reserved")
    write_command(root, ".cursor/commands/check.md", "Check")
    write_command(outside, "outside.md", "Outside this workspace")

    assert set(COMMANDS) <= RESERVED_COMMAND_NAMES
    assert await list_workspace_commands(str(root)) == [
        {"name": "check", "description": ""},
        {"name": "release", "description": "Native release"},
        {"name": "speckit.plan", "description": ""},
    ]
    assert await expand_workspace_command('/ReLEASE "two words"\nnext line', str(root)) == 'Native "two words"\nnext line'
    assert await expand_workspace_command("/speckit.plan feature", str(root)) == "Plan\n\nfeature"
    assert await expand_workspace_command("/skill demo", str(root)) is None
    assert await expand_workspace_command("Use /release 2", str(root)) is None
    assert await expand_workspace_command("/usr/local/bin", str(root)) is None
    assert await expand_workspace_command("/outside", str(root)) is None


@pytest.mark.asyncio
async def test_arguments_are_literal_and_invalid_templates_report_an_error(tmp_path, isolated_container):
    write_command(tmp_path, ".claude/commands/show.md", "\ufeff---\r\ndescription: Show args\r\n---\r\n<$ARGUMENTS> / $ARGUMENTS")
    write_command(tmp_path, ".claude/commands/invalid.md", "---\ndescription: [\n---\nInvalid header")
    write_command(tmp_path, ".claude/commands/empty.md", "$ARGUMENTS")
    assert await expand_workspace_command("/show", str(tmp_path)) == "<> / "
    assert await expand_workspace_command(r"/show $ARGUMENTS \path", str(tmp_path)) == r"<$ARGUMENTS \path> / $ARGUMENTS \path"
    assert "invalid" not in {item["name"] for item in await list_workspace_commands(str(tmp_path))}
    with pytest.raises(WorkspaceCommandError, match="valid YAML") as invalid:
        await expand_workspace_command("/invalid", str(tmp_path))
    assert classify_agent_error(invalid.value).code == "workspace_command"
    with pytest.raises(WorkspaceCommandError, match="requires arguments"):
        await expand_workspace_command("/empty", str(tmp_path))
    with pytest.raises(WorkspaceCommandError, match="Unknown command: /absent"):
        await expand_workspace_command("/absent", str(tmp_path), required=True)


def test_dashboard_catalog_exposes_only_names_and_descriptions(tmp_path, isolated_container):
    workspace = tmp_path / "selected"
    write_command(workspace, ".github/prompts/outline.prompt.md", "---\ndescription: Outline a change\n---\nPrivate body")
    write_command(tmp_path / "other", ".github/prompts/elsewhere.prompt.md", "Other workspace")
    app = FastAPI()
    app.include_router(dashboard_router)
    with TestClient(app) as client:
        url = "/dashboard-api/workspace/commands"
        assert client.get(url).status_code == 401
        app.dependency_overrides[get_current_admin] = lambda: "admin"
        assert client.get(url).json() == {"commands": []}
        response = client.get(url, params={"workspace": json.dumps({"backend": "local", "locator": str(workspace)})})
        assert response.status_code == 200
        assert response.json() == {"commands": [{"name": "outline", "description": "Outline a change"}]}


@pytest.mark.asyncio
async def test_workspace_command_cannot_follow_external_symbolic_link(tmp_path, isolated_container):
    root = tmp_path / "repo"
    commands = root / ".claude" / "commands"
    commands.mkdir(parents=True)
    external = tmp_path / "external.md"
    external.write_text("Outside this workspace", encoding="utf-8")
    try:
        (commands / "external.md").symlink_to(external)
    except OSError:
        pytest.skip("Symbolic link creation is unavailable on this host.")
    assert await list_workspace_commands(str(root)) == []
    with pytest.raises(WorkspaceCommandError, match="escapes"):
        await expand_workspace_command("/external", str(root))


@pytest.mark.asyncio
async def test_cli_dispatches_builtin_commands_and_forwards_raw_markdown_invocations(monkeypatch):
    invocation = '/speckit.plan "two words"\nnext line'
    inputs = iter(["/help", "/skill demo", invocation, "/quit"])
    dispatched = []
    streamed = []

    async def dispatch(session, name, args):
        dispatched.append((name, args))
        return name != "quit"

    async def stream(session, text, *, workspace_command=False):
        streamed.append((text, workspace_command))

    monkeypatch.setattr(repl, "PromptSession", lambda **kwargs: type("Prompt", (), {"prompt": lambda *_: next(inputs)})())
    monkeypatch.setattr(repl, "dispatch_slash_command", dispatch)
    monkeypatch.setattr(repl, "_stream_agent_response", stream)
    await repl._chat_loop(repl.CLISession())
    assert dispatched == [("help", []), ("quit", [])]
    assert streamed == [("/skill demo", False), (invocation, True)]
