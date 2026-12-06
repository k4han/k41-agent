"""Standard-library sandbox daemon and bounded RPC transport.

This module is shipped with the same operation engine used by local tools.
The application validates inputs and approves exact operation resources;
the worker checks those resources again at the actual filesystem access.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import sys
import time
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path

from agent.modules.tools.runtime.contracts import CodingError, InvocationContext, RuntimeError, RuntimeResult, permission_identity
from agent.modules.tools.builtin.file.engine import CodingEngine
from agent.modules.tools.builtin.file.files import FileService
from agent.modules.tools.builtin.file.names import PROCESS_TOOLS
from agent.modules.tools.runtime.paths import PathPermissions
from agent.modules.tools.builtin.file.processes import ProcessManager, resolve_shell
from agent.modules.tools.runtime.storage import OutputStore, atomic_json, digest
from agent.shared.thread_ids import resolve_thread_id, thread_id_aliases_var

MAX_REQUEST_BYTES = 64 * 1024 * 1024
MAX_INLINE_RESPONSE_BYTES = 32 * 1024
_rpc_timings = ContextVar("sandbox_rpc_timings", default=None)


@contextmanager
def measure_phase(name):
    started = time.monotonic()
    try:
        yield
    finally:
        timings = _rpc_timings.get()
        if timings is not None:
            timings[name] = timings.get(name, 0.0) + time.monotonic() - started


class WorkerPermissions(PathPermissions):
    def __init__(self, storage):
        self.storage = storage
        self.requests = {}
        self.authorized = None

    def assert_allowed(self, context, action, resource, *, allow_interrupt=True, grant_tool=None, **metadata):
        identity = permission_identity(action, resource, metadata)
        if self.authorized is not None and identity not in self.authorized:
            raise CodingError("permission_denied", "The resource changed after application authorization.")
        self.requests[identity] = {"action": action, "resource": resource, "metadata": metadata}
        if grant_tool is not None:
            self.requests[identity]["grant_tool"] = grant_tool


class WorkerEngine(CodingEngine):
    def __init__(self, storage, processes, *, authorized=None, execution_secrets=None):
        self.storage = storage
        self.permissions = WorkerPermissions(storage)
        self.permissions.authorized = authorized
        self.files = FileService(self.permissions)
        self.processes = processes
        self.shell = resolve_shell()
        self._execution_secrets = execution_secrets or {}

    async def resolve_process_secrets(self, context, *, command=""):
        return self._execution_secrets


class SandboxWorker:
    def __init__(self, output_root: Path, default_root: str):
        self.storage = OutputStore(output_root, remote_worker=True)
        self.storage.cleanup()
        self.storage.start_cleanup()
        self.processes = ProcessManager(self.storage, register_sessions=False)
        self.default_root = default_root
        self.file_locks = {}
        self.invocation_locks = {}
        self.cancelled_calls = set()
        self.active_calls = {}
        self.filesystem_monitors = {}

    async def dispatch(self, request):
        token = thread_id_aliases_var.set(request.get("thread_aliases", {}))
        try:
            return await self._dispatch_with_identity(request)
        finally:
            thread_id_aliases_var.reset(token)

    async def _dispatch_with_identity(self, request):
        request_id = request.get("request_id")
        if request["operation"] == "cancel_call":
            self.cancelled_calls.add(request_id)
            if task := self.active_calls.get(request_id):
                task.cancel()
            return {"cancelled": True}
        if request["operation"] != "execute" or not request_id:
            return await self._dispatch(request)
        if request_id in self.cancelled_calls:
            raise CodingError("cancelled", "The application cancelled this invocation before execution.")
        self.active_calls[request_id] = asyncio.current_task()
        try:
            return await self._dispatch(request)
        except asyncio.CancelledError as exc:
            raise CodingError("cancelled", "The application cancelled this invocation.") from exc
        finally:
            self.active_calls.pop(request_id, None)

    async def _dispatch(self, request):
        if request.get("operation") == "workspace_changes":
            try:
                from agent.modules.workspaces import FilesystemMonitor
            except (ImportError, AttributeError):
                from importlib import import_module
                FilesystemMonitor = import_module("agent.modules.workspaces.filesystem_monitor").FilesystemMonitor
            root = str(Path(request.get("workspace", self.default_root)).resolve())
            if root not in self.filesystem_monitors:
                self.filesystem_monitors[root] = FilesystemMonitor(root)
            return await asyncio.to_thread(self.filesystem_monitors[root].poll, request.get("since"),
                                           force=bool(request.get("force")))
        if request.get("operation") == "environment":
            try:
                from agent.modules.prompt_variables import get_execution_environment
            except (ImportError, AttributeError):
                from importlib import import_module
                get_execution_environment = import_module("agent.modules.prompt_variables.environment").get_execution_environment

            return get_execution_environment(resolve_shell())
        if request.get("operation") == "prepare_batch":
            results = []
            for item in request["requests"]:
                if item.get("operation") != "prepare":
                    raise CodingError("invalid_input", "A preparation batch cannot execute operations.")
                results.append(await self.dispatch(item))
            return {"results": results}
        if request.get("operation") == "workspace_state":
            jobs = {**self.processes.jobs, **self.processes.retiring_jobs}
            root = str(Path(request["workspace"]).resolve())
            return {"running": sum(not job.finished.is_set() for job in jobs.values() if job.workspace == root)}
        if request.get("operation") == "stop_workspace":
            await self.processes.stop_workspace(request["workspace"])
            return {}
        if request.get("operation") == "process_state":
            context = InvocationContext(**request["context"])
            job = self.processes.get(context, request["values"]["process_id"])
            return {"finished": job.finished.is_set()}
        operation = request["operation"]
        if operation == "stop_thread":
            thread_id = resolve_thread_id(request["thread_id"])
            jobs = [job for job in self.processes.jobs.values()
                    if resolve_thread_id(job.thread_id) == thread_id
                    or resolve_thread_id(job.thread_id).startswith(f"{thread_id}:sub:")]
            await asyncio.gather(*(self.processes.stop(job) for job in jobs))
            self.processes.stop_thread_now(thread_id)
            return {"stopped": len(jobs)}
        if operation == "close":
            for monitor in self.filesystem_monitors.values():
                monitor.close()
            await self.processes.close()
            return {"closed": True}
        if operation not in {"prepare", "execute", "retain"}:
            raise CodingError("invalid_input", "Unknown sandbox runtime operation.")
        name, values = request["name"], request["values"]
        context = InvocationContext(**request["context"])
        context = replace(context, workspace=str(Path(context.workspace or self.default_root).resolve()))
        self.storage.owner_dir(context)
        if operation == "retain":
            result = RuntimeResult.from_dict(request["result"])
            return self.storage.bound(result, context).to_dict()
        engine = WorkerEngine(self.storage, self.processes,
                              authorized=set(request.get("authorized", [])) if operation == "execute" else None,
                              execution_secrets=request.get("execution_secrets") if operation == "execute" and name == "bash" else None)
        engine.files.locks = self.file_locks
        if operation == "prepare":
            with measure_phase("preparation_duration_seconds"):
                await engine.prepare(name, values, context)
            return {"permissions": list(engine.permissions.requests.values())}
        use_journal = name != "read"
        fingerprint = None
        if use_journal:
            fingerprint = digest(json.dumps([name, values], sort_keys=True, ensure_ascii=True))
        key = f"{context.owner}\0{context.agent_name}\0{context.message_id}\0{context.tool_call_id}"
        lock = self.invocation_locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                if use_journal and context.tool_call_id and self.storage.journal_path(context).exists():
                    return self.storage.begin(context, fingerprint).to_dict()
                with measure_phase("preparation_duration_seconds"):
                    await engine.prepare(name, values, context)
                if use_journal:
                    cached = self.storage.begin(context, fingerprint)
                    if cached is not None:
                        return cached.to_dict()
                try:
                    with measure_phase("execution_duration_seconds"):
                        result = await engine.execute(name, values, context)
                except (CodingError, OSError, ValueError) as exc:
                    result = failure(exc)
                content = result.model_content(name)
                if content != result.content:
                    if result.display_content is None and isinstance(result.content, str):
                        result.display_content = result.content
                        result.display_truncated |= result.output_truncated
                    result.content = content
                    result.output_truncated = False
                result = self.storage.bound(result, context, tail=name in PROCESS_TOOLS)
                if use_journal:
                    self.storage.complete(context, fingerprint, result)
                return result.to_dict()
        finally:
            if not lock.locked() and not getattr(lock, "_waiters", None):
                self.invocation_locks.pop(key, None)


def failure(exc):
    code = getattr(exc, "code", "not_found" if isinstance(exc, FileNotFoundError)
                   else "invalid_input" if isinstance(exc, ValueError) else "execution_error")
    return RuntimeResult(status="error", error=RuntimeError(code, str(exc), getattr(exc, "details", {})),
                         content=f"[error] {code}: {exc}")


async def serve(runtime_dir: Path, output_root: Path, default_root: str):
    worker = SandboxWorker(output_root, default_root)
    token = (runtime_dir / "token").read_text()
    last_request = time.monotonic()
    closing = asyncio.Event()

    async def handle(reader, writer):
        nonlocal last_request
        last_request = time.monotonic()
        started = time.monotonic()
        timings = {}
        timing_token = _rpc_timings.set(timings)
        try:
            header = await reader.readexactly(8)
            size = int.from_bytes(header, "big")
            if size > MAX_REQUEST_BYTES:
                raise CodingError("invalid_input", "Sandbox request is too large.")
            request = json.loads(await reader.readexactly(size))
            if request.pop("token", None) != token:
                raise CodingError("permission_denied", "Invalid sandbox runtime token.")
            result = await worker.dispatch(request)
            response = {"result": result}
            if request["operation"] == "close":
                closing.set()
        except (CodingError, OSError, ValueError, KeyError, asyncio.IncompleteReadError) as exc:
            response = {"error": failure(exc).to_dict()}
        except Exception:
            response = {"error": failure(CodingError("unexpected", "Sandbox execution failed unexpectedly.")).to_dict()}
        finally:
            _rpc_timings.reset(timing_token)
        response["worker_duration_seconds"] = time.monotonic() - started
        response["worker_timings"] = timings
        try:
            raw = json.dumps(response, ensure_ascii=True).encode()
            writer.write(len(raw).to_bytes(8, "big") + raw)
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()
            last_request = time.monotonic()

    socket_path = runtime_dir / "worker.sock"
    socket_path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(handle, path=str(socket_path))
    os.chmod(socket_path, 0o600)
    try:
        async with server:
            while not closing.is_set() and time.monotonic() - last_request < 900:
                try:
                    await asyncio.wait_for(closing.wait(), timeout=10)
                except TimeoutError:
                    pass
    finally:
        for monitor in worker.filesystem_monitors.values():
            monitor.close()
        await worker.processes.close()
        socket_path.unlink(missing_ok=True)


def rpc_request(runtime_dir: Path, request):
    """Dispatch once; a lost response must never trigger an automatic replay."""
    request["token"] = (runtime_dir / "token").read_text()
    raw = json.dumps(request, ensure_ascii=True).encode()
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("Sandbox request is too large.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(120)
        try:
            connection.connect(str(runtime_dir / "worker.sock"))
        except (FileNotFoundError, ConnectionRefusedError):
            return {"error": failure(CodingError("runtime_unavailable", "Sandbox coding worker is not running; no request was sent.")).to_dict()}
        connection.sendall(len(raw).to_bytes(8, "big") + raw)

        def receive(size):
            parts = bytearray()
            while len(parts) < size:
                part = connection.recv(min(size - len(parts), 65536))
                if not part:
                    raise ConnectionError("Sandbox runtime disconnected; the outcome must be inspected.")
                parts.extend(part)
            return parts

        size = int.from_bytes(receive(8), "big")
        response = json.loads(receive(size))
    return response


def rpc(runtime_dir: Path, request_path: Path, response_path: Path):
    response = rpc_request(runtime_dir, json.loads(request_path.read_text()))
    atomic_json(response_path, response)
    request_path.unlink(missing_ok=True)


def rpc_output(runtime_dir: Path, request_path: str, response_path: Path, payload: str):
    """Return small responses on stdout and spill large responses to a file."""
    try:
        if request_path:
            path = Path(request_path)
            if path.name.endswith(".secret-request"):
                if path.is_symlink() or path.parent.resolve() != runtime_dir.resolve():
                    raise ValueError("Untrusted secret request path.")
                path.chmod(0o600)
            raw = path.read_bytes()
            path.unlink()
        else:
            raw = base64.b64decode(payload, validate=True)
        response = rpc_request(runtime_dir, json.loads(raw))
        output = json.dumps({"response": response}, ensure_ascii=True)
        if len(output) + 1 > MAX_INLINE_RESPONSE_BYTES:
            atomic_json(response_path, response)
            output = json.dumps({"response_file": True})
        print(output)
    finally:
        if request_path:
            with suppress(OSError):
                Path(request_path).unlink(missing_ok=True)


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        asyncio.run(serve(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]))
    else:
        rpc(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))
