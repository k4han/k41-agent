"""Shared operation engine executed on the host or inside a sandbox."""

from __future__ import annotations

import asyncio
from typing import Any

from agent.modules.tools.runtime.contracts import CodingError, InvocationContext, RuntimeResult as ToolResult
from agent.modules.tools.builtin.file.names import FILE_TOOLS
from agent.modules.tools.runtime.paths import comparable_path
from agent.modules.tools.runtime.storage import digest
from agent.modules.tools.runtime.shell_guard import check_command_blocked


class CodingEngine:
    async def resolve_process_secrets(self, context: InvocationContext, *, command: str = "") -> dict[str, str]:
        return {}

    async def prepare(self, name: str, values: dict[str, Any], context: InvocationContext) -> None:
        if name in FILE_TOOLS:
            self.files.prepare(name, values, context)
            if name in {"grep", "glob"}:
                base = self.permissions.resolve_path(context, values.get("path", ""), "read", authorize=False)
                self.permissions.assert_allowed(context, name, values["pattern"], root=str(base), include=values.get("include"))
                candidates, _ = await asyncio.to_thread(self.files.search_entries, name, base, values, context)
                for index, candidate in enumerate(candidates, 1):
                    self.permissions.assert_allowed(context, "read", str(candidate.resolved))
                    # Approval interrupts stay on this task; large scans must
                    # still let other conversations and cancellations run.
                    if index % 64 == 0:
                        await asyncio.sleep(0)
        elif name == "bash":
            command = values["command"]
            blocked, reason = check_command_blocked(command)
            if blocked:
                raise CodingError("permission_denied", f"Blocked dangerous command: {reason}")
            cwd = self.permissions.resolve_path(context, values.get("workdir") or ".", "shell", authorize=False)
            if not comparable_path(cwd).is_relative_to(comparable_path(context.workspace)) and not self.permissions.is_skill_path(context, cwd):
                self.permissions.assert_allowed(context, "external_directory", str(cwd))
            self.permissions.assert_allowed(context, "shell", command, shell=self.shell, workdir=str(cwd))
            if not cwd.is_dir():
                raise CodingError("invalid_input", f"Working directory is not a directory: {cwd}")
        else:
            self.processes.get(context, values["process_id"])
            metadata = {"input_hash": digest(values["text"])} if name == "write_process_input" else {}
            self.permissions.assert_allowed(context, name, values["process_id"], **metadata)

    async def execute(self, name: str, values: dict[str, Any], context: InvocationContext,
                      *, show_in_terminal: bool = False) -> ToolResult:
        if name in FILE_TOOLS:
            return await self.files.execute(name, values, context)
        if name == "bash":
            cwd = self.permissions.resolve_path(context, values.get("workdir") or ".", "shell", authorize=False)
            if not comparable_path(cwd).is_relative_to(comparable_path(context.workspace)) and not self.permissions.is_skill_path(context, cwd):
                self.permissions.assert_allowed(context, "external_directory", str(cwd), allow_interrupt=False)
            self.permissions.assert_allowed(context, "shell", values["command"], shell=self.shell,
                                            workdir=str(cwd), allow_interrupt=False)
            secrets = await self.resolve_process_secrets(context, command=values["command"])
            options = {}
            if values.get("tty"):
                options["tty"] = True
            if show_in_terminal:
                options["show_in_terminal"] = True
            job = await self.processes.start(context, values["command"], cwd, values["timeout_seconds"], self.shell,
                                             execution_secrets=secrets, **options)
            try:
                return await self.processes.observe(job, yield_time_ms=values["yield_time_ms"], preview=True)
            except asyncio.CancelledError:
                await self.processes.stop(job)
                raise
        job = self.processes.get(context, values["process_id"])
        if name == "write_process_input":
            await self.processes.send(job, values["text"])
        elif name == "stop_process":
            await self.processes.stop(job)
        result = await self.processes.observe(job, cursor=values.get("cursor", 0), yield_time_ms=values.get("yield_time_ms", 0))
        if name == "stop_process" and result.error is not None and result.error.code == "cancelled":
            # Cancellation is the expected process outcome of a successful stop.
            result.status = "success"
            result.error = None
        return result

