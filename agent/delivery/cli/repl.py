"""Interactive chat REPL for the Kai agent CLI."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory
from prompt_toolkit.styles import Style
from rich.console import Console

from agent.bootstrap.event_loop import get_event_loop_factory
from agent.delivery.cli.commands import (
    COMMANDS,
    COMMANDS_ORDER,
    dispatch_slash_command,
    parse_slash_command,
)
from agent.delivery.cli.runtime import CLIRuntime
from agent.delivery.cli.session import CLISession
from agent.delivery.cli.tool_summary import format_tool_group_summary, tool_diff_lines
from agent.modules.agent_runtime import run_agent_stream
from agent.modules.workspaces import parse_workspace_command
from agent.shared.infrastructure.errors import WorkspaceCommandError

logger = logging.getLogger(__name__)

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

console = Console()

_HISTORY_FILE = os.path.join(os.path.expanduser("~"), ".k41-agent", ".cli_history")

_PROMPT_STYLE = Style.from_dict({
    "prompt": "bold cyan",
    "agent": "dim cyan",
})


class SlashCommandCompleter(Completer):
    """Autocomplete for slash commands."""

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/"):
            return
        word = text[1:]
        for spec in COMMANDS_ORDER:
            if spec.name.startswith(word):
                yield Completion(
                    spec.name,
                    start_position=-len(word),
                    display_meta=spec.summary,
                )


def _get_prompt(session: CLISession) -> list[tuple[str, str]]:
    if session.agent_name and session.agent_name != "default":
        return [
            ("class:agent", f"{session.agent_name} "),
            ("class:prompt", "❯ "),
        ]
    return [("class:prompt", "❯ ")]


def _print_tool_diff(name: str | None, content: object) -> None:
    if name not in {"edit", "write"} or not isinstance(content, str):
        return
    lines = tool_diff_lines(content)
    if lines is None:
        return
    for text, style in lines:
        console.print(text, style=style, markup=False, soft_wrap=True)


def _print_welcome_banner(session: CLISession) -> None:
    short_thread = session.thread_id
    if "_" in short_thread:
        parts = short_thread.split("_")
        short_thread = parts[-1]
    console.print(
        f"\n[bold]kai[/bold] [dim]› session {short_thread} · agent:[/dim] [green]{session.agent_name}[/green]"
    )
    console.print(
        "[dim]Type a message to chat, /help for commands, /quit to exit.[/dim]\n"
    )


async def _stream_agent_response(session: CLISession, user_input: str, *, workspace_command: bool = False) -> None:
    last_text = ""
    tools: list[dict[str, Any]] = []
    try:
        async for event in run_agent_stream(
            user_input=user_input,
            thread_id=session.thread_id,
            usage_context={"platform": "cli", "user_id": "local", "channel_id": session.channel_id},
            agent_name=session.agent_name,
            **({"workspace_command_mode": "cli"} if workspace_command else {}),
        ):
            event_type = event.get("type")
            if event_type == "tool_call":
                name = event.get("name", "?")
                args = event.get("args")
                tool_id = event.get("id")
                tools.append({"id": tool_id, "name": name, "args": args, "result": None})
                if args:
                    console.print(f"  [dim]·[/dim] [cyan]tool[/cyan] [dim]{name}({args})[/dim]")
                else:
                    console.print(f"  [dim]·[/dim] [cyan]tool[/cyan] [dim]{name}[/dim]")
            elif event_type == "tool_result":
                tool_call_id = event.get("tool_call_id")
                tool_name = event.get("name")
                content = event.get("content")
                status = event.get("status")
                for t in reversed(tools):
                    if (tool_call_id and t.get("id") == tool_call_id) or (
                        not tool_call_id and t.get("result") is None and t.get("name") == tool_name
                    ):
                        t["result"] = content
                        if status:
                            t["status"] = status
                        _print_tool_diff(tool_name, content)
                        break
            elif event_type == "final":
                content = event.get("content", "")
                if content:
                    last_text = content
    except WorkspaceCommandError as exc:
        console.print(f"[bold red]✖[/bold red] {exc}")
        return
    except Exception as exc:
        logger.exception("Agent run failed")
        message = str(exc)
        if "No providers configured" in message or "No enabled providers" in message:
            console.print(f"  [bold red]✖[/bold red] [red]{exc}[/red]\n")
            console.print(
                "  [yellow]Chưa cấu hình LLM provider.[/yellow]\n"
                "  Hãy mở Dashboard [cyan]/dashboard -> Settings -> Providers[/cyan] để thêm provider,\n"
                "  hoặc cấu hình [cyan]llm.providers.<name>.api_key[/cyan] và [cyan]llm.default_model[/cyan] trong runtime settings.\n"
                "  Sau đó chạy lại [cyan]k41 cli[/cyan].\n"
            )
        else:
            console.print(f"  [bold red]✖[/bold red] [red]{exc}[/red]\n")
        return

    if tools:
        summary = format_tool_group_summary(tools, running=False)
        console.print(f"  {summary.rich_markup}")

    if last_text:
        from rich.markdown import Markdown

        console.print()
        console.print(Markdown(last_text))
        console.print()
    else:
        console.print("[dim](no response)[/dim]\n")


async def _chat_loop(session: CLISession) -> None:
    _print_welcome_banner(session)

    history = FileHistory(_HISTORY_FILE)
    completer = SlashCommandCompleter()
    prompt_session = PromptSession(
        history=history,
        completer=completer,
        style=_PROMPT_STYLE,
        complete_while_typing=True,
    )

    while True:
        prompt_text = _get_prompt(session)
        try:
            line = await asyncio.to_thread(
                prompt_session.prompt,
                prompt_text,
            )
        except (KeyboardInterrupt, EOFError):
            console.print()
            return

        if not line.strip():
            continue

        parsed = parse_slash_command(line)
        if parsed is not None:
            name, args = parsed
            if name == "skill":
                await _stream_agent_response(session, line)
                continue
            if name not in COMMANDS and parse_workspace_command(line) is not None:
                await _stream_agent_response(session, line, workspace_command=True)
                continue
            should_continue = await dispatch_slash_command(session, name, args)
            if not should_continue:
                return
            continue

        await _stream_agent_response(session, line)


async def _run_repl_async(runtime: CLIRuntime | None = None) -> None:
    runtime = runtime or CLIRuntime()
    session = CLISession()
    await runtime.startup()
    try:
        await _chat_loop(session)
    finally:
        await runtime.shutdown()


def run_repl() -> None:
    """Synchronous entrypoint suitable for CLI command wiring."""
    try:
        runtime = CLIRuntime()
        loop_factory = get_event_loop_factory(runtime.container.database_type)
        asyncio.run(_run_repl_async(runtime), loop_factory=loop_factory)
    except KeyboardInterrupt:
        pass


__all__ = ["run_repl"]
