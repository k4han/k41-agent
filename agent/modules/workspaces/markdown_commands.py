"""Discover workspace Markdown commands and render their user-message templates."""

from __future__ import annotations

import logging
import re

import yaml

from agent.modules.skills import MARKDOWN_COMMAND_NAME, MARKDOWN_FRONTMATTER, WorkspacePackageIO, validate_package_member
from agent.modules.workspaces.constants import MAX_FILE_BYTES, MAX_LIST_FILES_ENTRIES
from agent.shared.config import get_config_service
from agent.shared.infrastructure.errors import WorkspaceCommandError

logger = logging.getLogger(__name__)

COMMAND_ROOTS = (".agent/commands", ".claude/commands", ".github/prompts")
RESERVED_COMMAND_NAMES = frozenset({
    "skill", "help", "new", "resume", "clear", "agent", "agents", "tools", "setting", "scheduler", "quit", "exit",
})
_INVOCATION = re.compile(rf"\A\s*/({MARKDOWN_COMMAND_NAME})(?=\s|\Z)\s*")
_ARGUMENTS = "$ARGUMENTS"


def parse_workspace_command(text: str) -> tuple[str, str] | None:
    match = _INVOCATION.match(text)
    if match and (name := match.group(1).lower()) not in RESERVED_COMMAND_NAMES:
        return name, text[match.end():]
    return None


def _command_roots() -> list[str]:
    roots = list(COMMAND_ROOTS)
    configured = get_config_service().get("slash_commands.additional_roots", [])
    if not isinstance(configured, list):
        logger.warning("slash_commands.additional_roots must be a list of workspace-relative directories.")
        return roots
    for item in configured:
        try:
            path = item.strip().replace("\\", "/").removesuffix("/") if isinstance(item, str) else ""
            roots.append(validate_package_member(path))
        except ValueError:
            logger.warning("Ignoring an invalid directory in slash_commands.additional_roots.")
    return list(dict.fromkeys(roots))


async def _read_commands(workspace, thread_id: str | None, *, name: str | None = None) -> list[dict]:
    transport = WorkspacePackageIO(workspace, thread_id=thread_id, execution=name is not None, inspection=name is None)
    result = await transport.operation(
        "markdown_commands", name=name, roots=_command_roots(), reserved=sorted(RESERVED_COMMAND_NAMES),
        require_existing_workspace=True,
        limits={"max_file_bytes": MAX_FILE_BYTES, "max_files": MAX_LIST_FILES_ENTRIES},
    )
    return result["commands"]


def _frontmatter(header: str) -> dict:
    try:
        metadata = yaml.safe_load(header)
    except yaml.YAMLError as exc:
        raise ValueError("The Markdown frontmatter must be valid YAML.") from exc
    if metadata is None:
        return {}
    if not isinstance(metadata, dict):
        raise ValueError("The Markdown frontmatter must be a YAML mapping.")
    return metadata


async def list_workspace_commands(workspace, *, thread_id: str | None = None) -> list[dict[str, str]]:
    commands = []
    for item in await _read_commands(workspace, thread_id):
        if "error" in item:
            continue
        try:
            description = _frontmatter(item.get("frontmatter", "")).get("description", "")
        except ValueError:
            continue
        commands.append({
            "name": item["name"],
            "description": " ".join(description.split()) if isinstance(description, str) else "",
        })
    return sorted(commands, key=lambda command: command["name"])


async def expand_workspace_command(
    text: str, workspace, *, thread_id: str | None = None, required: bool = False,
) -> str | None:
    invocation = parse_workspace_command(text)
    if invocation is None:
        return None
    name, arguments = invocation
    try:
        matches = await _read_commands(workspace, thread_id, name=name)
    except NotADirectoryError:
        matches = []
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Markdown command lookup failed for /%s.", name, exc_info=True)
        raise WorkspaceCommandError(f"Unable to look up /{name} in this workspace.") from exc
    if not matches:
        if required:
            raise WorkspaceCommandError(f"Unknown command: /{name}. Type /help for available commands.")
        return None

    source = matches[0]
    if "error" in source:
        raise WorkspaceCommandError(f"Unable to use /{name}: {source['error']}")
    body = source["content"]
    if match := MARKDOWN_FRONTMATTER.match(body):
        try:
            _frontmatter(match.group(1))
        except ValueError as exc:
            raise WorkspaceCommandError(f"Unable to use /{name}: {exc}") from exc
        body = body[match.end():]
    if _ARGUMENTS in body:
        body = body.replace(_ARGUMENTS, arguments)
    elif arguments:
        body = body.rstrip("\r\n") + "\n\n" + arguments
    if not body.strip():
        raise WorkspaceCommandError(f"/{name} requires arguments to produce a prompt.")
    return body
