import asyncio

import pytest

from agent.modules.agent_runtime.active_sessions import ActiveSession, ActiveSessionRegistry


def make_session(thread_id: str = "thread-1") -> ActiveSession:
    return ActiveSession(thread_id=thread_id, platform="test", user_id="test", channel_id="test", agent_name="default")


@pytest.mark.asyncio
async def test_list_active_prunes_sessions_whose_task_finished():
    registry = ActiveSessionRegistry()

    async def finish() -> None:
        return None

    task = asyncio.create_task(finish())
    await task
    session_id = registry.acquire(make_session(), task=task)

    assert task.done()
    assert registry.list_active() == []
    assert registry.count() == 0
    assert session_id not in registry._tasks


@pytest.mark.asyncio
async def test_list_active_keeps_sessions_whose_task_is_running():
    registry = ActiveSessionRegistry()
    release = asyncio.Event()

    async def hold() -> None:
        await release.wait()

    task = asyncio.create_task(hold())
    try:
        registry.acquire(make_session(), task=task)
        active = registry.list_active()
        assert [session["thread_id"] for session in active] == ["thread-1"]
    finally:
        release.set()
        await task


@pytest.mark.asyncio
async def test_list_active_keeps_sessions_without_a_tracked_task():
    registry = ActiveSessionRegistry()
    registry.register(make_session())

    assert [session["thread_id"] for session in registry.list_active()] == ["thread-1"]
    assert registry.count() == 1


@pytest.mark.asyncio
async def test_prune_waits_for_the_last_reference_of_a_shared_session():
    registry = ActiveSessionRegistry()

    async def finish() -> None:
        return None

    task = asyncio.create_task(finish())
    await task
    first = registry.acquire(make_session(), task=task)
    second = registry.acquire(make_session(), task=task)

    assert first == second
    assert registry.prune_finished() == 0
    assert registry.count() == 1

    registry.release(first)
    assert registry.prune_finished() == 1
    assert registry.count() == 0
