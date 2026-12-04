"""Exercise Git workspace actions without publishing to a live provider."""

from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
import httpx
import pytest
import pytest_asyncio

from agent.delivery.http.dashboard.routes import workspace_git
from agent.modules.workspaces import WorkspaceRef
from agent.modules.workspaces.backends import CommandResult
from agent.modules.workspaces.git import GitRemoteState, GitState, WorkspaceGit, WorkspaceGitError, github_repository
from agent.modules.workspaces.service import get_workspace_diff


def git_at(path: Path, *args: str) -> str:
    git = shutil.which("git")
    if not git:
        pytest.skip("Git is required for this test")
    result = subprocess.run([git, *args], cwd=path, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stderr or result.stdout
    return result.stdout.strip()


def git_author(path: Path) -> None:
    git_at(path, "config", "user.name", "Test Writer")
    git_at(path, "config", "user.email", "writer@example.invalid")
    git_at(path, "config", "commit.gpgsign", "false")


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "checkout"
    repo.mkdir()
    git_at(repo, "init", "-b", "main")
    git_author(repo)
    (repo / "tracked.txt").write_text("original\n", encoding="utf-8")
    git_at(repo, "add", "tracked.txt")
    git_at(repo, "commit", "-m", "Initial commit")
    return repo


@pytest.mark.asyncio
async def test_selected_changes_and_commit_preserve_unstaged_content(checkout):
    repo = await WorkspaceGit.open(WorkspaceRef(locator=str(checkout)))
    tracked = checkout / "tracked.txt"
    tracked.write_text("staged\n", encoding="utf-8")
    (checkout / "--other file.txt").write_text("untracked\n", encoding="utf-8")
    state = await repo.status()
    assert state is not None
    assert set(state.changes) == {"tracked.txt", "--other file.txt"}
    await repo.stage(state, ["tracked.txt"], unstage=False)
    tracked.write_text("unstaged\n", encoding="utf-8")
    state = await repo.status()
    assert state.changes["tracked.txt"].staged and state.changes["tracked.txt"].unstaged
    for mode, expected in [("staged", "+staged"), ("unstaged", "+unstaged")]:
        diff = get_workspace_diff(working_dir=str(checkout), path="tracked.txt", mode=mode)["diff"]
        assert expected in diff
        assert ("+unstaged" if mode == "staged" else "+staged") not in diff
    head = await repo.commit(state, "Review selected changes", "", "")
    assert git_at(checkout, "show", f"{head}:tracked.txt") == "staged"
    assert tracked.read_text(encoding="utf-8").strip() == "unstaged"
    assert git_at(checkout, "status", "--short").count("other file.txt") == 1
    state = await repo.status()
    await repo.stage(state, ["--other file.txt"], unstage=False)
    state = await repo.status()
    await repo.stage(state, ["--other file.txt"], unstage=True)
    assert (await repo.status()).changes["--other file.txt"].unstaged


@pytest.mark.asyncio
async def test_unstage_rename_and_unborn_index(tmp_path, checkout):
    repo = await WorkspaceGit.open(WorkspaceRef(locator=str(checkout)))
    git_at(checkout, "mv", "tracked.txt", "renamed.txt")
    state = await repo.status()
    assert state.changes["renamed.txt"].old_path == "tracked.txt"
    await repo.stage(state, ["renamed.txt"], unstage=True)
    assert git_at(checkout, "diff", "--cached", "--name-only") == ""
    assert (checkout / "renamed.txt").is_file()

    unborn = tmp_path / "empty"
    unborn.mkdir()
    git_at(unborn, "init", "-b", "main")
    repo = await WorkspaceGit.open(WorkspaceRef(locator=str(unborn)))
    (unborn / "file.txt").write_text("new", encoding="utf-8")
    state = await repo.status()
    assert state.branch == "main" and not state.head
    await repo.stage(state, ["file.txt"], unstage=False)
    await repo.stage(await repo.status(), ["file.txt"], unstage=True)
    assert git_at(unborn, "status", "--short") == "?? file.txt"


@pytest.mark.asyncio
async def test_clean_published_branch_can_offer_a_pull_request_without_fetching(checkout):
    git_at(checkout, "remote", "add", "origin", "https://github.com/team/project.git")
    git_at(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    git_at(checkout, "switch", "-c", "kai/topic")
    git_at(checkout, "commit", "--allow-empty", "-m", "Topic")
    git_at(checkout, "update-ref", "refs/remotes/origin/kai/topic", "HEAD")
    ref = WorkspaceRef(locator=str(checkout), metadata={"repository_full_name": "team/project", "default_branch": "main"})
    git = await WorkspaceGit.open(ref)
    state = await git.status()
    assert state.changes == {} and not state.pending_push and state.pr_candidate


@pytest.mark.asyncio
async def test_push_uses_explicit_branch_and_rejects_non_fast_forward(tmp_path, checkout):
    bare = tmp_path / "remote.git"
    git_at(tmp_path, "init", "--bare", "-b", "main", str(bare))
    git_at(checkout, "remote", "add", "origin", str(bare))
    git_at(checkout, "push", "-u", "origin", "main")
    git_at(checkout, "remote", "set-head", "origin", "main")
    repo = await WorkspaceGit.open(WorkspaceRef(locator=str(checkout)))
    state = await repo.status()
    assert state.default_branch == "main" and not state.pending_push
    destination = await repo.destination(state)
    remote = await destination.refs()
    assert remote.default_branch == "main"
    with pytest.raises(WorkspaceGitError, match="feature branch"):
        await destination.push(state, remote)

    await repo.create_branch("kai/review")
    (checkout / "tracked.txt").write_text("new content", encoding="utf-8")
    await repo.stage(await repo.status(), ["tracked.txt"], unstage=False)
    await repo.commit(await repo.status(), "Topic", "", "")
    state = await repo.status()
    assert state.pending_push
    await destination.push(state, remote)
    assert git_at(bare, "rev-parse", "refs/heads/kai/review") == state.head
    current = await destination.refs()
    await destination.push(state, current)

    other = tmp_path / "other"
    git_at(tmp_path, "clone", "-b", "kai/review", str(bare), str(other))
    git_author(other)
    (other / "remote.txt").write_text("remote", encoding="utf-8")
    git_at(other, "add", "remote.txt")
    git_at(other, "commit", "-m", "Remote edit")
    git_at(other, "push", "origin", "kai/review")
    (checkout / "tracked.txt").write_text("local", encoding="utf-8")
    await repo.stage(await repo.status(), ["tracked.txt"], unstage=False)
    await repo.commit(await repo.status(), "Local edit", "", "")
    with pytest.raises(WorkspaceGitError) as error:
        await destination.push(await repo.status(), await destination.refs())
    assert error.value.code == "git_non_fast_forward"


@pytest.mark.asyncio
async def test_initial_push_sets_the_upstream_and_protects_the_default_branch(tmp_path, checkout):
    bare = tmp_path / "remote.git"
    git_at(tmp_path, "init", "--bare", "-b", "main", str(bare))
    git_at(checkout, "remote", "add", "origin", str(bare))
    repo = await WorkspaceGit.open(WorkspaceRef(locator=str(checkout)))
    state = await repo.status()
    destination = await repo.destination(state)
    empty = await destination.refs()
    assert empty.heads == {}
    await destination.push(state, empty)
    remote = await destination.refs()
    assert remote.heads == {"main": state.head} and remote.default_branch == "main"
    await repo.record_push(state, remote.default_branch)
    current = await repo.status()
    assert current.can_pull and current.upstream == "origin/main"
    assert current.default_branch == "main" and current.ahead == current.behind == 0
    with pytest.raises(WorkspaceGitError, match="feature branch"):
        await destination.push(current, remote)


@pytest.mark.asyncio
async def test_fetch_switch_and_pull_do_not_overwrite_local_changes(tmp_path, checkout):
    bare = tmp_path / "remote.git"
    git_at(tmp_path, "init", "--bare", "-b", "main", str(bare))
    git_at(checkout, "remote", "add", "origin", str(bare))
    git_at(checkout, "push", "-u", "origin", "main")
    upstream = tmp_path / "upstream"
    git_at(tmp_path, "clone", str(bare), str(upstream))
    git_author(upstream)
    git_at(upstream, "switch", "-c", "topic")
    (upstream / "tracked.txt").write_text("topic version\n", encoding="utf-8")
    git_at(upstream, "commit", "-am", "Topic update")
    git_at(upstream, "push", "origin", "topic")

    repo = await WorkspaceGit.open(WorkspaceRef(locator=str(checkout)))
    state = await repo.status()
    assert state.can_pull and list(state.local_heads) == ["main"]
    destination = await repo.destination(state, fetch=True)
    await destination.fetch(state)
    fetched = await repo.status()
    assert fetched.head == state.head and fetched.branch == "main"
    assert fetched.tracking_heads["topic"] == git_at(upstream, "rev-parse", "HEAD")
    await repo.switch_branch(fetched, "topic", track=True)
    tracked = checkout / "tracked.txt"
    assert tracked.read_text(encoding="utf-8") == "topic version\n"
    current = await repo.status()
    assert current.upstream == "origin/topic" and current.can_pull
    tracked.write_text("unsaved edit\n", encoding="utf-8")
    with pytest.raises(WorkspaceGitError, match="local changes"):
        await repo.switch_branch(await repo.status(), "main", track=False)
    with pytest.raises(WorkspaceGitError) as dirty:
        await repo.pull(await repo.status(), destination)
    assert dirty.value.code == "git_dirty_worktree"
    assert tracked.read_text(encoding="utf-8") == "unsaved edit\n"
    git_at(checkout, "restore", "tracked.txt")
    (upstream / "tracked.txt").write_text("fast-forward version\n", encoding="utf-8")
    git_at(upstream, "commit", "-am", "Fast-forward update")
    git_at(upstream, "push", "origin", "topic")
    assert await repo.pull(await repo.status(), destination) == git_at(upstream, "rev-parse", "HEAD")
    assert tracked.read_text(encoding="utf-8") == "fast-forward version\n"

    git_at(upstream, "commit", "--allow-empty", "-m", "Remote update")
    git_at(upstream, "push", "origin", "topic")
    git_at(checkout, "commit", "--allow-empty", "-m", "Local update")
    diverged = await repo.status()
    with pytest.raises(WorkspaceGitError) as conflict:
        await repo.pull(diverged, destination)
    assert conflict.value.code == "git_non_fast_forward"
    current = await repo.status()
    assert (current.head, current.ahead, current.behind, current.changes) == (diverged.head, 1, 1, {})
    await repo.switch_branch(current, "main", track=False)
    assert (await repo.status()).branch == "main"


@pytest_asyncio.fixture
async def git_api(tmp_path, isolated_container, checkout, monkeypatch):
    from agent.modules.conversations import ConversationThread
    from agent.modules.projects import get_project_workspace_service
    from agent.modules.projects.service import add_project
    from agent.modules.projects.storage import LocalProjectStorage
    from agent.modules.projects.workspaces import ProjectWorkspaceService
    from agent.modules.workspaces import remember_thread_workspace_ref
    from agent.shared.infrastructure.db import Base, close_async_engine, initialize_async_engine, load_orm_models
    from agent.shared.infrastructure.db.session import get_async_session

    load_orm_models()
    await initialize_async_engine(metadata=Base.metadata)
    isolated_container._persistence_ready = True
    isolated_container._project_workspace_service = ProjectWorkspaceService(isolated_container, storage=LocalProjectStorage(tmp_path / "storage"))
    projects = get_project_workspace_service()
    # These test conversations have no graph checkpoints; the workspace run lease is real.
    monkeypatch.setattr(projects.switcher, "_assert_no_interrupts", AsyncMock())
    project = await add_project(WorkspaceRef(locator=str(checkout)))
    binding = await projects.binding(project["id"])
    for thread in ("git-conversation", "shared-conversation"):
        await remember_thread_workspace_ref(thread, binding)
        async with await get_async_session() as session:
            session.add(ConversationThread(thread_id=thread, platform="api", kind="user"))
            await session.commit()
    await remember_thread_workspace_ref("unbound-conversation", WorkspaceRef(locator=str(checkout / "subfolder")))
    (checkout / "subfolder").mkdir()
    async with await get_async_session() as session:
        session.add(ConversationThread(thread_id="unbound-conversation", platform="api", kind="user"))
        await session.commit()
    new = tmp_path / "new-checkout"
    new.mkdir()
    project = await add_project(WorkspaceRef(locator=str(new)))
    await remember_thread_workspace_ref("new-git-conversation", await projects.binding(project["id"]))
    async with await get_async_session() as session:
        session.add(ConversationThread(thread_id="new-git-conversation", platform="api", kind="user"))
        await session.commit()
    app = FastAPI()
    app.include_router(workspace_git.router)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            yield http, projects, binding
    finally:
        await projects.close()
        await close_async_engine()


@pytest.mark.asyncio
async def test_git_api_checks_session_revision_and_reserves_the_shared_workspace(git_api, checkout):
    http, projects, binding = git_api
    thread_id = "git-conversation"
    (checkout / "tracked.txt").write_text("first", encoding="utf-8")
    url = "/dashboard-api/workspace/git"
    status = (await http.get(f"{url}/status", params={"thread_id": thread_id})).json()
    assert status["work_pending"] and status["unstaged_count"] == 1
    stage = {"thread_id": thread_id, "revision": status["revision"], "action": "stage", "paths": ["tracked.txt"]}
    with projects.switcher.run_lease(binding.project_workspace_id):
        response = await http.post(f"{url}/actions", json=stage)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "workspace_busy"
    with projects.switcher.run_lease(None, ref=WorkspaceRef(locator=str(checkout / "subfolder"))):
        response = await http.post(f"{url}/actions", json=stage)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "workspace_busy"
    response = await http.post(f"{url}/actions", json=stage)
    assert response.status_code == 200, response.text
    assert response.json()["persistence"]["saved"]
    response = await http.post(f"{url}/actions", json=stage)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "stale_git_status"
    shared = (await http.get(f"{url}/status", params={"thread_id": "shared-conversation"})).json()
    assert shared["staged_count"] == 1 and status["revision"] != shared["revision"]
    nested = (await http.get(f"{url}/status", params={"thread_id": "unbound-conversation"})).json()
    assert nested["is_git_repo"] and "repository root" in nested["read_only_reason"]
    assert not projects.switcher.switching


async def git_request(http, action, *, thread_id="git-conversation", **fields):
    url = "/dashboard-api/workspace/git"
    response = await http.get(f"{url}/status", params={"thread_id": thread_id})
    assert response.status_code == 200, response.text
    status = response.json()
    return await http.post(f"{url}/actions", json={
        "thread_id": thread_id, "revision": status["revision"], "remote": status.get("remote", ""), "action": action, **fields,
    })


@pytest.mark.asyncio
async def test_git_commit_preserves_author_and_uses_configurable_bot_attribution(git_api, checkout, isolated_container):
    from agent.shared.config.database_source import DatabaseConfigSource

    http, _, _ = git_api
    settings = isolated_container.config_service
    source = DatabaseConfigSource(isolated_container.database_url)
    settings.add_source(source)
    bot = "Co-authored-by: Kai Agent <123+kai[bot]@users.noreply.github.com>"

    async def commit(message, **fields):
        (checkout / "tracked.txt").write_text(message, encoding="utf-8")
        staged = await git_request(http, "stage", paths=["tracked.txt"])
        assert staged.status_code == 200, staged.text
        response = await git_request(http, "commit", message=message, **fields)
        assert response.status_code == 200, response.text
        assert git_at(checkout, "log", "-1", "--format=%an <%ae>") == "Test Writer <writer@example.invalid>"
        return git_at(checkout, "log", "-1", "--format=%B")

    try:
        assert await commit("Use the default author") == "Use the default author"
        settings.update_setting("git.commit_attribution", "user_and_bot")
        settings.update_setting("git.bot_email", "123+kai[bot]@users.noreply.github.com")
        status = await http.get("/dashboard-api/workspace/git/status", params={"thread_id": "git-conversation"})
        assert status.json()["commit_attribution"] == "user_and_bot"
        assert status.json()["bot_coauthor"] == bot.removeprefix("Co-authored-by: ")
        assert await commit("Keep the author\n\nAnd keep this body.") == f"Keep the author\n\nAnd keep this body.\n\n{bot}"
        assert await commit("Credit only the user this time", attribution="user_only") == "Credit only the user this time"
        assert settings.get("git.commit_attribution") == "user_and_bot"
        message = f"Keep existing credit\n\n{bot}\nCo-authored-by: Another Writer <another@example.invalid>"
        assert await commit(message) == message
    finally:
        source.close()


@pytest.mark.asyncio
async def test_git_api_initializes_and_bulk_stages_an_unborn_branch(git_api, tmp_path):
    http, _, _ = git_api
    thread = "new-git-conversation"
    path = tmp_path / "new-checkout"
    status = await http.get("/dashboard-api/workspace/git/status", params={"thread_id": thread})
    assert status.json()["can_init"] and not status.json()["is_git_repo"]
    request = {"thread_id": thread, "revision": status.json()["revision"], "action": "init"}
    init = await http.post("/dashboard-api/workspace/git/actions", json=request)
    assert init.status_code == 200, init.text
    assert init.json()["branch"] == "main" and init.json()["persistence"]["saved"]
    repeated = await http.post("/dashboard-api/workspace/git/actions", json=request)
    assert repeated.status_code == 409
    git_author(path)
    for number in range(501):
        (path / f"file {number}.txt").write_text("initial\n", encoding="utf-8")
    internal = path / ".k41-agent"
    internal.mkdir(exist_ok=True)
    (internal / "internal.txt").write_text("internal\n", encoding="utf-8")
    stage = await git_request(http, "stage_all", thread_id=thread)
    assert stage.status_code == 200, stage.text
    assert len(git_at(path, "diff", "--cached", "--name-only").splitlines()) == 501
    unstage = await git_request(http, "unstage_all", thread_id=thread)
    assert unstage.status_code == 200, unstage.text
    assert git_at(path, "diff", "--cached", "--name-only") == ""
    assert (path / "file 500.txt").read_text(encoding="utf-8") == "initial\n"
    await git_request(http, "stage_all", thread_id=thread)
    (path / "file 0.txt").write_text("new worktree edit\n", encoding="utf-8")
    commit = await git_request(http, "commit", thread_id=thread, message="First commit")
    assert commit.status_code == 200, commit.text
    assert git_at(path, "show", "HEAD:file 0.txt") == "initial"
    assert (path / "file 0.txt").read_text(encoding="utf-8") == "new worktree edit\n"


@pytest.fixture
def github_creation(git_api, monkeypatch):
    from agent.modules.github import get_github_automation_service

    organization = {"id": 8, "account": {"login": "team", "type": "Organization"},
                    "permissions": {"repository_creation": "write"}, "repository_selection": "selected"}
    repo = {"id": 29, "full_name": "team/new-project", "owner": {"login": "team"}, "default_branch": "main"}
    settings = SimpleNamespace(is_configured=True, enabled=True, default_agent="default", trigger_label="kai", mention_triggers=())
    client = SimpleNamespace(
        list_installations=AsyncMock(return_value=[{**organization, "id": 9, "permissions": {}}, organization]),
        get_installation=AsyncMock(return_value=organization),
        create_repository=AsyncMock(side_effect=lambda **args: {**repo, "private": args["private"]}),
        get_repository_installation=AsyncMock(return_value=organization),
        get_installation_repository=AsyncMock(return_value={**repo, "private": True}),
    )
    service = SimpleNamespace(client=client, settings=settings, store=get_github_automation_service().store)
    monkeypatch.setattr(workspace_git, "get_github_automation_service", lambda: service)
    return client, organization


@pytest.mark.parametrize("visibility", ["private", "public"])
@pytest.mark.asyncio
async def test_create_github_repo_attaches_origin_and_links_the_verified_installation(git_api, github_creation, checkout, visibility):
    http, _, _ = git_api
    client, _ = github_creation
    owners = await http.get("/dashboard-api/workspace/git/github-owners", params={"thread_id": "git-conversation"})
    assert owners.json()["owners"] == [{"installation_id": 8, "login": "team", "account_type": "Organization"}]
    created = await git_request(http, "create_repo", name="new-project", installation_id=8, visibility=visibility)
    assert created.status_code == 200, created.text
    assert created.json()["url"] == "https://github.com/team/new-project"
    assert created.json()["remote"] == "origin" and created.json()["visibility"] == visibility
    client.create_repository.assert_awaited_once_with(installation_id=8, owner="team", account_type="Organization",
                                                     name="new-project", private=visibility == "private", permission="repository_creation")
    assert git_at(checkout, "remote", "get-url", "origin") == "https://github.com/team/new-project.git"
    assert git_at(checkout, "for-each-ref", "refs/remotes") == ""
    status = await http.get("/dashboard-api/workspace/git/status", params={"thread_id": "shared-conversation"})
    assert status.json()["pr_mode"] == "app" and status.json()["can_push"]
    again = await git_request(http, "create_repo", name="other", installation_id=8, visibility=visibility)
    assert again.status_code == 409 and client.create_repository.await_count == 1


@pytest.mark.asyncio
async def test_create_github_repo_rejects_missing_permission_and_taken_names(git_api, github_creation, checkout):
    http, _, _ = git_api
    client, installation = github_creation
    client.get_installation.return_value = {**installation, "permissions": {}}
    fields = {"name": "new-project", "installation_id": 8, "visibility": "private"}
    denied = await git_request(http, "create_repo", **fields)
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "github_access_required"
    client.create_repository.assert_not_awaited()
    client.get_installation.return_value = installation
    api_request = httpx.Request("POST", "https://api.github.com/orgs/team/repos")
    client.create_repository.side_effect = httpx.HTTPStatusError("Name taken", request=api_request, response=httpx.Response(422))
    taken = await git_request(http, "create_repo", **fields)
    assert taken.status_code == 409 and taken.json()["detail"]["code"] == "github_repository_rejected"
    assert git_at(checkout, "remote") == ""


@pytest.mark.parametrize("failure", ["add_remote", "link"])
@pytest.mark.asyncio
async def test_git_connect_recovers_after_remote_creation(git_api, github_creation, checkout, monkeypatch, failure):
    http, _, _ = git_api
    client, installation = github_creation
    if failure == "add_remote":
        original = WorkspaceGit.add_origin
        monkeypatch.setattr(WorkspaceGit, "add_origin", AsyncMock(side_effect=WorkspaceGitError("Could not write config.")))
    else:
        client.get_repository_installation.side_effect = [httpx.ConnectError("Not available"), installation]
    created = await git_request(http, "create_repo", name="new-project", installation_id=8, visibility="private")
    assert created.status_code == 200 and created.json()["repository_created"]
    assert created.json()["warning"] and created.json()["url"] == "https://github.com/team/new-project"
    if failure == "add_remote":
        monkeypatch.setattr(WorkspaceGit, "add_origin", original)
    connected = await git_request(http, "add_remote", url=created.json()["url"] + ".git")
    assert connected.status_code == 200 and not connected.json().get("warning"), connected.text
    assert git_at(checkout, "remote", "get-url", "origin") == created.json()["url"] + ".git"
    assert client.create_repository.await_count == 1
    status = await http.get("/dashboard-api/workspace/git/status", params={"thread_id": "git-conversation"})
    assert status.json()["pr_mode"] == "app"


@pytest.mark.asyncio
async def test_pr_retry_uses_the_published_branch_and_returns_an_existing_pr(monkeypatch):
    checkout = SimpleNamespace()
    binding = SimpleNamespace(full_name="team/project", installation_id=2, repository_id=3)
    state = GitState("", "/work", branch="work/topic", head="a" * 40, remote="origin", remote_url="git@github.com:team/project.git")
    base = {"main": "b" * 40}
    remote = GitRemoteState("main", dict(base))
    client = SimpleNamespace(
        get_repository_publish_token=AsyncMock(return_value="test-token"),
        find_open_pull_request=AsyncMock(side_effect=[None, {"number": 42}]),
        create_pull_request=AsyncMock(side_effect=httpx.ConnectError("response lost")),
    )
    monkeypatch.setattr(workspace_git, "get_github_automation_service", lambda: SimpleNamespace(client=client))
    monkeypatch.setattr(workspace_git, "_app_binding", AsyncMock(return_value=binding))
    destination = SimpleNamespace(refs=AsyncMock(return_value=remote), push=AsyncMock())
    repo = SimpleNamespace(destination=AsyncMock(return_value=destination))
    request = workspace_git.GitPullRequest(action="create_pr", thread_id="thread", revision="a" * 64,
                                           base="main", title="Topic changes", body="Summary")
    with pytest.raises(WorkspaceGitError, match="Branch work/topic is published"):
        await workspace_git._publish(checkout, repo, state, request, binding)
    remote.heads[state.branch] = state.head
    result = await workspace_git._publish(checkout, repo, state, request, binding)
    assert result["url"] == "https://github.com/team/project/pull/42"
    assert client.create_pull_request.await_count == 1
    assert client.create_pull_request.await_args.kwargs["token"] == "test-token"
    assert github_repository("https://github.com@wrong.example/team/project.git") == ""

    result = await workspace_git._publish(checkout, repo, state, request, None)
    assert result["url"] == "https://github.com/team/project/compare/main...work%2Ftopic?quick_pull=1"
    assert destination.push.await_count == 2


@pytest.mark.asyncio
async def test_app_write_token_is_repo_scoped_and_not_in_the_sandbox_command(monkeypatch):
    from agent.modules.github.client import GitHubAppClient

    client = GitHubAppClient.__new__(GitHubAppClient)
    create_token = AsyncMock(return_value=SimpleNamespace(token="test-token"))
    monkeypatch.setattr(client, "_create_installation_token", create_token)
    assert await client.get_repository_publish_token(4, 7) == "test-token"
    create_token.assert_awaited_once_with(4, scope={
        "repository_ids": [7], "permissions": {"contents": "write", "pull_requests": "write"},
    })

    sandbox = SimpleNamespace(
        root="/workspace/project",
        execute_coding_command=AsyncMock(side_effect=[CommandResult("/tmp/k41-workspace-git.a1234567", 0),
                                                      CommandResult("", 0), CommandResult("", 0)]),
        upload_coding_file=AsyncMock(),
    )
    git = WorkspaceGit(WorkspaceRef(backend="daytona", locator="sandbox"), sandbox)
    secret = "Authorization: Basic b3BlcmF0aW9uLXNlY3JldA=="
    await git.run("ls-remote", "origin", auth=("https://github.com/team/project.git", secret))
    sandbox.upload_coding_file.assert_awaited_once_with(secret.encode(), "/tmp/k41-workspace-git.a1234567/header")
    assert all(secret not in request.args[0] for request in sandbox.execute_coding_command.await_args_list)
    assert sandbox.execute_coding_command.await_args.args[0].startswith("rm -f -- /tmp/k41-workspace-git.a1234567/header")
