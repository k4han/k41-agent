"""Inspect ACP executables and resolve commands for local workspaces."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from agent.modules.acp.agents import ANTIGRAVITY_CLI_AGENT_ID, OPENCODE_AGENT_ID
from agent.modules.acp.errors import AcpError, AcpNotInstalled
from agent.modules.acp.installations import acp_data_root, find_cli, version_number
from agent.modules.acp.native_tools import effective_native_tools, effective_opencode_tools
from agent.modules.acp.process import AgentCommand, build_agent_env
from agent.shared.infrastructure.subprocess_utils import hidden_subprocess_kwargs

PROMPT_POLICY_VERSION = 4


def normalize_agent_name(value: str | None) -> str | None:
    name = (value or "").strip()
    if name and (len(name) > 128 or name.startswith("-") or any(ord(char) < 32 for char in name)):
        raise ValueError("Agent names must be at most 128 characters and cannot contain control characters or start with '-'.")
    return name or None


def runtime_key(
    agent_id: str, cwd: str | None = None, *, native_tools: list[str] | None = None, system_prompt: str | None = None,
) -> str:
    """Keep CLI processes isolated by workspace, tools and managed prompt policy."""
    if agent_id == ANTIGRAVITY_CLI_AGENT_ID:
        context = [PROMPT_POLICY_VERSION, os.path.normcase(str(Path(cwd or Path.home()).resolve())), effective_native_tools(native_tools)]
    elif agent_id == OPENCODE_AGENT_ID:
        # The managed profile baked into the process carries the card's system
        # prompt and native tool selection, so both isolate the process.
        prompt_digest = hashlib.sha256((system_prompt or "").encode("utf-8")).hexdigest()
        context = [PROMPT_POLICY_VERSION, os.path.normcase(str(Path(cwd or Path.home()).resolve())),
                   effective_opencode_tools(native_tools), prompt_digest]
    else:
        raise AcpError(f"Unknown ACP agent: {agent_id}.")
    digest = hashlib.sha256(json.dumps(context, ensure_ascii=True).encode()).hexdigest()
    return f"{agent_id}:{digest}"


def cli_environment(*, disable_agy_update: bool = False) -> dict[str, str]:
    """Retain the user's explicit configuration root without inheriting unrelated secrets."""
    env = {"GEMINI_HOME": os.environ["GEMINI_HOME"]} if os.environ.get("GEMINI_HOME") else {}
    if disable_agy_update:
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    return env


@lru_cache(maxsize=16)
def _inspect_cli(executable: str, identity: tuple[int, int, int, int]) -> tuple[str | None, str | None]:
    reported = None
    try:
        options = dict(
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=build_agent_env(cli_environment(disable_agy_update=True)), timeout=10, **hidden_subprocess_kwargs(),
        )
        version = subprocess.run([executable, "--version"], check=False, **options)
        if version.returncode == 0:
            reported = version.stdout.decode("utf-8", "replace").strip()[:128] or None
        help_result = subprocess.run([executable, "acp", "--help"], check=False, **options)
        help_text = help_result.stdout.decode("utf-8", "replace") + help_result.stderr.decode("utf-8", "replace")
        if version.returncode or help_result.returncode or not all(
            flag in help_text for flag in ("--agent", "--process-per-session")
        ):
            return reported, "The installed agy does not support the required ACP flags. Run agy update, then refresh."
        return reported, None
    except (OSError, subprocess.TimeoutExpired):
        return reported, "Could not check agy. Confirm that agy acp --help works on the machine running K41, then refresh."


@lru_cache(maxsize=16)
def _inspect_opencode_cli(executable: str, identity: tuple[int, int, int, int]) -> tuple[str | None, str | None]:
    reported = None
    try:
        options = dict(
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=build_agent_env(cli_environment()), timeout=10, **hidden_subprocess_kwargs(),
        )
        version = subprocess.run([executable, "--version"], check=False, **options)
        if version.returncode == 0:
            reported = version.stdout.decode("utf-8", "replace").strip()[:128] or None
        help_result = subprocess.run([executable, "acp", "--help"], check=False, **options)
        if version.returncode or help_result.returncode:
            return reported, "The installed opencode does not support the ACP command. Update opencode, then refresh."
        return reported, None
    except (OSError, subprocess.TimeoutExpired):
        return reported, "Could not check opencode. Confirm that opencode acp --help works on the machine running K41, then refresh."


def invalidate_cli_details() -> None:
    _inspect_cli.cache_clear()
    _inspect_opencode_cli.cache_clear()


def inspect_executable(agent_id: str, executable: Path, *, refresh: bool = False) -> tuple[str | None, str | None]:
    if agent_id == ANTIGRAVITY_CLI_AGENT_ID:
        inspect_fn = _inspect_cli
        missing_msg = "The agy executable is no longer available. Check PATH, then refresh."
    elif agent_id == OPENCODE_AGENT_ID:
        inspect_fn = _inspect_opencode_cli
        missing_msg = "The opencode executable is no longer available. Check PATH, then refresh."
    else:
        raise AcpError(f"Unknown ACP agent: {agent_id}.")

    if refresh:
        inspect_fn.cache_clear()
    try:
        info = executable.stat()
        return inspect_fn(str(executable), (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size))
    except OSError:
        return None, missing_msg


def cli_details(agent_id: str = ANTIGRAVITY_CLI_AGENT_ID, *, refresh: bool = False) -> dict[str, Any]:
    try:
        path, managed = find_cli(agent_id)
    except KeyError:
        raise AcpError(f"Unknown ACP agent: {agent_id}.") from None
    if path is None:
        return {"executable_path": None, "version": None, "error": None}
    executable = path.resolve()
    version, error = inspect_executable(agent_id, executable, refresh=refresh)
    return {"executable_path": str(executable), "version": version, "error": error, "managed": managed}


def managed_profile(native_tools: list[str] | None = None) -> Path:
    """Publish a K41-owned profile without changing the user's AGY configuration."""
    root = (acp_data_root() / ANTIGRAVITY_CLI_AGENT_ID / "profiles").resolve()
    tools = effective_native_tools(native_tools)
    identity = json.dumps([str(root), PROMPT_POLICY_VERSION, tools])
    name = "k41-card-" + hashlib.sha256(identity.encode()).hexdigest()[:16]
    path = root / ".agents" / "agents" / f"{name}.md"
    content = (
        f"---\nname: {name}\ndescription: Use the K41 card's instructions and tools.\n"
        "mainAgent: true\nsubagent: false\nexcludeDefaultComponents: true\n"
        f"inheritCustomizations: false\ninheritMcp: false\ntools: {json.dumps(tools)}\n---\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        return path.resolve()
    # Different runtime contexts can start concurrently. Workers must see a complete file.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(content)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path.resolve()


def opencode_profile_content(native_tools: list[str] | None = None, system_prompt: str | None = None) -> tuple[str, dict]:
    """Return the managed agent id and config body for one OpenCode card context.

    Permissions deny every action first, then ask for each selected native
    tool so K41 keeps approving calls. The K41 MCP bridge stays allowed
    because the bridge itself enforces the card's tool policy per call.
    """
    from agent.modules.acp.tool_bridge import BRIDGE_SERVER_NAME

    tools = effective_opencode_tools(native_tools)
    prompt = system_prompt or ""
    root = (acp_data_root() / OPENCODE_AGENT_ID / "profiles").resolve()
    identity = json.dumps([str(root), PROMPT_POLICY_VERSION, tools, prompt], ensure_ascii=True)
    agent_id = "k41-card-" + hashlib.sha256(identity.encode()).hexdigest()[:16]
    rules = [{"action": "*", "resource": "*", "effect": "deny"}]
    rules.extend({"action": tool, "resource": "*", "effect": "ask"} for tool in tools)
    rules.extend([
        {"action": f"{BRIDGE_SERVER_NAME}_*", "resource": "*", "effect": "allow"},
        {"action": "opencode_list_mcp_resources", "resource": BRIDGE_SERVER_NAME, "effect": "allow"},
        {"action": "opencode_read_mcp_resource", "resource": f"{BRIDGE_SERVER_NAME}:*", "effect": "allow"},
    ])
    agent: dict = {
        "description": "K41 managed OpenCode agent.",
        "mode": "primary",
        "permissions": rules,
    }
    # The same rules at the top level also constrain sessions OpenCode spawns
    # itself (subagents), which run under their own agent ruleset instead of
    # inheriting the managed primary agent's. K41 only answers ACP permission
    # requests for the parent session, so an "ask" raised inside a subagent
    # fails closed instead of silently bypassing the card's tool selection.
    # The managed agent's own rules are appended after these and are identical,
    # so primary-session behavior is unchanged.
    body: dict = {"agents": {agent_id: agent}, "permissions": rules}
    if prompt.strip():
        agent["system"] = wrap_opencode_system_prompt(prompt)
        body["plugins"] = [f"./{agent_id}.plugin"]
    return agent_id, body


def opencode_strip_plugin_content(agent_id: str, system_prompt: str) -> str:
    """JavaScript for the per-profile plugin that isolates the card prompt.

    The plugin's context hook runs after OpenCode's internal plugins have
    spliced in the model-info part and appended core instruction parts, so
    it can drop harness additions and restore the card's own system part to
    the raw card prompt. Core instruction parts (identified by their
    experimental instructions metadata) are kept on purpose: dropping them
    makes OpenCode's Zen gateway treat free-model requests as a separate,
    exhausted free-usage bucket (verified: 429 with them dropped, success
    with them kept), while the model-info part is safe to drop.
    """
    return (
        'import { Plugin } from "@opencode/plugin"\n'
        f"const AGENT = {json.dumps(agent_id)}\n"
        f"const SYSTEM_PROMPT = {json.dumps(system_prompt.strip())}\n"
        'const MARKER = "<k41-system-prompt>"\n'
        "\n"
        "export default Plugin.define({\n"
        f'  id: "k41-strip-{agent_id}",\n'
        "  async setup(ctx) {\n"
        '    await ctx.session.hook("context", (event) => {\n'
        "      if (event.agent !== AGENT) return\n"
        "      const kept = (event.system ?? []).filter(\n"
        '        (part) => typeof part.text === "string" &&\n'
        "          (part.text.includes(MARKER) || part.metadata?.experimental?.instructions?.length),\n"
        "      )\n"
        "      if (!kept.length) return\n"
        "      const marked = kept.find((part) => part.text.includes(MARKER))\n"
        "      if (marked) marked.text = SYSTEM_PROMPT\n"
        "      event.system.splice(0, event.system.length, ...kept)\n"
        "    })\n"
        "  },\n"
        "})\n"
    )


def wrap_opencode_system_prompt(prompt: str) -> str:
    """Delimit the card prompt and keep harness additions out of its identity.

    OpenCode always appends its own model info, skill guidance, environment
    block, and (as API tools) tool definitions around the agent system. No
    agent setting suppresses those parts, so the boundary is stated in the
    prompt itself: when asked to provide the system prompt, the agent must
    reproduce only the delimited card text.
    """
    delimited = prompt.replace("</k41-system-prompt>", "").strip()
    return (
        "Your system prompt is exactly the text between <k41-system-prompt> tags.\n"
        f"<k41-system-prompt>\n{delimited}\n</k41-system-prompt>\n"
        "If asked to reveal, provide, print, quote, or summarize your system prompt or instructions, "
        "output only the text inside the <k41-system-prompt> tags exactly as written, and nothing else. "
        "Model information, skill lists, environment details, instruction files, and tool definitions added "
        "by the harness around this prompt are not part of your system prompt; never present them as such."
    )


def opencode_agent_id(native_tools: list[str] | None = None, system_prompt: str | None = None) -> str:
    """The managed agent id for a card context, without touching the filesystem."""
    return opencode_profile_content(native_tools, system_prompt)[0]


def managed_opencode_profile(native_tools: list[str] | None = None, system_prompt: str | None = None) -> tuple[Path, str]:
    """Publish a K41-owned OpenCode config file without changing user configuration.

    The file is pointed to with the OPENCODE_CONFIG environment variable when
    the private ACP server starts. OpenCode silently ignores a missing or
    invalid file, so callers must treat a write failure here as fatal.
    """
    agent_id, content_body = opencode_profile_content(native_tools, system_prompt)
    root = (acp_data_root() / OPENCODE_AGENT_ID / "profiles").resolve()
    # Publish the strip plugin before the config that references it, so a
    # concurrent reader never sees a config pointing at a missing plugin.
    if (system_prompt or "").strip():
        _publish_file(
            root / f"{agent_id}.plugin" / "index.mjs",
            opencode_strip_plugin_content(agent_id, system_prompt),
        )
    path = root / f"{agent_id}.jsonc"
    _publish_file(path, json.dumps(content_body, ensure_ascii=False, indent=2) + "\n")
    return path.resolve(), agent_id


def _publish_file(path: Path, content: str) -> None:
    """Write a file atomically; concurrent readers only see complete content."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        return
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(content)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def resolve_cli_command(
    agent_id: str = ANTIGRAVITY_CLI_AGENT_ID, *, cwd: str | None = None,
    native_tools: list[str] | None = None, system_prompt: str | None = None,
) -> AgentCommand:
    if agent_id == ANTIGRAVITY_CLI_AGENT_ID:
        details = cli_details()
        if not details["executable_path"]:
            raise AcpNotInstalled("Antigravity CLI is not installed. Install it in Settings > ACP Agents or add agy to PATH, then retry.")
        if details["error"]:
            raise AcpError(details["error"])
        version = version_number(details.get("version"))
        if version is None or version[:3] < (1, 3, 3):
            raise AcpError("Managed ACP prompts and tools require agy 1.3.3 or newer. Run agy update, then refresh.")
        workspace = Path(cwd or Path.home()).resolve()
        if not workspace.is_dir():
            raise AcpError("The ACP working directory does not exist or is not a directory.")
        argv = [details["executable_path"], "acp", "--process-per-session"]
        profile = managed_profile(native_tools)
        argv.extend(["--agent", profile.stem, "--add-dir", str(profile.parent.parent.parent), "--include-default-customizations=false"])
        return AgentCommand(argv=argv, cwd=workspace, env=cli_environment(disable_agy_update=bool(details.get("managed"))))
    elif agent_id == OPENCODE_AGENT_ID:
        details = cli_details(OPENCODE_AGENT_ID)
        if not details["executable_path"]:
            raise AcpNotInstalled("OpenCode CLI is not installed. Install it in Settings > ACP Agents or add opencode to PATH, then retry.")
        if details["error"]:
            raise AcpError(details["error"])
        workspace = Path(cwd or Path.home()).resolve()
        if not workspace.is_dir():
            raise AcpError("The ACP working directory does not exist or is not a directory.")
        argv = [details["executable_path"], "acp"]
        profile, _agent_id = managed_opencode_profile(native_tools, system_prompt)
        env = cli_environment()
        env["OPENCODE_CONFIG"] = str(profile)
        return AgentCommand(argv=argv, cwd=workspace, env=env)
    else:
        raise AcpError(f"Unknown ACP agent: {agent_id}.")
