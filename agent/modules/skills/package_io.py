"""Workspace transport for portable skill package operations."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from pathlib import Path, PurePosixPath, PureWindowsPath
import shlex
import time
import uuid

from agent.modules.skills.package_worker import run_operation
from agent.modules.workspaces import WorkspaceUnavailableError, get_workspace_file_io, resolve_workspace_ref

logger = logging.getLogger(__name__)
_READ_OPERATIONS = frozenset({
    "scan", "read", "resources", "tree", "archive", "versions", "markdown_commands", "markdown_documents",
})


class WorkspacePackageIO:
    def __init__(self, workspace, *, thread_id: str | None = None, boundary: str | None = None,
                 execution: bool = False, inspection: bool = False):
        self.ref = resolve_workspace_ref(workspace)
        self.thread_id = thread_id
        self.boundary = boundary
        self.project_managed = False
        self.execution = execution
        self.inspection = inspection

    async def operation(self, op: str, path: str = "", **kwargs) -> dict:
        from agent.modules.projects import get_project_workspace_service, ProjectWorkspaceError
        projects = get_project_workspace_service()
        binding = await projects.find_binding(self.ref, thread_id=self.thread_id)
        if self.inspection:
            from agent.modules.workspaces.host_mirror import workspace_is_running

            if op not in _READ_OPERATIONS:
                raise ValueError("Workspace inspection supports read operations only.")
            if binding is not None:
                self.ref = binding.execution
            kwargs["require_existing_workspace"] = True
            if await workspace_is_running(self.ref):
                try:
                    return await self._operation(op, path, **kwargs)
                except (WorkspaceUnavailableError, NotADirectoryError, TimeoutError, ConnectionError):
                    if binding is None:
                        raise
            if binding is not None:
                return await self._saved_operation(projects, binding, op, path, **kwargs)
            raise WorkspaceUnavailableError("Workspace is unavailable.")
        if binding is None:
            return await self._operation(op, path, **kwargs)
        self.project_managed = True
        self.ref = binding.execution
        mutations = {"write", "mkdir", "delete", "rename", "rename_package", "install"}
        if op in _READ_OPERATIONS and not self.execution:
            kwargs["require_existing_workspace"] = True
            if self.ref.backend != "local":
                return await self._saved_operation(projects, binding, op, path, **kwargs)
            try:
                return await self._operation(op, path, **kwargs)
            except (WorkspaceUnavailableError, NotADirectoryError):
                return await self._saved_operation(projects, binding, op, path, **kwargs)
        binding = await projects.ensure(binding.project_id, binding.project_workspace_id, recover=True)
        self.ref = binding.execution
        if op not in mutations:
            return await self._operation(op, path, **kwargs)
        async with projects.mutation(binding.project_id, binding.project_workspace_id, generation=binding.runtime_generation):
            try:
                result = await self._operation(op, path, **kwargs)
            except BaseException:
                try:
                    await projects._checkpoint(binding.project_id, binding.project_workspace_id, binding.runtime_generation)
                except Exception:
                    pass
                raise
            try:
                result["persistence"] = await projects._checkpoint(binding.project_id, binding.project_workspace_id,
                                                                   binding.runtime_generation)
            except ProjectWorkspaceError as exc:
                result["persistence"] = {"status": "error", "saved": False, "message": str(exc)}
            return result

    async def _saved_operation(self, projects, binding, op, path, **kwargs):
        if op == "read" and self.boundary is None:
            raw = str(path).replace("\\", "/")
            logical = PurePosixPath(raw)
            if logical.is_absolute() or PureWindowsPath(raw).drive or ".." in logical.parts or ":" in raw or "\x00" in raw or str(logical) == ".":
                raise ValueError("Path escapes the package root.")
            try:
                content, metadata = await projects.read_saved(binding.project_id, logical.as_posix(), binding.project_workspace_id,
                    max_bytes=kwargs.get("limits", {}).get("max_file_bytes", 64 * 1024 * 1024))
            except FileNotFoundError:
                pass  # Materialized reads also support internal symlinks.
            else:
                return {"data": base64.b64encode(content).decode(), "version": hashlib.sha256(content).hexdigest(),
                        "size": len(content), **metadata}
        async with projects.saved_view(binding.project_id, binding.project_workspace_id) as view:
            original = self.ref
            self.ref = view
            try:
                result = await self._operation(op, path, **kwargs)
                result["saved_revision"] = view.metadata["saved_revision"]
                result["last_saved_at"] = view.metadata["last_saved_at"]
                return result
            finally:
                self.ref = original

    async def _operation(self, op: str, path: str = "", **kwargs) -> dict:
        from agent.shared.config import get_config_service

        config = get_config_service()
        limits = {key: config.get_int(f"skills.{key}", default) for key, default in {
            "max_files": 10_000, "max_bytes": 128 * 1024 * 1024, "max_file_bytes": 64 * 1024 * 1024,
        }.items()}
        request = {"op": op, "path": path, "limits": limits, "boundary": self.boundary, **kwargs}
        started = time.monotonic()
        if self.ref.backend == "local":
            result = await asyncio.to_thread(run_operation, self.ref.locator, request)
        else:
            from agent.modules.workspaces import create_workspace_runtime_backend as _create_workspace_runtime_backend
            if self.inspection:
                ref = self.ref.model_copy(update={"metadata": {**self.ref.metadata, "_require_running": True}})
                backend = await _create_workspace_runtime_backend(ref)
            elif self.project_managed:
                backend = await _create_workspace_runtime_backend(self.ref)
            else:
                backend = await get_workspace_file_io(self.ref, thread_id=self.thread_id)
            self.ref = backend.ref
            root = str(self.ref.metadata.get("root") or getattr(backend, "root", ""))
            if request.get("require_existing_workspace"):
                check = await backend.execute(f"test -d {shlex.quote(root)}", timeout=10, max_output_chars=1024)
                if check.exit_code != 0:
                    raise WorkspaceUnavailableError("Project workspace is unavailable.")
            worker = Path(__file__).with_name("package_worker.py").read_bytes()
            generation = hashlib.sha256(worker).hexdigest()[:16]
            prefix = f".k41-agent/package-runtime/{uuid.uuid4().hex}"
            worker_path = f".k41-agent/package-runtime/worker-{generation}.py"
            await backend.write_bytes(worker_path, worker)
            self.ref = backend.ref
            root = str(self.ref.metadata.get("root") or getattr(backend, "root", ""))
            await backend.write_bytes(prefix + ".request", json.dumps({"workspace": root, "request": request}).encode())
            command = "python3 " + " ".join(shlex.quote(f"{root}/{item}") for item in
                                               (worker_path, prefix + ".request", prefix + ".response"))
            executed = await backend.execute(command, timeout=120, max_output_chars=1024)
            if executed.exit_code not in (0, None):
                raise RuntimeError(f"Skill package transport failed: {executed.output}")
            response = json.loads(await backend.read_bytes(prefix + ".response"))
            self.ref = backend.ref
            cleanup = "rm -f -- " + " ".join(shlex.quote(f"{root}/{prefix}{suffix}") for suffix in (".request", ".response"))
            try:
                await backend.execute(cleanup, timeout=10)
            except Exception:
                logger.debug("Could not clean up skill package transport artifacts", exc_info=True)
            if "error" in response:
                error = response["error"]
                exception = {"FileNotFoundError": FileNotFoundError, "FileExistsError": FileExistsError,
                             "ValueError": ValueError, "BadZipFile": ValueError, "PermissionError": PermissionError,
                             "NotADirectoryError": NotADirectoryError}.get(error["type"], RuntimeError)
                raise exception(error["message"])
            result = response["result"]
        logger.info("Skill package operation=%s backend=%s duration_seconds=%.3f cache_reused=%d", op, self.ref.backend,
                    time.monotonic() - started, result.get("reused", 0))
        return result

    async def archive(self, path: str) -> tuple[bytes, str]:
        result = await self.operation("archive", path)
        return base64.b64decode(result["data"]), result["version"]

    async def read(self, path: str) -> tuple[bytes, dict]:
        result = await self.operation("read", path)
        return base64.b64decode(result.pop("data")), result

    async def write(self, path: str, data: bytes, *, expected_version: str | None = None, mode: int = 0o644) -> dict:
        return await self.operation("write", path, data=base64.b64encode(data).decode(), expected_version=expected_version, mode=mode)

    async def install(self, packages: list[tuple[str, bytes]], *, overwrite=False, reuse=False, expected_versions=None, manifest=None) -> dict:
        return await self.operation("install", packages=[{"path": path, "data": base64.b64encode(data).decode()}
                                                        for path, data in packages], overwrite=overwrite, reuse=reuse,
                                    **({"expected_versions": expected_versions} if expected_versions is not None else {}),
                                    **({"manifest": manifest} if manifest is not None else {}))
