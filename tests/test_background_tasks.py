from agent.modules.agent_runtime.session import SessionManager
import asyncio
import importlib
import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from agent.modules.agent_runtime.background_tasks import (
    BackgroundTask,
    BackgroundTaskCompletionError,
    BackgroundTaskManager,
    MAX_COMPLETED_TASKS,
    NotifyChannel,
    TaskStatus,
)
from agent.modules.agent_runtime.repository import BackgroundTaskRepository
from agent.shared.infrastructure.db import Base, load_orm_models
from agent.shared.infrastructure.db.engine import close_async_engine, initialize_async_engine


@pytest_asyncio.fixture
async def background_task_db(monkeypatch: pytest.MonkeyPatch, tmp_path, request):
    async def fake_generate_title(**kwargs):
        return ""

    monkeypatch.setattr("agent.modules.conversations.service.generate_conversation_title", fake_generate_title)
    await close_async_engine()

    db_path = tmp_path / f"{request.node.name}.sqlite"
    db_url = f"sqlite:///{db_path.resolve().as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("PERSISTENCE_ALLOW_ANY_PATH", "true")

    from agent.bootstrap.container import create_test_container, set_active_container

    set_active_container(create_test_container(database_url=db_url))

    load_orm_models()
    await initialize_async_engine(metadata=Base.metadata)

    try:
        yield
    finally:
        await close_async_engine()


async def _wait_for_task_status(
    manager: BackgroundTaskManager,
    task_id: str,
    status: str,
) -> dict:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        task = manager.get(task_id)
        runtime_task = manager._tasks.get(task_id)
        if task and task["status"] == status and runtime_task and runtime_task._async_task is None:
            return task
        await asyncio.sleep(0.01)
    raise AssertionError(f"Task {task_id} did not reach status {status}.")


async def _wait_for_thread_title(thread_id: str, title: str) -> dict:
    from agent.modules.conversations import get_conversation_thread

    for _ in range(100):
        thread = await get_conversation_thread(thread_id)
        if thread and thread["title"] == title:
            return thread
        await asyncio.sleep(0.01)
    raise AssertionError(f"Thread {thread_id} did not reach title {title!r}.")


@pytest.mark.asyncio
async def test_background_task_publishes_one_v3_stream(background_task_db, monkeypatch):
    from agent.modules.agent_runtime.chat_stream_manager import get_chat_stream_manager
    from agent.modules.agent_runtime.protocol import application_event

    async def application_updates(**kwargs):
        yield {"type": "message", "content": "answer"}
        yield {"type": "final", "content": "answer"}

    monkeypatch.setattr("agent.modules.agent_runtime.runner.run_agent_stream", application_updates)
    published = []
    manager = BackgroundTaskManager()
    monkeypatch.setattr(manager, "_publish_event", lambda thread, name, data: published.append((name, data)))
    task_id = await manager.submit("do work")
    task = await _wait_for_task_status(manager, task_id, "completed")

    assert task["result"] == "answer"
    assert {name for name, _ in published} == {"task", "done"}
    session = await get_chat_stream_manager().get_session(task["thread_id"])
    assert session is not None
    events = [event async for event in session.subscribe()]
    assert all(event["type"] == "event" for event in events)
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    assert [update["type"] for event in events if (update := application_event(event))] == ["message", "final"]


@pytest.mark.asyncio
async def test_background_task_restore_preserves_completed_status(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.modules.agent_runtime.runner as runner_module

    async def fake_run_agent_stream(**kwargs):
        yield {"type": "final", "content": "done"}

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)

    manager = BackgroundTaskManager()
    task_id = await manager.submit("do work", agent_name="default")
    task = await _wait_for_task_status(manager, task_id, "completed")

    restored = BackgroundTaskManager()
    await restored.restore_from_persistence()
    restored_task = restored.get(task_id)

    assert task["result"] == "done"
    assert restored_task is not None
    assert restored_task["status"] == "completed"
    assert restored_task["result"] == "done"
    assert restored_task["error"] == ""


@pytest.mark.asyncio
async def test_background_task_submit_remembers_thread_workspace(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    import agent.modules.agent_runtime.runner as runner_module
    from agent.modules.workspaces import get_thread_workspace_ref, workspace_ref_from_local_path

    async def fake_run_agent_stream(**kwargs):
        yield {"type": "final", "content": "done"}

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)

    workspace = workspace_ref_from_local_path(
        str(tmp_path),
        label="octo/example",
        metadata={"source": "github"},
    )
    manager = BackgroundTaskManager()
    task_id = await manager.submit(
        "do work",
        agent_name="default",
        workspace=workspace,
    )
    task = await _wait_for_task_status(manager, task_id, "completed")
    stored_workspace = await get_thread_workspace_ref(task["thread_id"])

    assert stored_workspace is not None
    assert stored_workspace.backend == workspace.backend
    assert stored_workspace.locator == workspace.locator
    assert stored_workspace.label == workspace.label
    assert all(stored_workspace.metadata[key] == value for key, value in workspace.metadata.items())


@pytest.mark.asyncio
async def test_background_task_usage_context_uses_task_thread_when_notify_channel_set(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.modules.agent_runtime.background_tasks as background_tasks_module
    import agent.modules.agent_runtime.runner as runner_module

    captured: dict = {}

    async def fake_run_agent_stream(**kwargs):
        captured.update(kwargs)
        yield {"type": "final", "content": "done"}

    async def fake_send_notification(**kwargs):
        return True

    async def fake_inject_into_user_thread(task: BackgroundTask) -> None:
        return None

    monkeypatch.setattr(
        background_tasks_module,
        "_send_notification",
        fake_send_notification,
    )
    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)

    manager = BackgroundTaskManager()
    monkeypatch.setattr(
        manager,
        "_inject_into_user_thread",
        fake_inject_into_user_thread,
    )
    task_id = await manager.submit(
        "do work",
        agent_name="default",
        notify_channel=NotifyChannel(
            platform="telegram",
            external_id="6197833678",
            channel_id="6197833678",
        ),
    )
    task = await _wait_for_task_status(manager, task_id, "completed")

    assert task["thread_id"] == SessionManager.make_thread_id("task", "dashboard", task_id)
    assert captured["usage_context"] == {
        "platform": "task",
        "user_id": "dashboard",
        "channel_id": task_id,
    }


@pytest.mark.asyncio
async def test_background_task_submit_generates_conversation_title(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.modules.agent_runtime.runner as runner_module
    from agent.modules.conversations import get_conversation_thread
    from agent.modules.conversations import service as conversation_service

    calls: dict = {}
    generation_started = asyncio.Event()
    release_generation = asyncio.Event()

    async def fake_run_agent_stream(**kwargs):
        yield {"type": "final", "content": "done"}

    async def fake_generate_conversation_title(**kwargs):
        calls["generate"] = kwargs
        generation_started.set()
        await release_generation.wait()
        return "Generated Background Title"

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)
    monkeypatch.setattr(
        conversation_service,
        "generate_conversation_title",
        fake_generate_conversation_title,
    )

    request = "Inspect the failing dashboard background task naming flow"
    manager = BackgroundTaskManager()
    task_id = await manager.submit(request, agent_name="default")
    task = manager.get(task_id)
    assert task is not None

    await asyncio.wait_for(generation_started.wait(), timeout=1)
    thread = await get_conversation_thread(task["thread_id"])
    assert thread is not None
    assert thread["title"] == request
    assert calls["generate"] == {
        "first_user_message": request,
        "attachments": None,
        "thread_id": task["thread_id"],
    }

    release_generation.set()
    await _wait_for_thread_title(task["thread_id"], "Generated Background Title")
    await _wait_for_task_status(manager, task_id, "completed")


@pytest.mark.asyncio
async def test_background_task_generated_title_does_not_overwrite_manual_rename(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.modules.agent_runtime.runner as runner_module
    from agent.modules.conversations import (
        get_conversation_thread,
        rename_conversation_thread,
    )
    from agent.modules.conversations import service as conversation_service

    generation_started = asyncio.Event()
    release_generation = asyncio.Event()
    update_attempted = asyncio.Event()
    original_update_title = (
        conversation_service.update_conversation_thread_title_if_current
    )

    async def fake_run_agent_stream(**kwargs):
        yield {"type": "final", "content": "done"}

    async def fake_generate_conversation_title(**kwargs):
        generation_started.set()
        await release_generation.wait()
        return "Generated Background Title"

    async def wrapped_update_conversation_thread_title_if_current(**kwargs):
        try:
            return await original_update_title(**kwargs)
        finally:
            update_attempted.set()

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)
    monkeypatch.setattr(
        conversation_service,
        "generate_conversation_title",
        fake_generate_conversation_title,
    )
    monkeypatch.setattr(
        conversation_service,
        "update_conversation_thread_title_if_current",
        wrapped_update_conversation_thread_title_if_current,
    )

    manager = BackgroundTaskManager()
    task_id = await manager.submit("Summarize the current workspace", agent_name="default")
    task = manager.get(task_id)
    assert task is not None

    await asyncio.wait_for(generation_started.wait(), timeout=1)
    await rename_conversation_thread(task["thread_id"], "Manual Background Title")
    release_generation.set()
    await asyncio.wait_for(update_attempted.wait(), timeout=1)
    await _wait_for_task_status(manager, task_id, "completed")

    thread = await get_conversation_thread(task["thread_id"])
    assert thread is not None
    assert thread["title"] == "Manual Background Title"


@pytest.mark.asyncio
@pytest.mark.parametrize("repository_field", ["github_webhook_repository_id", "github_manual_repository_id"])
async def test_background_task_restore_marks_running_records_interrupted(
    background_task_db,
    repository_field,
) -> None:
    repository = BackgroundTaskRepository()
    now = time.time()
    await repository.upsert(
        task_id="running-task",
        thread_id="task_dashboard_running-task",
        request="do work",
        agent_name="default",
        working_dir=None,
        notify_platform="",
        notify_external_id="",
        notify_channel_id="",
        status="running",
        result="",
        error="",
        created_at=now - 20,
        started_at=now - 10,
        completed_at=None,
        **{repository_field: 100},
    )

    manager = BackgroundTaskManager()
    await manager.restore_from_persistence()
    task = manager.get("running-task")
    records = await repository.list()

    assert task is not None
    assert task["status"] == "failed"
    assert task["error"] == "Interrupted by server restart"
    assert records[0]["status"] == "failed"
    assert records[0]["error"] == "Interrupted by server restart"
    assert records[0][repository_field] == 100
    assert manager.get_active_github_repository(task["thread_id"]) is None


@pytest.mark.asyncio
async def test_background_task_remove_is_persisted(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.modules.agent_runtime.runner as runner_module
    import agent.modules.workspaces as workspaces_module
    import agent.modules.workflows as workflows_module

    async def fake_run_agent_stream(**kwargs):
        yield {"type": "final", "content": "done"}

    deleted_thread_ids: list[str] = []
    deleted_workspace_thread_ids: list[str] = []
    closed_thread_ids: list[str] = []

    shell_manager_module = importlib.import_module(
        "agent.modules.tools"
    )

    class FakeSessionManager:
        def close_thread_sessions(self, thread_id: str) -> int:
            closed_thread_ids.append(thread_id)
            return 1

    async def fake_delete_workflow_thread_tree(thread_id: str) -> None:
        deleted_thread_ids.append(thread_id)

    async def fake_delete_thread_workspace(thread_id: str) -> None:
        deleted_workspace_thread_ids.append(thread_id)

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)
    monkeypatch.setattr(shell_manager_module, "stop_thread_processes", FakeSessionManager().close_thread_sessions)
    monkeypatch.setattr(
        workspaces_module,
        "delete_thread_workspace",
        fake_delete_thread_workspace,
    )
    monkeypatch.setattr(
        workflows_module,
        "delete_workflow_thread_tree",
        fake_delete_workflow_thread_tree,
    )

    manager = BackgroundTaskManager()
    task_id = await manager.submit("do work", agent_name="default")
    task = await _wait_for_task_status(manager, task_id, "completed")

    assert await manager.remove(task_id) is True

    restored = BackgroundTaskManager()
    await restored.restore_from_persistence()

    assert restored.get(task_id) is None
    assert restored.list_all() == []
    assert closed_thread_ids == [task["thread_id"]]
    assert deleted_workspace_thread_ids == [task["thread_id"]]
    assert deleted_thread_ids == [task["thread_id"]]


@pytest.mark.asyncio
async def test_background_task_restore_keeps_memory_bounded(
    background_task_db,
) -> None:
    repository = BackgroundTaskRepository()
    start = time.time() - 1000
    for index in range(MAX_COMPLETED_TASKS + 5):
        await repository.upsert(
            task_id=f"task-{index}",
            thread_id=f"task_dashboard_task-{index}",
            request=f"work {index}",
            agent_name="default",
            working_dir=None,
            notify_platform="",
            notify_external_id="",
            notify_channel_id="",
            status="completed",
            result="done",
            error="",
            created_at=start + index,
            started_at=start + index,
            completed_at=start + index + 1,
        )

    manager = BackgroundTaskManager()
    await manager.restore_from_persistence()

    assert manager.count() == MAX_COMPLETED_TASKS
    assert len(manager.list_all(limit=MAX_COMPLETED_TASKS)) == MAX_COMPLETED_TASKS


@pytest.mark.asyncio
async def test_background_task_completion_notification_preserves_markdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.modules.agent_runtime.background_tasks as background_tasks_module

    sent: dict = {}

    async def fake_send_notification(**kwargs):
        sent.update(kwargs)
        return True

    async def fake_inject_into_user_thread(task: BackgroundTask) -> None:
        return None

    monkeypatch.setattr(
        background_tasks_module,
        "_send_notification",
        fake_send_notification,
    )

    manager = BackgroundTaskManager()
    monkeypatch.setattr(
        manager,
        "_inject_into_user_thread",
        fake_inject_into_user_thread,
    )

    task = BackgroundTask(
        request="summarize",
        notify_channel=NotifyChannel(platform="telegram", external_id="123"),
        status=TaskStatus.COMPLETED,
        result="**bold** and `code`",
    )

    await manager._notify_completion(task)

    assert sent["platform"] == "telegram"
    assert sent["external_id"] == "123"
    assert sent["mode"] == "markdown"
    assert "**bold** and `code`" in sent["message"]


@pytest.mark.asyncio
async def test_background_task_injects_telegram_state_without_conversation_or_workspace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    import agent.modules.conversations as conversations_module
    import agent.modules.workflows as workflows_module
    import agent.modules.workspaces as workspaces_module
    from agent.modules.workspaces import workspace_ref_from_local_path

    captured: dict = {}

    class FakeGraph:
        async def aupdate_state(self, config, values, *, as_node):
            captured["config"] = config
            captured["values"] = values
            captured["as_node"] = as_node

    async def fail_upsert_conversation_thread(**kwargs):
        raise AssertionError("notification injection must not create a conversation")

    async def fail_remember_thread_workspace_ref(thread_id, workspace):
        raise AssertionError("notification injection must not change Telegram workspace")

    monkeypatch.setattr(workflows_module, "get_workflow_graph", lambda name: FakeGraph())
    monkeypatch.setattr(
        workflows_module,
        "make_run_config",
        lambda *, thread_id: {"thread_id": thread_id},
    )
    monkeypatch.setattr(
        conversations_module,
        "upsert_conversation_thread",
        fail_upsert_conversation_thread,
    )
    monkeypatch.setattr(
        workspaces_module,
        "remember_thread_workspace_ref",
        fail_remember_thread_workspace_ref,
    )

    workspace = workspace_ref_from_local_path(
        str(tmp_path),
        label="octo/example",
        metadata={"source": "github"},
    )
    task = BackgroundTask(
        request="fix issue",
        agent_name="default",
        workspace=workspace,
        notify_channel=NotifyChannel(
            platform="telegram",
            external_id="123",
            channel_id="456",
        ),
        result="done",
    )

    await BackgroundTaskManager()._inject_into_user_thread(task)

    assert captured["config"] == {"thread_id": SessionManager.make_thread_id("telegram", "123", "456")}
    assert captured["as_node"] == "llm"
    messages = captured["values"]["messages"]
    assert messages[0].content == "[Background Task]\nfix issue"
    assert messages[1].content == "done"


@pytest.mark.asyncio
async def test_background_task_session_stays_active_through_completion_hook(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dashboard session must cover the whole task lifecycle.

    Regression test: previously the active session was unregistered as soon as
    the agent stream ended, so the sidebar dropped the thread while the
    completion hook (e.g. GitHub push/PR publishing) was still running.
    """
    import agent.modules.agent_runtime.runner as runner_module
    from agent.modules.agent_runtime.active_sessions import (
        current_session_id_var,
        get_active_session_registry,
    )

    registry = get_active_session_registry()
    observed: dict = {}

    async def fake_run_agent_stream(**kwargs):
        observed["stream_session_id"] = current_session_id_var.get()
        observed["stream_active"] = any(
            session["thread_id"] == kwargs["thread_id"]
            for session in registry.list_active()
        )
        yield {"type": "final", "content": "done"}

    async def completion_hook(task: BackgroundTask) -> None:
        observed["hook_session_id"] = current_session_id_var.get()
        observed["hook_active"] = any(
            session["thread_id"] == task.thread_id
            for session in registry.list_active()
        )

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)

    manager = BackgroundTaskManager()
    task_id = await manager.submit(
        "do work",
        agent_name="default",
        completion_hook=completion_hook,
    )
    task = await _wait_for_task_status(manager, task_id, "completed")

    assert observed["stream_active"] is True
    assert observed["hook_active"] is True
    assert observed["stream_session_id"] is not None
    assert observed["stream_session_id"] == observed["hook_session_id"]
    assert all(
        session["thread_id"] != task["thread_id"]
        for session in registry.list_active()
    )


@pytest.mark.asyncio
async def test_background_task_retry_leaves_no_active_session(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed attempt must not leak its session when the task retries."""
    import agent.modules.agent_runtime.runner as runner_module
    from agent.modules.agent_runtime.active_sessions import get_active_session_registry

    registry = get_active_session_registry()
    attempts = {"count": 0}

    async def flaky_run_agent_stream(**kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("boom")
        yield {"type": "final", "content": "done"}

    monkeypatch.setattr(runner_module, "run_agent_stream", flaky_run_agent_stream)

    manager = BackgroundTaskManager()
    task_id = await manager.submit("do work", agent_name="default", max_retries=1)
    task = await _wait_for_task_status(manager, task_id, "completed")

    assert task["retry_count"] == 1
    assert attempts["count"] == 2

    assert all(session["thread_id"] != task["thread_id"] for session in registry.list_active())


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["unavailable", "workspace", "cancelled"])
async def test_background_task_admission_failure_finishes_and_cleans_up(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    import agent.modules.agent_runtime.runner as runner_module
    import agent.modules.agent_runtime.workspace_admission as admission_module
    from agent.modules.agent_runtime.active_sessions import get_active_session_registry
    from agent.modules.projects import ProjectWorkspaceError
    from agent.modules.workspaces import WorkspaceUnavailableError

    streamed: list[str] = []
    events: list[dict] = []

    async def fake_run_agent_stream(**kwargs):
        streamed.append(kwargs["thread_id"])
        yield {"type": "final", "content": "done"}

    @asynccontextmanager
    async def reject_workspace(arguments):
        if failure == "unavailable":
            raise WorkspaceUnavailableError("Workspace temporarily unavailable")
        if failure == "workspace":
            raise ProjectWorkspaceError("Workspace is switching", "workspace_switching")
        raise asyncio.CancelledError()
        yield  # pragma: no cover - keep this an async context manager

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)
    monkeypatch.setattr(admission_module, "workspace_run", reject_workspace)
    manager = BackgroundTaskManager()
    monkeypatch.setattr(manager, "_publish_event", lambda thread_id, event, data: events.append({"event": event, "data": data}))
    notified, cleanup = AsyncMock(), AsyncMock()
    monkeypatch.setattr(manager, "_notify_completion", notified)
    task_id = await manager.submit("do work", cleanup_hook=cleanup)
    status = "cancelled" if failure == "cancelled" else "failed"
    task = await _wait_for_task_status(manager, task_id, status)

    assert not streamed
    assert task["completed_at"] is not None
    assert any(event["event"] == "done" and event["data"]["task"]["status"] == status for event in events)
    if failure == "workspace":
        from agent.modules.agent_runtime.chat_stream_manager import get_chat_stream_manager

        session = await get_chat_stream_manager().get_session(task["thread_id"])
        assert session is not None
        session_events = [event async for event in session.subscribe()]
        assert any(event["params"]["data"].get("code") == "workspace_switching" for event in session_events)
        error = next(event for event in session_events if event["params"]["data"].get("code") == "workspace_switching")
        assert error["seq"] == 1
        assert error["event_id"].endswith(":1")
    notified.assert_awaited_once_with(manager._tasks[task_id])
    cleanup.assert_awaited_once_with(manager._tasks[task_id])
    records = await BackgroundTaskRepository().list()
    saved = next(record for record in records if record["task_id"] == task_id)
    assert saved["status"] == status and saved["completed_at"] is not None
    assert all(session["thread_id"] != task["thread_id"] for session in get_active_session_registry().list_active())


@pytest.mark.asyncio
async def test_background_task_retries_admission_and_holds_lease_through_cleanup(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.modules.agent_runtime.runner as runner_module
    import agent.modules.agent_runtime.workspace_admission as admission_module
    from agent.modules.workspaces import WorkspaceUnavailableError

    attempts: list[str] = []
    active: set[str] = set()
    cleaned: list[str] = []

    @asynccontextmanager
    async def flaky_workspace(arguments):
        thread = arguments["thread_id"]
        attempts.append(thread)
        if len(attempts) == 1:
            raise WorkspaceUnavailableError("Workspace temporarily unavailable")
        active.add(thread)
        try:
            yield
        finally:
            active.remove(thread)

    async def fake_run_agent_stream(**kwargs):
        assert kwargs["thread_id"] in active
        yield {"type": "final", "content": "done"}

    async def completion_hook(task):
        assert task.thread_id in active

    async def cleanup_hook(task):
        assert task.thread_id in active
        assert len(attempts) == 2
        cleaned.append(task.task_id)

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)
    monkeypatch.setattr(admission_module, "workspace_run", flaky_workspace)
    manager = BackgroundTaskManager()
    task_id = await manager.submit("do work", max_retries=1, completion_hook=completion_hook, cleanup_hook=cleanup_hook)
    task = await _wait_for_task_status(manager, task_id, "completed")

    assert task["retry_count"] == 1 and task["result"] == "done"
    assert cleaned == [task_id]
    assert not active


@pytest.mark.asyncio
async def test_background_task_cleanup_hook_runs_on_completion(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.modules.agent_runtime.runner as runner_module

    async def fake_run_agent_stream(**kwargs):
        yield {"type": "final", "content": "done"}

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)

    cleaned: list[str] = []

    async def cleanup_hook(task: BackgroundTask) -> None:
        cleaned.append(task.task_id)

    manager = BackgroundTaskManager()
    task_id = await manager.submit(
        "do work",
        agent_name="default",
        cleanup_hook=cleanup_hook,
    )
    await _wait_for_task_status(manager, task_id, "completed")

    assert cleaned == [task_id]


@pytest.mark.asyncio
async def test_background_task_cleanup_hook_runs_on_failure(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.modules.agent_runtime.runner as runner_module

    async def failing_run_agent_stream(**kwargs):
        raise RuntimeError("boom")
        yield  # pragma: no cover - keep this an async generator

    monkeypatch.setattr(runner_module, "run_agent_stream", failing_run_agent_stream)

    cleaned: list[str] = []

    async def cleanup_hook(task: BackgroundTask) -> None:
        cleaned.append(task.task_id)

    manager = BackgroundTaskManager()
    task_id = await manager.submit(
        "do work",
        agent_name="default",
        cleanup_hook=cleanup_hook,
    )
    await _wait_for_task_status(manager, task_id, "failed")

    assert cleaned == [task_id]


@pytest.mark.asyncio
async def test_background_task_cleanup_hook_waits_for_final_retry(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cleanup hook must not run between retry attempts."""
    import agent.modules.agent_runtime.runner as runner_module

    attempts = {"count": 0}

    async def flaky_run_agent_stream(**kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("boom")
        yield {"type": "final", "content": "done"}

    monkeypatch.setattr(runner_module, "run_agent_stream", flaky_run_agent_stream)

    cleaned: list[str] = []

    async def cleanup_hook(task: BackgroundTask) -> None:
        cleaned.append(task.task_id)
        assert attempts["count"] == 2

    manager = BackgroundTaskManager()
    task_id = await manager.submit(
        "do work",
        agent_name="default",
        max_retries=1,
        cleanup_hook=cleanup_hook,
    )
    await _wait_for_task_status(manager, task_id, "completed")

    assert cleaned == [task_id]


@pytest.mark.asyncio
async def test_background_task_resets_on_agent_retry_and_reports_terminal_publish_failure(background_task_db, monkeypatch):
    events = []

    async def run(**kwargs):
        events.append("agent")
        if len(events) == 1:
            raise RuntimeError("Agent failed before completing")
        yield {"type": "final", "content": "done"}

    async def reset(task):
        events.append("reset")

    async def publish(task):
        events.append("publish")
        raise BackgroundTaskCompletionError("Could not push changes to GitHub.")

    async def cleanup(task):
        events.append("cleanup")

    report = AsyncMock(return_value=False)
    monkeypatch.setattr("agent.modules.agent_runtime.runner.run_agent_stream", run)
    monkeypatch.setattr("agent.modules.agent_runtime.background_tasks.report_failure", report)
    manager = BackgroundTaskManager()
    task_id = await manager.submit("work", max_retries=2, retry_hook=reset, completion_hook=publish, cleanup_hook=cleanup)
    task = await _wait_for_task_status(manager, task_id, "failed")

    assert events == ["agent", "reset", "agent", "publish", "cleanup"]
    assert task["retry_count"] == 1
    assert task["error"] == "Could not push changes to GitHub."
    report.assert_awaited_once()


@pytest.mark.asyncio
async def test_active_session_registry_reuses_session_per_thread() -> None:
    """Nested runs on the same thread share one reference-counted session."""
    from agent.modules.agent_runtime.active_sessions import (
        ActiveSession,
        ActiveSessionRegistry,
    )

    registry = ActiveSessionRegistry()

    def make_session(thread_id: str) -> ActiveSession:
        return ActiveSession(
            thread_id=thread_id,
            platform="task",
            user_id="dashboard",
            channel_id="abc",
            agent_name="default",
        )

    events: list[str] = []

    class FakeQueue:
        def put_nowait(self, event):
            events.append(event["type"])

    async def flush_broadcasts() -> None:
        # _broadcast schedules queue pushes via loop.call_soon_threadsafe.
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    registry._listeners.add(FakeQueue())

    first = registry.acquire(make_session("thread-1"))
    second = registry.acquire(make_session("thread-1"))
    other = registry.acquire(make_session("thread-2"))
    await flush_broadcasts()

    assert first == second
    assert other != first
    assert registry.count() == 2
    assert events == ["session_started", "session_started"]

    registry.release(first)
    await flush_broadcasts()
    assert registry.count() == 2  # thread-1 still has one reference left
    assert events == ["session_started", "session_started"]

    registry.release(second)
    await flush_broadcasts()
    assert registry.count() == 1
    assert events == ["session_started", "session_started", "session_stopped"]

    registry.release(other)
    await flush_broadcasts()
    assert registry.count() == 0
    assert events == [
        "session_started",
        "session_started",
        "session_stopped",
        "session_stopped",
    ]


@pytest.mark.asyncio
async def test_background_task_reconnect_replays_and_streams_while_running(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from contextlib import aclosing

    from fastapi import Request

    from agent.delivery.http.api.events_v2 import reconnect
    from agent.delivery.http.api.schemas import ReconnectRequest
    from agent.modules.agent_runtime.active_sessions import get_active_session_registry
    from agent.modules.agent_runtime.protocol import application_event

    first_chunk_sent = asyncio.Event()
    release = asyncio.Event()

    async def slow_stream(**kwargs):
        yield {"type": "thinking", "content": "Checking issue"}
        yield {"type": "message", "content": "First chunk ", "message_id": "reply-1"}
        first_chunk_sent.set()
        await release.wait()
        yield {"type": "message", "content": "second chunk", "message_id": "reply-1"}
        yield {"type": "final", "content": "First chunk second chunk", "message_id": "reply-1"}

    monkeypatch.setattr("agent.modules.agent_runtime.runner.run_agent_stream", slow_stream)
    manager = BackgroundTaskManager()
    task_id = await manager.submit("Fix GitHub issue", github_webhook_repository_id=100)

    async def receive():
        await asyncio.Future()

    try:
        async with asyncio.timeout(5):
            await first_chunk_sent.wait()
            [active] = get_active_session_registry().list_active()
            response = await reconnect(
                ReconnectRequest(thread_id=active["thread_id"]),
                Request({"type": "http", "headers": []}, receive),
            )
            seen_messages = []
            async with aclosing(response.body_iterator) as chunks:
                async for line in chunks:
                    if not line.strip():
                        continue
                    event = application_event(json.loads(line))
                    if not event:
                        continue
                    if event["type"] == "message":
                        seen_messages.append(event["content"])
                        if event["content"] == "First chunk ":
                            assert manager.get(task_id)["status"] == "running"
                            release.set()
                    elif event["type"] == "final":
                        break
            assert seen_messages == ["First chunk ", "second chunk"]
    finally:
        release.set()

    task = await _wait_for_task_status(manager, task_id, "completed")
    assert task["result"] == "First chunk second chunk"


@pytest.mark.asyncio
async def test_background_task_stop_session_cancels_task_and_runs_cleanup(
    background_task_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.delivery.http.dashboard.routes.dashboard import stop_dashboard_session
    from agent.modules.agent_runtime.active_sessions import get_active_session_registry
    from agent.modules.agent_runtime.chat_stream_manager import get_chat_stream_manager

    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def hanging_stream(**kwargs):
        started.set()
        await asyncio.Future()
        yield {"type": "final", "content": "unreachable"}

    async def cleanup_hook(task: BackgroundTask) -> None:
        cleaned.set()

    monkeypatch.setattr("agent.modules.agent_runtime.runner.run_agent_stream", hanging_stream)
    manager = BackgroundTaskManager()
    task_id = await manager.submit(
        "Fix GitHub issue",
        github_webhook_repository_id=100,
        cleanup_hook=cleanup_hook,
    )

    await asyncio.wait_for(started.wait(), timeout=5)
    [active] = get_active_session_registry().list_active()
    result = await stop_dashboard_session({"thread_id": active["thread_id"]})
    assert result == {"success": True}

    task = await _wait_for_task_status(manager, task_id, "cancelled")
    assert cleaned.is_set()
    assert get_active_session_registry().list_active() == []
    session = await get_chat_stream_manager().get_session(task["thread_id"])
    assert session is not None and session.done
