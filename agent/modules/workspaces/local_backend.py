from __future__ import annotations

import asyncio
import os
import re
import subprocess
import time
from collections.abc import AsyncIterator
from typing import Any

import anyio

from agent.modules.tools import build_safe_env, resolve_safe_path
from agent.modules.workspaces.backends import CommandResult
from agent.modules.workspaces.constants import (
    IGNORED_DIR_NAMES,
    MAX_FILE_BYTES,
    MAX_GLOB_RESULTS,
)
from agent.modules.workspaces.refs import WorkspaceRef
from agent.modules.workspaces.search_utils import (
    clamp_grep_results,
    compile_glob_pattern,
    match_glob_path,
    match_include_pattern,
)
from agent.modules.workspaces.service import (
    create_workspace_directory,
    create_workspace_file,
    delete_workspace_entry,
    get_workspace_changes,
    get_workspace_diff,
    get_workspace_file,
    list_workspace_tree,
    rename_workspace_entry,
    resolve_workspace_root,
)
from agent.shared.infrastructure.subprocess_utils import hidden_subprocess_kwargs

MAX_LIST_FILES_ENTRIES = 5000
GIT_STATUS_CACHE_TTL = 2.0
HARD_MAX_TIMEOUT = 300
HARD_MAX_OUTPUT_CHARS = 200_000
HARD_MIN_OUTPUT_CHARS = 1024


def _clamp_timeout(value: int | float) -> int:
    try:
        v = int(float(value))
    except Exception:
        return 30
    return max(1, min(v, HARD_MAX_TIMEOUT))


def _clamp_max_output(value: int | None) -> int | None:
    if value is None:
        return None
    try:
        v = int(value)
    except Exception:
        return None
    return max(HARD_MIN_OUTPUT_CHARS, min(v, HARD_MAX_OUTPUT_CHARS))


def _truncate_tail(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    truncated = len(text) - max_chars
    return f"[...truncated {truncated} characters...]\n{text[-max_chars:]}", True


def create_local_backend(ref: WorkspaceRef, *, thread_id: str | None = None) -> "LocalWorkspaceBackend":
    """Factory used by ``WorkspaceBackendDescriptor.backend_factory_loader``."""
    del thread_id
    return LocalWorkspaceBackend(ref)


class LocalWorkspaceBackend:
    """Workspace backend backed by the host filesystem."""

    def __init__(self, ref: WorkspaceRef) -> None:
        if ref.backend != "local":
            raise ValueError(f"Unsupported workspace backend: {ref.backend}")
        self.ref = ref
        self.root = resolve_workspace_root(ref.locator)
        self._git_status_cache_ts: float = 0.0
        self._git_status_cache: dict[str, dict[str, Any]] | None = None

    async def list_dir(self, path: str = "") -> str:
        target = resolve_safe_path(str(self.root), path or ".")
        entries: list[str] = []
        truncated = False
        try:
            for entry in sorted(os.listdir(target)):
                if len(entries) >= MAX_LIST_FILES_ENTRIES:
                    truncated = True
                    break
                full_path = os.path.join(target, entry)
                if os.path.isdir(full_path):
                    entries.append(f"{entry}/")
                else:
                    entries.append(entry)
        except FileNotFoundError:
            return "(Directory not found)"
        if not entries:
            return "(Empty directory)"
        output = "\n".join(entries)
        if truncated:
            output += f"\n...[truncated at {MAX_LIST_FILES_ENTRIES} entries]"
        return output

    async def read_text(self, file_path: str) -> str:
        full_path = resolve_safe_path(str(self.root), file_path)
        with open(full_path, "r", encoding="utf-8", errors="replace") as file_handle:
            return file_handle.read()

    async def read_bytes(self, file_path: str) -> bytes:
        full_path = resolve_safe_path(str(self.root), file_path)
        with open(full_path, "rb") as file_handle:
            return file_handle.read()

    async def stream_bytes(self, file_path: str, *, chunk_size: int = 64 * 1024) -> AsyncIterator[bytes]:
        full_path = resolve_safe_path(str(self.root), file_path)
        async with await anyio.open_file(full_path, "rb") as file_handle:
            while chunk := await file_handle.read(chunk_size):
                yield chunk

    async def write_text(self, file_path: str, content: str, *, append: bool = False) -> str:
        full_path = resolve_safe_path(str(self.root), file_path)
        parent = os.path.dirname(full_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if append:
            with open(full_path, "a", encoding="utf-8") as file_handle:
                file_handle.write(content)
            return f"[OK] Wrote file: {file_path}"
        write_target = os.path.realpath(full_path) if os.path.islink(full_path) else full_path
        try:
            mode = os.stat(write_target).st_mode & 0o7777
        except OSError:
            mode = None
        tmp_path = f"{write_target}.{os.getpid()}.{time.time_ns()}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as file_handle:
                file_handle.write(content)
            if mode is not None:
                os.chmod(tmp_path, mode)
            os.replace(tmp_path, write_target)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        return f"[OK] Wrote file: {file_path}"

    async def write_bytes(self, file_path: str, content: bytes) -> str:
        from pathlib import Path
        import uuid

        target = Path(resolve_safe_path(str(self.root), file_path))
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.parent / (".skill-write-" + uuid.uuid4().hex)
        try:
            temporary.write_bytes(content)
            if target.exists():
                os.chmod(temporary, target.stat().st_mode & 0o777)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        return f"[OK] Wrote file: {file_path}"

    async def tree_page(self, path: str, *, offset: int = 0, limit: int = 500) -> dict[str, Any]:
        from agent.modules.skills import WorkspacePackageIO

        return await WorkspacePackageIO(self.ref).operation("tree", path, offset=offset, limit=limit)

    async def glob(
        self,
        pattern: str,
        *,
        path: str = "",
        include_dirs: bool = False,
    ) -> str:
        if not pattern:
            raise ValueError("Glob pattern must not be empty.")

        base = resolve_safe_path(str(self.root), path or ".")
        if not os.path.isdir(base):
            return "(Directory not found)"

        pattern_regex = compile_glob_pattern(pattern)

        matches: list[str] = []
        truncated = False

        for current_root, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIR_NAMES)
            entries: list[tuple[str, bool]] = [(d, True) for d in dirs]
            entries.extend((f, False) for f in files)
            for name, is_dir in sorted(
                entries, key=lambda item: (not item[1], item[0].lower())
            ):
                if not include_dirs and is_dir:
                    continue
                full_path = os.path.join(current_root, name)
                candidate_rel = os.path.relpath(full_path, str(self.root)).replace(
                    os.sep, "/"
                )
                candidate_sub_rel = os.path.relpath(full_path, base).replace(
                    os.sep, "/"
                )
                if match_glob_path(
                    pattern_regex, candidate_rel, candidate_sub_rel, is_dir
                ):
                    matches.append(f"{candidate_rel}/" if is_dir else candidate_rel)
                    if len(matches) >= MAX_GLOB_RESULTS:
                        truncated = True
                        break
            if truncated:
                break

        if not matches:
            return "(No matches)"
        output = "\n".join(matches)
        if truncated:
            output += f"\n...[truncated at {MAX_GLOB_RESULTS} results]"
        return output

    async def grep(
        self,
        pattern: str,
        *,
        path: str = "",
        include: str | None = None,
        case_insensitive: bool = False,
        max_results: int = 100,
    ) -> str:
        from agent.modules.tools import TextCapture

        if not pattern:
            raise ValueError("Grep pattern must not be empty.")
        effective_max = clamp_grep_results(max_results)
        regex_flags = re.MULTILINE | (re.IGNORECASE if case_insensitive else 0)
        try:
            compiled = re.compile(pattern, regex_flags)
        except re.error:
            compiled = re.compile(re.escape(pattern), regex_flags)

        base = resolve_safe_path(str(self.root), path or ".")
        if not os.path.isdir(base):
            return "(Directory not found)"

        capture = TextCapture()
        result_count = 0
        truncated = False
        file_count = 0

        for current_root, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIR_NAMES)
            for filename in sorted(files):
                if not match_include_pattern(filename, include):
                    continue
                full_path = os.path.join(current_root, filename)
                rel_path = os.path.relpath(full_path, str(self.root)).replace(
                    os.sep, "/"
                )
                try:
                    file_size = os.path.getsize(full_path)
                except OSError:
                    continue
                if file_size > MAX_FILE_BYTES:
                    continue
                try:
                    file_handle = open(
                        full_path,
                        "r",
                        encoding="utf-8",
                        errors="replace",
                    )
                except OSError:
                    continue
                file_count += 1
                with file_handle:
                    for line_no, raw_line in enumerate(file_handle, start=1):
                        line = raw_line.rstrip("\r\n")
                        if compiled.search(line):
                            capture.append_line(f"{rel_path}:{line_no}: {line}")
                            result_count += 1
                            if result_count >= effective_max or capture.truncated:
                                truncated = result_count >= effective_max
                                break
                if truncated or capture.truncated:
                    break
            if truncated or capture.truncated:
                break

        if not result_count:
            return f"(No matches in {file_count} files)"
        header = f"[Matches in {file_count} file(s)]"
        output = header + "\n" + capture.content()
        if truncated:
            output += f"\n...[truncated at {effective_max} results]"
        return output

    async def execute(
        self,
        command: str,
        *,
        timeout: int = 30,
        max_output_chars: int | None = None,
    ) -> CommandResult:
        from agent.modules.tools import CodingError, get_coding_service
        from agent.modules.agent_runtime import current_thread_id_var
        from agent.modules.tools import invocation_context
        from types import SimpleNamespace

        service = get_coding_service()
        context = invocation_context(SimpleNamespace(
            context={"workspace": self.ref},
            config={"configurable": {"thread_id": current_thread_id_var.get() or ""}},
        ))
        values = {"command": command, "workdir": str(self.root),
                  "timeout_seconds": _clamp_timeout(timeout), "yield_time_ms": 30000}
        try:
            await service.prepare("bash", values, context)
            result = await service.execute("bash", values, context)
            job = service.processes.get(context, result.data["process_id"])
            try:
                await job.finished.wait()
            except BaseException:
                await service.processes.stop(job)
                raise
            output = await asyncio.to_thread(job.retained_plain)
            limit = _clamp_max_output(max_output_chars)
            output, truncated = _truncate_tail(output, limit) if limit is not None else (output, False)
            if job.status in {"timeout", "cancelled"}:
                output += f"\n[error] Process {job.status}."
            return CommandResult(output=output, exit_code=job.process.poll(),
                                 truncated=truncated or job.capture_truncated)
        except CodingError as exc:
            return CommandResult(output=f"[error] {exc.code}: {exc}", exit_code=1)

    async def tree(self, path: str | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(
            list_workspace_tree, working_dir=str(self.root), path=path,
        )

    async def file(self, path: str) -> dict[str, Any]:
        return get_workspace_file(working_dir=str(self.root), path=path)

    async def changes(self) -> dict[str, Any]:
        result = await asyncio.to_thread(get_workspace_changes, str(self.root))
        changes = result.get("changes", [])
        status_by_path: dict[str, dict[str, Any]] = {}
        for change in changes:
            path = change.get("path", "")
            if path:
                status_by_path[path] = change
        self._git_status_cache = status_by_path
        self._git_status_cache_ts = time.monotonic()
        return result

    async def diff(self, path: str, *, mode: str = "all") -> dict[str, Any]:
        cached_status = self._git_status_cache
        if cached_status is not None:
            elapsed = time.monotonic() - self._git_status_cache_ts
            if elapsed > GIT_STATUS_CACHE_TTL:
                cached_status = None
        return await asyncio.to_thread(
            get_workspace_diff,
            working_dir=str(self.root),
            path=path,
            cached_status=cached_status,
            mode=mode,
        )

    async def rename(self, *, path: str, new_name: str) -> dict[str, Any]:
        return rename_workspace_entry(
            working_dir=str(self.root),
            path=path,
            new_name=new_name,
        )

    async def delete(self, *, path: str) -> dict[str, Any]:
        return delete_workspace_entry(working_dir=str(self.root), path=path)

    async def create_file(self, *, path: str, content: str = "") -> dict[str, Any]:
        return create_workspace_file(
            working_dir=str(self.root),
            path=path,
            content=content,
        )

    async def create_directory(self, *, path: str) -> dict[str, Any]:
        return create_workspace_directory(working_dir=str(self.root), path=path)


__all__ = ["LocalWorkspaceBackend", "create_local_backend"]
