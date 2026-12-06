"""Project credential storage, API, identity, and execution isolation contracts."""

import asyncio
import base64
import json
import os
import shlex
import shutil
import sys
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import NoResultFound, SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from agent.modules.projects import secrets, service as catalog
from agent.modules.projects.models import Project, ProjectSecret, ProjectWorkspace, WorkspaceRuntime
from agent.modules.projects.storage import LocalProjectStorage
from agent.modules.projects.workspaces import ProjectWorkspaceError, ProjectWorkspaceService
from agent.modules.agent_runtime.models import BackgroundTaskRecord
from agent.modules.conversations.models import ConversationThread
from agent.modules.github.models import GitHubRepositoryBinding, GitHubWorkspaceConnection
from agent.modules.tools.builtin.file.contracts import CodingError, InvocationContext
from agent.modules.tools.builtin.file.processes import ProcessManager, resolve_shell
from agent.modules.tools.builtin.file.remote_worker import SandboxWorker, permission_identity
from agent.modules.tools.builtin.file.storage import OutputStore
from agent.modules.tools.runtime.secret_policy import validate_secret_name
from agent.modules.tools.runtime.secret_redaction import SecretRedactor
from agent.modules.workspaces import WorkspaceRef, bind_workspace_ref
from agent.modules.workspaces.models import ThreadWorkspace
from agent.shared.infrastructure.secret_cipher import SecretCipher


@pytest_asyncio.fixture
async def secret_projects(tmp_path, isolated_container, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'projects.db').as_posix()}")
    async with engine.begin() as connection:
        for model in (Project, ProjectSecret, ProjectWorkspace, WorkspaceRuntime, ThreadWorkspace,
                      ConversationThread, BackgroundTaskRecord, GitHubRepositoryBinding, GitHubWorkspaceConnection):
            await connection.run_sync(model.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def session():
        return maker()

    monkeypatch.setattr(catalog, "get_async_session", session)
    cipher = SecretCipher(tmp_path / "runtime_config.key")
    monkeypatch.setattr(secrets, "get_secret_cipher", lambda: cipher)
    projects = ProjectWorkspaceService(isolated_container, storage=LocalProjectStorage(tmp_path / "storage"))
    isolated_container._project_workspace_service = projects
    isolated_container._persistence_ready = True
    contexts = []
    async with maker() as session:
        for number in (1, 2):
            root = tmp_path / f"project-{number}"
            root.mkdir()
            ref = WorkspaceRef(locator=str(root))
            binding = bind_workspace_ref(ref)
            project = Project(key=binding.scope.key, label=f"Project {number}", status="active",
                              workspace_json=binding.model_dump_json(), migration_status="ready")
            session.add(project)
            await session.flush()
            workspace = ProjectWorkspace(project_id=project.id, identity_key="shared", source_json=ref.model_dump_json())
            session.add(workspace)
            await session.flush()
            project.local_workspace_id = workspace.id
            session.add(WorkspaceRuntime(project_workspace_id=workspace.id, execution_json=ref.model_dump_json(), generation=1))
            contexts.append(InvocationContext("default", str(root), f"thread-{number}", locator=str(root),
                                              project_id=project.id, project_workspace_id=workspace.id, runtime_generation=1))
        await session.commit()
    yield contexts, maker, projects, cipher
    await projects.close()
    await engine.dispose()


@pytest_asyncio.fixture
async def secret_client(secret_projects):
    from agent.delivery.http.dashboard.router import router
    from agent.modules.admin_auth import get_current_admin
    app = FastAPI()
    app.include_router(router)

    async def admin():
        return "test-admin"

    app.dependency_overrides[get_current_admin] = admin
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_write_only_api_encrypts_and_scopes_credentials(secret_client, secret_projects):
    contexts, maker, _, _ = secret_projects
    first, second = [f"/dashboard-api/projects/{ctx.project_id}/secrets" for ctx in contexts]
    result = await secret_client.post(first, json={"name": "DEPLOY_TOKEN", "value": "private-first-token"})
    assert result.status_code == 201, result.text
    assert result.json()["enabled"] is True
    assert result.json()["updated_at"].endswith("+00:00")
    assert "private-first-token" not in result.text and "value" not in result.json()
    assert result.headers["cache-control"] == "no-store"
    assert (await secret_client.post(first, json={"name": "DEPLOY_TOKEN", "value": "duplicate-token"})).status_code == 409
    assert (await secret_client.post(second, json={"name": "DEPLOY_TOKEN", "value": "private-second-token"})).status_code == 201
    async with maker() as session:
        rows = list((await session.execute(select(ProjectSecret))).scalars())
        assert len(rows) == 2 and all("private-" not in row.encrypted_value for row in rows)
    assert await secrets.resolve_execution_secrets(contexts[0]) == {"DEPLOY_TOKEN": "private-first-token"}
    assert await secrets.resolve_execution_secrets(contexts[1]) == {"DEPLOY_TOKEN": "private-second-token"}
    assert (await secret_client.patch(first + "/DEPLOY_TOKEN", json={"enabled": False})).status_code == 200
    assert await secrets.resolve_execution_secrets(contexts[0]) == {}
    await secret_client.patch(first + "/DEPLOY_TOKEN", json={"enabled": True})
    assert await secrets.resolve_execution_secrets(contexts[0]) == {"DEPLOY_TOKEN": "private-first-token"}
    await secret_client.patch(first + "/DEPLOY_TOKEN", json={"value": "replacement-token"})
    assert await secrets.resolve_execution_secrets(contexts[0]) == {"DEPLOY_TOKEN": "replacement-token"}
    listing = await secret_client.get(first)
    assert listing.json()["secrets"][0]["name"] == "DEPLOY_TOKEN"
    assert listing.json()["secrets"][0]["updated_at"].endswith("+00:00")
    assert "replacement-token" not in listing.text
    assert (await secret_client.delete(first + "/DEPLOY_TOKEN")).status_code == 204
    assert (await secret_client.delete(first + "/DEPLOY_TOKEN")).status_code == 404
    assert await secrets.resolve_execution_secrets(contexts[0]) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"name": "bad-name", "value": "never-echo-this"},
    {"name": "PATH", "value": "never-echo-this"},
    {"name": "K41_WORKSPACE_ROOT", "value": "never-echo-this"},
    {"name": "TOKEN", "value": "never-echo-this\x00"},
    {"name": "TOKEN", "value": "never-echo-this", "extra": "never-echo-this"},
    {"name": "TOKEN", "value": {"nested": "never-echo-this"}},
    {"name": "TOKEN", "value": ""},
])
async def test_validation_never_echoes_request_values(secret_client, payload):
    result = await secret_client.post("/dashboard-api/projects/1/secrets", json=payload)
    assert result.status_code == 422
    assert "never-echo-this" not in result.text
    assert result.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_missing_resources_and_invalid_updates_are_sanitized(secret_client):
    url = "/dashboard-api/projects/1/secrets"
    assert (await secret_client.get("/dashboard-api/projects/999/secrets")).status_code == 404
    assert (await secret_client.post("/dashboard-api/projects/999/secrets", json={"name": "TOKEN", "value": "private"})).status_code == 404
    assert (await secret_client.patch(url + "/MISSING", json={"enabled": True})).status_code == 404
    await secret_client.post(url, json={"name": "TOKEN", "value": "private"})
    for body in ({"value": ""}, {"value": None}, {"enabled": None}, {"name": "OTHER"}):
        assert (await secret_client.patch(url + "/TOKEN", json=body)).status_code == 422
    malformed = await secret_client.post(url, content='{"value":"never-echo-this",')
    assert malformed.status_code == 422 and "never-echo-this" not in malformed.text


@pytest.mark.asyncio
async def test_metadata_and_names_work_without_workspace_or_key(secret_client, secret_projects):
    contexts, maker, _, cipher = secret_projects
    context = contexts[0]
    await secrets.create_project_secret(context.project_id, "DEPLOY_TOKEN", "private-token")
    for status in ("archived", "removed", "active"):
        async with maker() as session:
            project = await session.get(Project, context.project_id)
            project.status = status
            await session.commit()
        assert (await secret_client.get(f"/dashboard-api/projects/{context.project_id}/secrets")).status_code == 200
    cipher.key_path.unlink()
    metadata = await secrets.list_project_secrets(context.project_id)
    assert metadata[0]["name"] == "DEPLOY_TOKEN"
    with pytest.raises(CodingError, match="could not be loaded"):
        await secrets.resolve_execution_secrets(context)
    assert not cipher.key_path.exists()
    result = await secret_client.post(f"/dashboard-api/projects/{context.project_id}/secrets", json={"name": "OTHER", "value": "private-other"})
    assert result.status_code == 503 and "private-other" not in result.text
    assert not cipher.key_path.exists()


@pytest.mark.asyncio
async def test_runtime_binding_and_replacement_are_checked(secret_projects):
    contexts, maker, _, _ = secret_projects
    context = contexts[0]
    await secrets.create_project_secret(context.project_id, "TOKEN", "runtime-token")
    for stale in (replace(context, runtime_generation=2), replace(context, locator="other"),
                  replace(context, project_workspace_id=contexts[1].project_workspace_id),
                  replace(context, runtime_generation=None), replace(context, workspace="/different-root")):
        with pytest.raises((CodingError, KeyError)):
            await secrets.resolve_execution_secrets(stale)
    assert await secrets.resolve_execution_secrets(replace(context, project_id=None, project_workspace_id=None)) == {}
    async with maker() as session:
        runtime = (await session.execute(select(WorkspaceRuntime).where(
            WorkspaceRuntime.project_workspace_id == context.project_workspace_id))).scalar_one()
        runtime.execution_json = WorkspaceRef(backend="modal", locator="new-sandbox", metadata={"root": "/workspace"}).model_dump_json()
        runtime.generation = 2
        await session.commit()
    updated = replace(context, backend="modal", locator="new-sandbox", workspace="/workspace", runtime_generation=2)
    assert await secrets.resolve_execution_secrets(updated) == {"TOKEN": "runtime-token"}


@pytest.mark.parametrize("name", ["PATH", "HOME", "SYSTEMROOT", "PYTHONUTF8", "K41_SECRET", "lowercase", "A-B"])
def test_reserved_and_nonportable_names_are_rejected(name):
    with pytest.raises(ValueError):
        validate_secret_name(name)


@pytest.mark.asyncio
async def test_prompt_names_refresh_without_decrypting_values(secret_projects, monkeypatch):
    contexts, _, _, cipher = secret_projects
    context = contexts[0]
    await secrets.create_project_secret(context.project_id, "TOKEN", "private-token")
    await secrets.create_project_secret(context.project_id, "DISABLED_TOKEN", "disabled-private", enabled=False)
    monkeypatch.setattr(cipher, "decrypt", lambda _: pytest.fail("Prompt generation must never decrypt credentials."))
    workspace = WorkspaceRef(locator=context.workspace)
    first = await secrets.project_secret_context(workspace)
    assert "TOKEN" in first and "private-token" not in first and "DISABLED_TOKEN" not in first
    await secrets.update_project_secret(context.project_id, "TOKEN", {"enabled": False})
    assert await secrets.project_secret_context(workspace) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("source,error", [
    ("binding", ProjectWorkspaceError("unlogged-error-detail", "stale_runtime")),
    ("binding", ProjectWorkspaceError("unlogged-error-detail", "migration_required")),
    ("binding", KeyError("unlogged-error-detail")),
    ("binding", NoResultFound("unlogged-error-detail")),
    ("binding", SQLAlchemyError("unlogged-error-detail")),
    ("metadata", SQLAlchemyError("unlogged-error-detail")),
    ("metadata", secrets.ProjectSecretError("unlogged-error-detail", 404)),
])
async def test_unavailable_secret_prompt_context_is_optional(secret_projects, monkeypatch, caplog, source, error):
    contexts, _, projects, _ = secret_projects
    if source == "binding":
        monkeypatch.setattr(projects, "find_binding", AsyncMock(side_effect=error))
    else:
        monkeypatch.setattr(secrets, "list_project_secrets", AsyncMock(side_effect=error))
    with caplog.at_level("WARNING", logger=secrets.__name__):
        assert await secrets.project_secret_context(WorkspaceRef(locator=contexts[0].workspace)) == ""
    assert "Project secret prompt context unavailable" in caplog.text
    assert "unlogged-error-detail" not in caplog.text


@pytest.mark.parametrize("values,text", [
    (["private-token"], "before private-token after"),
    (["token", "token-longer"], "token-longer token"),
    (["abc", "bcde"], "abcde"),
    (["unicode-\u03bb\nkey"], "unicode-\u03bb\nkey"),
])
def test_streaming_redaction_handles_every_split(values, text):
    for split in range(len(text) + 1):
        redactor = SecretRedactor(values)
        result = redactor.feed(text[:split]) + redactor.feed(text[split:]) + redactor.feed("", final=True)
        assert all(value not in result for value in values)
        assert "[REDACTED]" in result


def test_multiline_secret_redaction_handles_terminal_newline_translation():
    for value in ("line-one\nline-two", "line-one\r\nline-two"):
        redactor = SecretRedactor([value])
        output = value.replace("\n", "\r\n")
        result = "".join(redactor.feed(char) for char in output) + redactor.feed("", final=True)
        assert result == "[REDACTED]"


def python_command(source):
    encoded = base64.b64encode(source.encode()).decode()
    argument = f"import base64;exec(base64.b64decode('{encoded}'))"
    if os.name == "nt":
        return f'& "{sys.executable}" -c "{argument}"'
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(argument)}"


@pytest.mark.asyncio
async def test_chat_shell_uses_only_the_github_connection_from_workspace_selection(
    secret_projects, isolated_container, tmp_path, monkeypatch,
):
    from types import SimpleNamespace

    from agent.delivery.http.api.router import _apply_workspace_to_run_params
    from agent.delivery.http.api.schemas import ChatRequest
    from agent.delivery.http.dashboard.routes.workspace import WorkspaceResolveBody, resolve_dashboard_workspace
    from agent.modules.github import repository as github_repository, service as github_module
    from agent.modules.tools.builtin.file.service import CodingService
    from agent.modules.workspaces import repository as thread_repository

    (connected, folder), maker, _, _ = secret_projects
    monkeypatch.setattr(github_repository, "get_async_session", catalog.get_async_session)
    monkeypatch.setattr(thread_repository, "get_async_session", catalog.get_async_session)
    monkeypatch.setattr(github_module, "get_github_settings", lambda **kwargs: SimpleNamespace(enabled=True))
    metadata = {"source": "github", "repository_id": 123, "repository_full_name": "octo/example"}
    ref = WorkspaceRef(locator=connected.locator, metadata=metadata)
    github = isolated_container.github_service
    monkeypatch.setattr(github, "resolve_repository_workspace", AsyncMock(return_value={"workspace": ref.model_dump()}))
    read_token = AsyncMock(return_value="read-token-for-connected-repo")
    monkeypatch.setattr(github.client, "get_repository_read_token", read_token)
    async with maker.begin() as session:
        session.add(GitHubRepositoryBinding(repository_id=123, installation_id=10, full_name="octo/example",
                                            account_login="octo", enabled=False))

    selection = await resolve_dashboard_workspace(
        None, WorkspaceResolveBody(kind="github", backend="local", repository_id=123),
    )
    request = ChatRequest(user_id="dashboard", message="Read the PR", workspace=selection["workspace"])
    await _apply_workspace_to_run_params(request, {"thread_id": connected.thread_id})
    async with maker.begin() as session:
        session.add(ConversationThread(thread_id=connected.thread_id, kind="user"))
        session.add(ConversationThread(thread_id=folder.thread_id, kind="user"))
        session.add(ThreadWorkspace(thread_id=folder.thread_id, project_id=folder.project_id,
                                    project_workspace_id=folder.project_workspace_id))
        unlinked = await session.get(ProjectWorkspace, folder.project_workspace_id)
        unlinked.source_json = WorkspaceRef(locator=folder.locator, metadata=metadata).model_dump_json()

    coding = CodingService(tmp_path / "outputs")
    try:
        assert await coding.resolve_process_secrets(folder) == {}
        assert await coding.resolve_project_secrets(connected) == {}
        result = await coding.execute(
            "bash",
            {
                "command": python_command("import os; print(os.environ['GH_TOKEN'])"),
                "workdir": ".",
                "timeout_seconds": 30,
                "yield_time_ms": 30000,
            },
            connected,
        )
        assert result.status == "success"
        assert "[REDACTED]" in result.content and "read-token-for-connected-repo" not in result.content
        read_token.assert_awaited_once_with(10, 123)

        await secrets.create_project_secret(connected.project_id, "GITHUB_TOKEN", "explicit-project-token")
        assert await coding.resolve_process_secrets(connected) == {"GITHUB_TOKEN": "explicit-project-token"}
        read_token.assert_awaited_once()

        await secrets.delete_project_secret(connected.project_id, "GITHUB_TOKEN")
        switched = WorkspaceRef(backend="modal", locator="sandbox", metadata={"root": "/workspace"})
        async with maker.begin() as session:
            runtime = await session.scalar(select(WorkspaceRuntime).where(
                WorkspaceRuntime.project_workspace_id == connected.project_workspace_id,
            ))
            runtime.execution_json = switched.model_dump_json()
            runtime.generation = 2
        switched_context = replace(
            connected, backend="modal", locator="sandbox", workspace="/workspace", runtime_generation=2,
        )
        assert await coding.resolve_process_secrets(switched_context) == {"GH_TOKEN": "read-token-for-connected-repo"}
        assert read_token.await_count == 2
    finally:
        await coding.processes.close()
        await coding.storage.close()


@pytest.mark.asyncio
async def test_local_chat_gh_uses_server_cli_credentials(secret_projects, isolated_container, tmp_path, monkeypatch):
    from agent.modules.tools.builtin.file.service import CodingService

    (context, _), maker, _, _ = secret_projects
    background = replace(context, thread_id="background-task")
    async with maker.begin() as session:
        for thread, kind in ((context, "user"), (background, "background")):
            session.add(ConversationThread(thread_id=thread.thread_id, kind=kind))
            session.add(ThreadWorkspace(thread_id=thread.thread_id, project_id=thread.project_id,
                                        project_workspace_id=thread.project_workspace_id))

    github = isolated_container.github_service
    monkeypatch.setattr(github, "webhook_enabled", AsyncMock(return_value=False))
    monkeypatch.setenv("GH_TOKEN", "configured-cli-token")
    monkeypatch.setenv("GITHUB_TOKEN", "secondary-cli-token")
    coding = CodingService(tmp_path / "outputs")
    command = "gh pr create --title Example --body Example"
    start = coding.processes.start

    async def run_fake_gh(context, shell_command, cwd, timeout_seconds, shell, *, execution_secrets=None):
        assert shell_command == command
        return await start(context, python_command("import os; print(os.environ['GH_TOKEN'])"),
                           cwd, timeout_seconds, shell, execution_secrets=execution_secrets)

    monkeypatch.setattr(coding.processes, "start", run_fake_gh)
    try:
        result = await coding.execute("bash", {"command": command, "workdir": ".", "timeout_seconds": 30,
                                               "yield_time_ms": 30000}, context)
        assert result.status == "success", result.content
        assert "[REDACTED]" in result.content and "configured-cli-token" not in result.content
        assert await coding.resolve_process_secrets(context, command=command) == {"GH_TOKEN": "configured-cli-token"}
        assert await coding.resolve_process_secrets(context) == {}
        assert await coding.resolve_process_secrets(context, command="echo gh pr create") == {}
        assert await coding.resolve_process_secrets(background, command=command) == {}
        assert await coding.resolve_process_secrets(replace(context, auxiliary=True), command=command) == {}

        await secrets.create_project_secret(context.project_id, "GITHUB_TOKEN", "explicit-project-token")
        assert await coding.resolve_process_secrets(context, command=command) == {"GITHUB_TOKEN": "explicit-project-token"}
        await secrets.delete_project_secret(context.project_id, "GITHUB_TOKEN")
        monkeypatch.delenv("GH_TOKEN")
        assert await coding.resolve_process_secrets(context, command='& "gh.exe" auth status') == {"GH_TOKEN": "secondary-cli-token"}

        switched = WorkspaceRef(backend="modal", locator="sandbox", metadata={"root": "/workspace"})
        async with maker.begin() as session:
            runtime = await session.scalar(select(WorkspaceRuntime).where(
                WorkspaceRuntime.project_workspace_id == context.project_workspace_id,
            ))
            runtime.execution_json = switched.model_dump_json()
            runtime.generation = 2
        remote = replace(context, backend="modal", locator="sandbox", workspace="/workspace", runtime_generation=2)
        assert await coding.resolve_process_secrets(remote, command=command) == {}
    finally:
        await coding.processes.close()
        await coding.storage.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("webhook", [True, False], ids=["webhook", "manual"])
async def test_repository_task_credential_is_scoped_to_the_active_shell_thread(
    secret_projects, isolated_container, tmp_path, monkeypatch, webhook,
):
    from types import SimpleNamespace

    from agent.modules.agent_runtime.background_tasks import TaskStatus
    from agent.modules.github import repository as github_repository, service as github_module
    from agent.modules.tools.builtin.file.service import CodingService

    (active, other), maker, _, _ = secret_projects
    monkeypatch.setattr(github_repository, "get_async_session", catalog.get_async_session)
    monkeypatch.setattr(github_module, "get_github_settings", lambda **kwargs: SimpleNamespace(enabled=True))
    async with maker.begin() as session:
        session.add(GitHubRepositoryBinding(repository_id=123, installation_id=10, full_name="octo/example",
                                            account_login="octo", enabled=webhook))

    task_manager = isolated_container.task_manager
    repository_field = "github_webhook_repository_id" if webhook else "github_manual_repository_id"
    task = task_manager._task_from_record({
        "task_id": "github-task", "thread_id": active.thread_id, "status": "waiting",
        repository_field: 123,
    })
    task_manager._tasks[task.task_id] = task
    read_token = "scoped-github-token"
    resolve_token = AsyncMock(return_value=read_token)
    monkeypatch.setattr(isolated_container.github_service.client, "get_repository_read_token", resolve_token)
    await secrets.create_project_secret(active.project_id, "PROJECT_TOKEN", "project-token")
    service = CodingService(tmp_path / "outputs")
    try:
        assert await service.resolve_process_secrets(other) == {}
        auxiliary = replace(active, auxiliary=True, project_id=None, project_workspace_id=None, runtime_generation=None)
        assert await service.resolve_process_secrets(auxiliary) == {}
        assert await service.resolve_project_secrets(active) == {"PROJECT_TOKEN": "project-token"}
        result = await service.execute(
            "bash",
            {
                "command": python_command("import os; assert os.environ['PROJECT_TOKEN']; print(os.environ['GH_TOKEN'])"),
                "workdir": ".",
                "timeout_seconds": 30,
                "yield_time_ms": 30000,
            },
            active,
        )
        assert result.status == "success"
        assert "[REDACTED]" in result.content and read_token not in result.content
        resolve_token.assert_awaited_once_with(10, 123)
        task.status = TaskStatus.COMPLETED
        assert await service.resolve_process_secrets(active) == {"PROJECT_TOKEN": "project-token"}
    finally:
        await service.processes.close()
        await service.storage.close()


@pytest.mark.asyncio
async def test_process_isolation_and_redaction_before_retention(secret_projects, tmp_path, monkeypatch):
    contexts, _, _, _ = secret_projects
    monkeypatch.setenv("SERVER_API_KEY", "operator-only-key")
    manager = ProcessManager(OutputStore(tmp_path / "outputs"), register_sessions=False)
    try:
        for context, value in zip(contexts, ("first-private-token", "second-private-token")):
            await secrets.create_project_secret(context.project_id, "DEPLOY_TOKEN", value)
        async def start(context):
            source = ("import os,sys; key=os.environ['DEPLOY_TOKEN']; "
                      "assert 'SERVER_API_KEY' not in os.environ; "
                      "sys.stdout.write('start:'+key[:5]); sys.stdout.flush(); "
                      "sys.stdout.write(key[5:]+'\\n'+'x'*60000+key); "
                      "sys.stderr.write(key); sys.stderr.flush()")
            return await manager.start(context, python_command(source), Path(context.workspace), 30, resolve_shell(),
                                       execution_secrets=await secrets.resolve_execution_secrets(context))
        jobs = await asyncio.gather(*(start(context) for context in contexts))
        await asyncio.gather(*(job.finished.wait() for job in jobs))
        for job, raw in zip(jobs, ("first-private-token", "second-private-token")):
            assert job.process.returncode == 0
            assert job.secret_values == ()
            assert raw not in job.head.decode() and raw not in job.tail.decode()
            assert job.path is not None and raw.encode() not in job.path.read_bytes()
            result = await manager.observe(job, preview=True)
            assert raw not in json.dumps(result.to_dict()) and "[REDACTED]" in job.retained_plain()
        assert "DEPLOY_TOKEN" not in os.environ
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_running_process_keeps_snapshot_after_rotation(secret_projects, tmp_path):
    context = secret_projects[0][0]
    await secrets.create_project_secret(context.project_id, "TOKEN", "original-token")
    manager = ProcessManager(OutputStore(tmp_path / "outputs"), register_sessions=False)
    try:
        job = await manager.start(context, python_command("import os,sys; sys.stdin.readline(); print(os.environ['TOKEN'])"),
                                  Path(context.workspace), 30, resolve_shell(),
                                  execution_secrets=await secrets.resolve_execution_secrets(context))
        await secrets.update_project_secret(context.project_id, "TOKEN", {"value": "rotated-token"})
        assert await secrets.resolve_execution_secrets(context) == {"TOKEN": "rotated-token"}
        await secrets.delete_project_secret(context.project_id, "TOKEN")
        await manager.send(job, "continue\n")
        await job.finished.wait()
        assert job.process.returncode == 0 and "[REDACTED]" in job.retained_plain()
        assert "original-token" not in job.retained_plain()
        assert await secrets.resolve_execution_secrets(context) == {}
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["daytona", "modal"])
async def test_sandbox_worker_receives_private_execution_environment(backend, tmp_path):
    root = tmp_path / backend
    root.mkdir()
    worker = SandboxWorker(tmp_path / "outputs", str(root))
    context = InvocationContext("default", str(root), "thread", backend=backend, locator="sandbox")
    request = {"operation": "prepare", "name": "bash", "context": asdict(context), "values": {
        "command": python_command("import os; print('present' if os.environ.get('TOKEN') else 'absent'); print(os.environ['TOKEN'])"),
        "timeout_seconds": 30, "yield_time_ms": 0, "workdir": "."}}
    try:
        prepared = await worker.dispatch(request)
        request.update(operation="execute", execution_secrets={"TOKEN": "sandbox-private-token"},
                       authorized=[permission_identity(item["action"], item["resource"], item["metadata"])
                                   for item in prepared["permissions"]])
        result = await worker.dispatch(request)
        job = worker.processes.jobs[result["data"]["process_id"]]
        await job.finished.wait()
        assert job.process.returncode == 0
        assert "present" in job.retained_plain() and "[REDACTED]" in job.retained_plain()
        assert "sandbox-private-token" not in job.retained_plain()
    finally:
        await worker.processes.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("secret_name", ["GH_TOKEN", "GITHUB_TOKEN"])
async def test_sandbox_git_uses_the_shell_token_without_saving_it(tmp_path, secret_name):
    if shutil.which("git") is None:
        pytest.skip("Git is required for the credential helper test.")
    root = tmp_path / "workspace"
    root.mkdir()
    worker = SandboxWorker(tmp_path / "outputs", str(root))
    context = InvocationContext("default", str(root), "thread", backend="modal", locator="sandbox")
    source = r"""
import os
import shlex
import subprocess
from pathlib import Path

env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
subprocess.run(["git", "init", "--quiet"], env=env, check=True)
store = Path.cwd() / ".git" / "test-credentials"
helper = "store --file=" + shlex.quote(store.as_posix())
subprocess.run(["git", "config", "--local", "credential.helper", helper], env=env, check=True)

identity = "protocol=https\nhost=github.com\npath=octo/example.git\n\n"
result = subprocess.run(["git", "credential", "fill"], input=identity, env=env, capture_output=True, text=True)
assert result.returncode == 0, result.stderr
token = os.environ.get("GH_TOKEN") or os.environ["GITHUB_TOKEN"]
assert set(result.stdout.splitlines()) >= {"username=x-access-token", "password=" + token}

subprocess.run(["git", "credential", "approve"], input=result.stdout, env=env, text=True, check=True)
assert not store.exists()
assert token not in Path(".git/config").read_text()
other = subprocess.run(["git", "credential", "fill"], input=identity.replace("github.com", "example.invalid"),
                       env=env, capture_output=True, text=True)
assert other.returncode and token not in other.stdout
print("credential verified")
"""
    request = {"operation": "prepare", "name": "bash", "context": asdict(context), "values": {
        "command": python_command(source), "timeout_seconds": 30, "yield_time_ms": 0, "workdir": ".",
    }}
    try:
        prepared = await worker.dispatch(request)
        request.update(operation="execute", execution_secrets={secret_name: "scoped-read-token"},
                       authorized=[permission_identity(item["action"], item["resource"], item["metadata"])
                                   for item in prepared["permissions"]])
        result = await worker.dispatch(request)
        job = worker.processes.jobs[result["data"]["process_id"]]
        await job.finished.wait()
        assert job.process.returncode == 0, job.retained_plain()
        assert "credential verified" in job.retained_plain()
    finally:
        await worker.processes.close()


@pytest.mark.asyncio
async def test_skill_collision_fails_before_start(tmp_path):
    manager = ProcessManager(OutputStore(tmp_path / "outputs"), register_sessions=False)
    context = InvocationContext("default", str(tmp_path), "thread", skill_environment=(("SERVICE_ROOT", "/skill"),))
    try:
        with pytest.raises(CodingError, match="conflicts"):
            await manager.start(context, "exit 0", tmp_path, 30, resolve_shell(), execution_secrets={"SERVICE_ROOT": "private"})
        assert manager.jobs == {}
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_coding_service_resolves_secrets_for_project_and_child_tasks(secret_projects, tmp_path, isolated_container):
    from agent.modules.tools.builtin.file.adapter import SCHEMAS
    from agent.modules.tools.builtin.file.models import ToolDefinition
    from agent.modules.tools.builtin.file.service import CodingService
    context = secret_projects[0][0]
    maker = secret_projects[1]
    async with maker() as session:
        for thread_id in (context.thread_id, "background-task"):
            session.add(ThreadWorkspace(thread_id=thread_id, project_id=context.project_id,
                                        project_workspace_id=context.project_workspace_id))
        await session.commit()
    await secrets.create_project_secret(context.project_id, "TOKEN", "project-service-private")
    service = CodingService(tmp_path / "coding-outputs")
    isolated_container._coding_service = service
    isolated_container._tool_runtime = service.runtime

    async def execute(parsed, ctx, runtime):
        return await runtime.execute("bash", parsed.model_dump(), ctx)

    definition = ToolDefinition("bash", "bash", SCHEMAS["bash"], execute)
    try:
        for thread_id in (context.thread_id, "background-task", context.thread_id + ":sub:child"):
            result = await service.invoke(definition, {"command": python_command(
                "import os; assert os.environ['TOKEN']; print(os.environ['TOKEN'])"), "yield_time_ms": 1000},
                replace(context, thread_id=thread_id, project_id=None, project_workspace_id=None, runtime_generation=None))
            assert result.error is None, result
            job = service.processes.jobs[result.data["process_id"]]
            await job.finished.wait()
            assert job.process.returncode == 0 and "[REDACTED]" in job.retained_plain()
            assert "project-service-private" not in json.dumps(result.model_dump())
    finally:
        await service.processes.close()


@pytest.mark.asyncio
async def test_management_requires_admin_authentication():
    from agent.delivery.http.dashboard.router import router
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        for method, url, body in (
            ("GET", "/dashboard-api/projects/1/secrets", None),
            ("POST", "/dashboard-api/projects/1/secrets", {"name": "TOKEN", "value": "private"}),
            ("PATCH", "/dashboard-api/projects/1/secrets/TOKEN", {"enabled": False}),
            ("DELETE", "/dashboard-api/projects/1/secrets/TOKEN", None),
        ):
            assert (await client.request(method, url, json=body)).status_code == 401


@pytest.mark.asyncio
async def test_denied_command_never_resolves_credentials(tmp_path, isolated_container, monkeypatch):
    from unittest.mock import AsyncMock
    from agent.modules.tools.builtin.file.adapter import SCHEMAS
    from agent.modules.tools.builtin.file.models import PermissionRule, ToolDefinition
    from agent.modules.tools.builtin.file.service import CodingService
    service = CodingService(tmp_path / "output")
    isolated_container._coding_service = service
    isolated_container._tool_runtime = service.runtime
    resolver = AsyncMock(side_effect=AssertionError("Denied commands must not load credentials."))
    monkeypatch.setattr(service, "resolve_process_secrets", resolver)
    context = InvocationContext("default", str(tmp_path), "thread", permission_rules=(
        PermissionRule(action="shell", resource="*", effect="deny"),))

    async def execute(parsed, ctx, runtime):
        return await runtime.execute("bash", parsed.model_dump(), ctx)

    try:
        result = await service.invoke(ToolDefinition("bash", "bash", SCHEMAS["bash"], execute), {"command": "exit 0"}, context)
        assert result.error.code == "permission_denied"
        resolver.assert_not_awaited()
        assert service.processes.jobs == {}
    finally:
        await service.processes.close()
