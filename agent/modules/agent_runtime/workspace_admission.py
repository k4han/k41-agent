"""Reserve a durable workspace for an entire agent run on every channel."""

from contextlib import aclosing, asynccontextmanager
from functools import wraps
import inspect
import asyncio
import logging

logger = logging.getLogger(__name__)


async def _save_run(projects, *, binding=None, rows=None):
    try:
        if binding:
            _, workspace, runtime = await projects.rows(binding.project_id, binding.project_workspace_id)
            if workspace.persistence_status == "dirty" and runtime.status == "ready":
                await projects.checkpoint(binding.project_id, binding.project_workspace_id, generation=runtime.generation)
        elif rows:
            await projects.host_mirrors._poll_threads(rows, force=True)
    except Exception:
        logger.warning("Agent run completed with files pending checkpoint.", exc_info=True)


@asynccontextmanager
async def workspace_run(arguments):
    from agent.bootstrap.container import get_active_container
    container = get_active_container()
    if container is None or not container._persistence_ready:
        yield
        return
    from agent.modules.projects import get_project_workspace_service
    projects = get_project_workspace_service(container)
    requested = arguments.get("workspace") or arguments.get("working_dir")
    binding = await projects.find_binding(requested, thread_id=arguments.get("thread_id"))
    if binding is None and requested is None:
        from agent.modules.workspaces import resolve_workspace_ref
        binding = await projects.find_binding(resolve_workspace_ref(None))
    if binding is None:
        from agent.modules.workspaces import binding_from_record, resolve_workspace_ref
        from agent.modules.workspaces import thread_storage_key
        from agent.modules.projects import source_key
        rows = None
        if arguments.get("thread_id"):
            try:
                rows, _ = await projects.host_mirrors.thread_status(arguments["thread_id"])
            except KeyError:
                pass
        ref = resolve_workspace_ref(requested) if requested is not None else None
        if ref is not None:
            if rows is None or source_key(projects.host_mirrors.thread_ref(rows[0])) != source_key(ref):
                rows = (await projects.host_mirrors._thread_rows()).get(source_key(ref))
        if rows:
            thread_ref = projects.host_mirrors.thread_ref(rows[0])
            with projects.switcher.run_lease(-int(thread_storage_key(rows)), ref=thread_ref):
                arguments["workspace"] = binding_from_record(rows[0], thread_ref).model_dump()
                try:
                    yield
                finally:
                    await asyncio.shield(_save_run(projects, rows=rows))
        else:
            with projects.switcher.run_lease(None, ref=ref):
                yield
        return
    with projects.switcher.run_lease(binding.project_workspace_id, ref=binding.execution):
        arguments["workspace"] = binding.model_dump()
        try:
            yield
        finally:
            await asyncio.shield(_save_run(projects, binding=binding))


def guard_workspace_run(function):
    signature = inspect.signature(function)

    @wraps(function)
    async def guarded(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        async with workspace_run(bound.arguments):
            async with aclosing(function(*bound.args, **bound.kwargs)) as events:
                async for event in events:
                    yield event

    return guarded
