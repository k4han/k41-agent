from datetime import datetime, timedelta
import importlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import BackgroundTasks, FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.requests import Request

from agent.delivery.http.dashboard.auth_router import router as auth_router
from agent.delivery.http.dashboard.router import router as dashboard_router
from agent.delivery.http.dashboard.spa import STATIC_DIR
from agent.modules.admin_auth import get_current_admin
from agent.modules.channels import ChannelManager
from agent.modules.workspaces import bind_workspace_ref

_DASHBOARD_ROUTE_MODULES = (
    "agent.delivery.http.dashboard.routes.helpers.deps",
    "agent.delivery.http.dashboard.routes.helpers.sse",
    "agent.delivery.http.dashboard.routes.helpers.workspace",
    "agent.delivery.http.dashboard.routes.helpers.scheduler",
    "agent.delivery.http.dashboard.routes.helpers.identities",
    "agent.delivery.http.dashboard.routes.helpers.providers",
    "agent.delivery.http.dashboard.routes.helpers.settings",
    "agent.delivery.http.dashboard.routes.helpers.agents",
    "agent.modules.conversations.history",
    "agent.delivery.http.dashboard.routes.conversations",
    "agent.delivery.http.dashboard.routes.scheduler",
    "agent.delivery.http.dashboard.routes.workspace",
    "agent.delivery.http.dashboard.routes.tasks",
    "agent.delivery.http.dashboard.routes.github",
    "agent.delivery.http.dashboard.routes.dashboard",
    "agent.delivery.http.dashboard.routes.agents",
    "agent.delivery.http.dashboard.routes.channels",
    "agent.delivery.http.dashboard.routes.providers",
    "agent.delivery.http.dashboard.routes.skills",
    "agent.delivery.http.dashboard.routes.settings",
    "agent.delivery.http.dashboard.routes.spa",
)


def _patch_dashboard_attr(monkeypatch: pytest.MonkeyPatch, name: str, value) -> None:
    patched = False
    for mod_name in _DASHBOARD_ROUTE_MODULES:
        mod = importlib.import_module(mod_name)
        if hasattr(mod, name):
            monkeypatch.setattr(mod, name, value)
            patched = True
    if not patched:
        raise AttributeError(f"No dashboard route module exposes {name!r}")


def _dashboard_attr(name: str):
    for mod_name in _DASHBOARD_ROUTE_MODULES:
        mod = importlib.import_module(mod_name)
        if hasattr(mod, name):
            return getattr(mod, name)
    raise AttributeError(f"No dashboard route module exposes {name!r}")


async def idle_runner() -> None:
    return None


class DateTrigger:
    pass


class FakeJob:
    def __init__(self, trigger: object, kwargs: dict, next_run_time: datetime | None):
        self.id = "job-1"
        self.trigger = trigger
        self.kwargs = kwargs
        self.next_run_time = next_run_time


class FakeScheduler:
    timezone = ZoneInfo("Asia/Bangkok")

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.jobs: dict[str, FakeJob] = {}

    def add_job(self, func, trigger: str, kwargs: dict, **trigger_args) -> FakeJob:
        self.calls.append(
            {
                "func": func,
                "trigger": trigger,
                "kwargs": kwargs,
                "trigger_args": trigger_args,
            }
        )
        job = FakeJob(DateTrigger(), kwargs, trigger_args.get("run_date"))
        self.jobs[job.id] = job
        return job

    def get_job(self, job_id: str) -> FakeJob | None:
        return self.jobs.get(job_id)


def _create_dashboard_client(channel_manager: ChannelManager) -> TestClient:
    from agent.shared.config import ConfigService
    from agent.shared.config.default_source import DefaultConfigSource

    app = FastAPI()
    app.state.channel_manager = channel_manager
    app.state.config_service = ConfigService(sources=[DefaultConfigSource()])
    app.include_router(dashboard_router)

    async def mock_admin(_: Request) -> str:
        return "test_admin"

    app.dependency_overrides[get_current_admin] = mock_admin
    return TestClient(app)


def _require_git() -> str:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is required for workspace diff tests")
    return git


def _run_git(repo: Path, *args: str) -> None:
    git = _require_git()
    result = subprocess.run(
        [git, *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def _workspace_payload(path: str | Path) -> dict:
    return {
        "backend": "local",
        "locator": str(path),
        "label": str(path),
        "metadata": {},
    }


def _absolute(path: str | Path) -> str:
    return str(Path(path).resolve())


def _conversation_thread(thread_id: str, title: str, *, kind: str = "user") -> dict:
    return {
        "thread_id": thread_id,
        "platform": "api",
        "user_id": "dashboard",
        "channel_id": "123",
        "agent_name": "default",
        "title": title,
        "kind": kind,
        "created_at": None,
        "updated_at": None,
    }


def test_services_endpoint_returns_runtime_service_snapshot() -> None:
    channel_manager = ChannelManager()
    channel_manager.register("telegram", idle_runner)
    channel_manager.register("discord", idle_runner)

    client = _create_dashboard_client(channel_manager)
    response = client.get("/services")

    assert response.status_code == 200
    assert response.json() == {
        "services": [
            {"name": "telegram", "status": "stopped", "error": None},
            {"name": "discord", "status": "stopped", "error": None},
        ]
    }


def test_legacy_bots_routes_are_removed() -> None:
    client = _create_dashboard_client(ChannelManager())
    response = client.get("/bots")

    assert response.status_code == 404


def test_dashboard_spa_route_serves_index() -> None:
    client = _create_dashboard_client(ChannelManager())

    response = client.get("/scheduler", headers={"Accept": "text/html"})

    assert response.status_code == 200
    assert '<div id="root">' in response.text
    assert "/dashboard-assets/" in response.text

    chat_response = client.get("/c/api_dashboard_123", headers={"Accept": "text/html"})

    assert chat_response.status_code == 200
    assert '<div id="root">' in chat_response.text
    assert "/dashboard-assets/" in chat_response.text

    connections_response = client.get("/settings/connections", headers={"Accept": "text/html"})

    assert connections_response.status_code == 200
    assert '<div id="root">' in connections_response.text
    assert "/dashboard-assets/" in connections_response.text

    skills_response = client.get("/settings/skills", headers={"Accept": "text/html"})

    assert skills_response.status_code == 200
    assert '<div id="root">' in skills_response.text
    assert "/dashboard-assets/" in skills_response.text

    tools_response = client.get("/settings/tools", headers={"Accept": "text/html"})

    assert tools_response.status_code == 200
    assert '<div id="root">' in tools_response.text
    assert "/dashboard-assets/" in tools_response.text


@pytest.mark.parametrize("path", ["/projects/1", "/projects/1?tab=skills", "/projects/1?tab=instructions"])
def test_project_detail_direct_links_serve_spa(path) -> None:
    client = _create_dashboard_client(ChannelManager())
    response = client.get(path, headers={"Accept": "text/html"})
    assert response.status_code == 200
    assert '<div id="root">' in response.text
    assert "/dashboard-assets/" in response.text


def test_dashboard_api_home_returns_runtime_snapshot() -> None:
    channel_manager = ChannelManager()
    channel_manager.register("telegram", idle_runner)

    client = _create_dashboard_client(channel_manager)
    response = client.get("/dashboard-api/home")

    assert response.status_code == 200
    payload = response.json()
    assert payload["services"] == [
        {"name": "telegram", "status": "stopped", "error": None}
    ]
    # New aggregate fields are part of the home payload.
    assert "system" in payload
    assert "counters" in payload
    assert "recent" in payload
    assert "providers_health" in payload
    assert "onboarding" in payload
    assert payload["counters"]["channels"]["total"] == 1
    assert payload["counters"]["channels"]["running"] == 0


def test_dashboard_api_skills_crud_and_reload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from agent.modules.skills.repository import FilesystemSkillRepository
    from agent.bootstrap.container import AppContainer, set_active_container

    repo = FilesystemSkillRepository(skills_root=tmp_path)
    container = AppContainer()
    container._skill_repository = repo
    set_active_container(container)
    client = _create_dashboard_client(ChannelManager())

    empty = client.get("/dashboard-api/skills")
    assert empty.status_code == 200
    assert empty.json()["skills"] == []
    assert empty.json()["settings"]["skills.repository_dir"]["value"] == ".agent/skills"

    content = (
        "---\n"
        "name: api-skill\n"
        "description: API skill.\n"
        "---\n"
        "# Instructions\n"
        "Initial body.\n"
    )
    created = client.post(
        "/dashboard-api/skills",
        json={"name": "api-skill", "content": content},
    )
    assert created.status_code == 200
    assert created.json()["skill"]["name"] == "api-skill"

    detail = client.get("/dashboard-api/skills/api-skill")
    assert detail.status_code == 200
    assert "Initial body." in detail.json()["skill"]["content"]

    updated = client.put(
        "/dashboard-api/skills/api-skill",
        json={"name": "api-skill", "content": content.replace("Initial", "Updated")},
    )
    assert updated.status_code == 200
    assert "Updated body." in (tmp_path / "api-skill" / "SKILL.md").read_text(
        encoding="utf-8"
    )

    deleted = client.delete("/dashboard-api/skills/api-skill")
    assert deleted.status_code == 200
    assert not (tmp_path / "api-skill" / "SKILL.md").exists()

    (tmp_path / "reload-skill").mkdir()
    (tmp_path / "reload-skill" / "SKILL.md").write_text(
        "---\n"
        "name: reload-skill\n"
        "description: Reload skill.\n"
        "---\n"
        "# Instructions\n"
        "Reloaded.\n",
        encoding="utf-8",
    )
    reloaded = client.post("/dashboard-api/skills/reload")
    assert reloaded.status_code == 200
    assert [skill["name"] for skill in reloaded.json()["skills"]] == ["reload-skill"]


def test_dashboard_api_imported_skill_rejects_an_unstable_identity(tmp_path: Path) -> None:
    from agent.modules.skills.repository import FilesystemSkillRepository
    from agent.bootstrap.container import AppContainer, set_active_container

    repo = FilesystemSkillRepository(skills_root=tmp_path)
    container = AppContainer()
    container._skill_repository = repo
    set_active_container(container)
    client = _create_dashboard_client(ChannelManager())
    directory = tmp_path / "imported-folder"
    directory.mkdir()
    content = "---\nname: demo\ndescription: Test skill.\n---\nOriginal body.\n"
    skill_md = directory / "SKILL.md"
    skill_md.write_text(content, encoding="utf-8")

    rejected = client.put(
        "/dashboard-api/skills/demo",
        json={"name": "demo", "content": content.replace("name: demo\n", "")},
    )
    assert rejected.status_code == 400
    assert skill_md.read_text(encoding="utf-8") == content

    updated = client.put(
        "/dashboard-api/skills/demo",
        json={"name": "demo", "content": content.replace("Original", "Updated")},
    )
    assert updated.status_code == 200
    assert updated.json()["skill"]["name"] == "demo"
    detail = client.get("/dashboard-api/skills/demo")
    assert detail.status_code == 200
    assert "Updated body." in detail.json()["skill"]["content"]


@pytest.mark.parametrize("invalid_content", [
    "---\nname: demo\n---\nMissing description.\n",
    "---\nname: demo\ndescription: [\n---\nMalformed YAML.\n",
])
def test_dashboard_api_repairs_and_deletes_invalid_skills(tmp_path: Path, invalid_content: str) -> None:
    from agent.modules.skills.repository import FilesystemSkillRepository
    from agent.bootstrap.container import AppContainer, set_active_container

    repo = FilesystemSkillRepository(skills_root=tmp_path)
    container = AppContainer()
    container._skill_repository = repo
    set_active_container(container)
    client = _create_dashboard_client(ChannelManager())
    content = "---\nname: demo\ndescription: Test skill.\n---\nRepaired body.\n"
    created = client.post("/dashboard-api/skills", json={"name": "demo", "content": content})
    assert created.status_code == 200
    skill_md = tmp_path / "demo" / "SKILL.md"
    skill_md.write_text(invalid_content, encoding="utf-8")

    updated = client.put(
        "/dashboard-api/skills/demo",
        json={"name": "demo", "content": content},
    )
    assert updated.status_code == 200
    assert updated.json()["skill"]["name"] == "demo"
    assert skill_md.read_text(encoding="utf-8") == content

    skill_md.write_text(invalid_content, encoding="utf-8")
    deleted = client.delete("/dashboard-api/skills/demo")
    assert deleted.status_code == 200
    assert not skill_md.exists()


def test_dashboard_workspace_default_returns_absolute_path() -> None:
    client = _create_dashboard_client(ChannelManager())

    response = client.get("/dashboard-api/workspace/default")

    assert response.status_code == 200
    assert Path(response.json()["workspace"]["execution"]["locator"]).is_absolute()


def test_dashboard_workspace_resolve_accepts_existing_local_path(tmp_path: Path) -> None:
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "local", "workspace": _workspace_payload(tmp_path)},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "local"
    assert payload["workspace"]["scope"]["key"] == f"local:{tmp_path.resolve()}"
    assert payload["workspace"]["scope"]["kind"] == "local"
    assert payload["workspace"]["execution"] == {
        "backend": "local",
        "locator": str(tmp_path.resolve()),
        "label": str(tmp_path.resolve()),
        "metadata": {},
    }


def test_dashboard_workspace_resolve_rejects_missing_local_path(tmp_path: Path) -> None:
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "local", "workspace": _workspace_payload(tmp_path / "missing")},
    )

    assert response.status_code == 404
    assert "Workspace does not exist" in response.json()["detail"]


def test_dashboard_workspace_resolve_creates_daytona_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    workspace = WorkspaceRef(
        backend="daytona",
        locator="sandbox-new",
        label="daytona:sandbox-new",
        metadata={"root": "workspace"},
    )

    async def fake_create():
        return workspace

    _patch_dashboard_attr(monkeypatch, "create_daytona_workspace", fake_create)
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "daytona"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "kind": "daytona",
        "label": "daytona:sandbox-new",
        "workspace": bind_workspace_ref(workspace).model_dump(),
    }


def test_dashboard_workspace_resolve_attaches_daytona_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    calls: dict[str, object] = {}

    async def fake_attach(
        sandbox_id: str, *, root: str | None = None, label: str | None = None
    ):
        calls["sandbox_id"] = sandbox_id
        calls["root"] = root
        calls["label"] = label
        return WorkspaceRef(
            backend="daytona",
            locator=sandbox_id,
            label=f"daytona:{sandbox_id}",
            metadata={"root": root or "workspace"},
        )

    _patch_dashboard_attr(monkeypatch, "attach_daytona_workspace", fake_attach)
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={
            "kind": "daytona",
            "workspace": {
                "backend": "daytona",
                "locator": "sandbox-existing",
                "label": "",
                "metadata": {"root": "custom-root"},
            },
        },
    )

    assert response.status_code == 200
    assert calls == {"sandbox_id": "sandbox-existing", "root": "custom-root", "label": None}
    assert response.json()["workspace"]["execution"]["locator"] == "sandbox-existing"
    assert response.json()["workspace"]["execution"]["metadata"]["root"] == "custom-root"


def test_dashboard_workspace_resolve_daytona_reports_missing_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_create():
        raise ValueError("Daytona API key is not configured.")

    _patch_dashboard_attr(monkeypatch, "create_daytona_workspace", fake_create)
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "daytona"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Daytona API key is not configured."


def test_dashboard_workspace_resolve_creates_modal_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    workspace = WorkspaceRef(
        backend="modal",
        locator="sb-new",
        label="modal:sb-new",
        metadata={"root": "/workspace"},
    )

    async def fake_create():
        return workspace

    _patch_dashboard_attr(monkeypatch, "create_modal_workspace", fake_create)
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "modal"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "kind": "modal",
        "label": "modal:sb-new",
        "workspace": bind_workspace_ref(workspace).model_dump(),
    }


def test_dashboard_workspace_resolve_attaches_modal_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    calls: dict[str, object] = {}

    async def fake_attach(
        sandbox_id: str, *, root: str | None = None, label: str | None = None
    ):
        calls["sandbox_id"] = sandbox_id
        calls["root"] = root
        calls["label"] = label
        return WorkspaceRef(
            backend="modal",
            locator=sandbox_id,
            label=f"modal:{sandbox_id}",
            metadata={"root": root or "/workspace"},
        )

    _patch_dashboard_attr(monkeypatch, "attach_modal_workspace", fake_attach)
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={
            "kind": "modal",
            "workspace": {
                "backend": "modal",
                "locator": "sb-existing",
                "label": "",
                "metadata": {"root": "/repo"},
            },
        },
    )

    assert response.status_code == 200
    assert calls == {"sandbox_id": "sb-existing", "root": "/repo", "label": None}
    assert response.json()["workspace"]["execution"]["locator"] == "sb-existing"
    assert response.json()["workspace"]["execution"]["metadata"]["root"] == "/repo"


def test_dashboard_workspace_resolve_modal_reports_disabled_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_create():
        raise ValueError("Modal workspace backend is disabled.")

    _patch_dashboard_attr(monkeypatch, "create_modal_workspace", fake_create)
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "modal"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Modal workspace backend is disabled."


def test_dashboard_workspace_resolve_creates_and_attaches_instabox_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    calls: list[tuple] = []

    def instabox_ref(locator: str, root: str | None = None) -> WorkspaceRef:
        return WorkspaceRef(
            backend="instabox",
            locator=locator,
            label=f"instabox:{locator}",
            metadata={"root": root or "/data/home/workspace"},
        )

    async def fake_create(backend: str):
        calls.append(("create", backend))
        return instabox_ref("m_new")

    async def fake_attach(backend: str, sandbox_id: str, *, root: str | None = None):
        calls.append(("attach", backend, sandbox_id, root))
        return instabox_ref(sandbox_id, root)

    _patch_dashboard_attr(monkeypatch, "create_workspace_backend", fake_create)
    _patch_dashboard_attr(monkeypatch, "attach_workspace_backend", fake_attach)
    client = _create_dashboard_client(ChannelManager())

    created = client.post("/dashboard-api/workspace/resolve", json={"kind": "instabox"})
    assert created.status_code == 200
    assert created.json()["kind"] == "instabox"
    assert created.json()["workspace"]["execution"]["locator"] == "m_new"

    attached = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "instabox", "locator": "m_existing"},
    )
    assert attached.status_code == 200
    assert attached.json()["workspace"]["execution"]["metadata"]["root"] == "/data/home/workspace"
    assert calls == [("create", "instabox"), ("attach", "instabox", "m_existing", None)]


def test_dashboard_workspace_browse_lists_directories(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text("ignored\n", encoding="utf-8")
    client = _create_dashboard_client(ChannelManager())

    response = client.get(
        "/dashboard-api/workspace/browse",
        params={"path": str(tmp_path)},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["path"] == str(tmp_path.resolve())
    assert payload["parent"] == str(tmp_path.parent.resolve())
    assert [entry["name"] for entry in payload["entries"]] == ["docs", "src"]
    assert payload["roots"]


def test_dashboard_workspace_browse_rejects_missing_path(tmp_path: Path) -> None:
    client = _create_dashboard_client(ChannelManager())

    response = client.get(
        "/dashboard-api/workspace/browse",
        params={"path": str(tmp_path / "missing")},
    )

    assert response.status_code == 404
    assert "Directory does not exist" in response.json()["detail"]


@pytest.mark.asyncio
async def test_dashboard_workspace_browse_runs_outside_event_loop(monkeypatch):
    import threading

    workspace_routes = importlib.import_module("agent.delivery.http.dashboard.routes.workspace")
    main_thread = threading.get_ident()
    result = {"path": "workspace", "entries": []}

    def browse(path):
        assert threading.get_ident() != main_thread
        assert path == "workspace"
        return result

    monkeypatch.setattr(workspace_routes, "list_workspace_directories", browse)
    assert await workspace_routes.browse_dashboard_workspace(path="workspace") == result


def test_dashboard_workspace_resolve_uses_github_service(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:

    class FakeGitHubService:
        async def resolve_repository_workspace(self, repository_id: int):
            assert repository_id == 123
            return {
                "kind": "github",
                "label": "owner/repo",
                "workspace": _workspace_payload(tmp_path),
            }

    _patch_dashboard_attr(monkeypatch, "get_github_automation_service", lambda _req=None: FakeGitHubService(),
    )
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "github", "backend": "local", "repository_id": 123},
    )

    assert response.status_code == 200
    assert response.json()["workspace"]["execution"]["locator"] == str(tmp_path.resolve())


def test_dashboard_workspace_resolve_github_requires_explicit_backend() -> None:
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "github", "repository_id": 123},
    )

    assert response.status_code == 400
    assert "requires an explicit backend" in response.json()["detail"]


def test_dashboard_workspace_resolve_github_daytona_clones_inside_sandbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    sandbox = WorkspaceRef(
        backend="daytona",
        locator="sb-day-1",
        label="daytona:sb-day-1",
        metadata={"root": "workspace"},
    )
    attached = WorkspaceRef(
        backend="daytona",
        locator="sb-day-1",
        label="acme/widgets",
        metadata={
            "root": "workspace",
            "source": "github",
            "repository_id": 88,
            "repository_full_name": "acme/widgets",
            "default_branch": "main",
            "repository_path": "acme/widgets",
        },
    )

    async def fake_create_daytona():
        return sandbox

    _patch_dashboard_attr(
        monkeypatch, "create_daytona_workspace", fake_create_daytona
    )

    async def fake_attach(workspace, *, repository_id, install_token=None):
        assert repository_id == 88
        assert workspace.locator == "sb-day-1"
        return attached

    _patch_dashboard_attr(
        monkeypatch, "attach_github_repository_to_workspace", fake_attach
    )
    remember_calls: list[tuple[str, WorkspaceRef]] = []

    async def fake_remember(thread_id, workspace):
        remember_calls.append((thread_id, workspace))
        return workspace

    _patch_dashboard_attr(
        monkeypatch, "remember_thread_workspace_ref", fake_remember
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={
            "kind": "github",
            "backend": "daytona",
            "repository_id": 88,
            "thread_id": "thread-1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "daytona"
    assert payload["label"] == "acme/widgets"
    assert payload["is_github_source"] is True
    assert payload["workspace"]["scope"]["key"] == "github:88"
    assert payload["workspace"]["execution"]["metadata"]["source"] == "github"
    assert payload["workspace"]["execution"]["metadata"]["repository_full_name"] == "acme/widgets"
    assert remember_calls == [("thread-1", attached)]


def test_dashboard_workspace_resolve_github_modal_clones_inside_sandbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    sandbox = WorkspaceRef(
        backend="modal",
        locator="sb-mod-1",
        label="modal:sb-mod-1",
        metadata={"root": "/workspace"},
    )
    attached = WorkspaceRef(
        backend="modal",
        locator="sb-mod-1",
        label="acme/widgets",
        metadata={
            "root": "/workspace",
            "source": "github",
            "repository_id": 89,
            "repository_full_name": "acme/widgets",
            "default_branch": "main",
            "repository_path": "acme/widgets",
        },
    )

    async def fake_create_modal():
        return sandbox

    _patch_dashboard_attr(
        monkeypatch, "create_modal_workspace", fake_create_modal
    )

    async def fake_attach(workspace, *, repository_id, install_token=None):
        assert repository_id == 89
        return attached

    _patch_dashboard_attr(
        monkeypatch, "attach_github_repository_to_workspace", fake_attach
    )

    async def fake_remember(thread_id, workspace):
        return workspace

    _patch_dashboard_attr(
        monkeypatch, "remember_thread_workspace_ref", fake_remember
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={
            "kind": "github",
            "backend": "modal",
            "repository_id": 89,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "modal"
    assert payload["label"] == "acme/widgets"
    assert payload["is_github_source"] is True
    assert payload["workspace"]["scope"]["key"] == "github:89"
    assert payload["workspace"]["execution"]["locator"] == "sb-mod-1"


def test_dashboard_workspace_resolve_github_attaches_existing_daytona_sandbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    calls: dict[str, object] = {}

    async def fake_attach(sandbox_id, *, root=None, label=None):
        calls["sandbox_id"] = sandbox_id
        calls["root"] = root
        return WorkspaceRef(
            backend="daytona",
            locator=sandbox_id,
            label=f"daytona:{sandbox_id}",
            metadata={"root": root or "workspace"},
        )

    _patch_dashboard_attr(
        monkeypatch, "attach_daytona_workspace", fake_attach
    )

    async def fake_attach_github(workspace, *, repository_id, install_token=None):
        return WorkspaceRef(
            backend="daytona",
            locator=workspace.locator,
            label="acme/widgets",
            metadata={
                "root": "workspace",
                "source": "github",
                "repository_id": repository_id,
                "repository_full_name": "acme/widgets",
                "default_branch": "main",
                "repository_path": "acme/widgets",
            },
        )

    _patch_dashboard_attr(
        monkeypatch, "attach_github_repository_to_workspace", fake_attach_github
    )

    async def fake_remember(thread_id, workspace):
        return workspace

    _patch_dashboard_attr(
        monkeypatch, "remember_thread_workspace_ref", fake_remember
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={
            "kind": "github",
            "backend": "daytona",
            "repository_id": 90,
            "workspace": {
                "backend": "daytona",
                "locator": "sb-existing",
                "label": "",
                "metadata": {"root": "custom-root"},
            },
        },
    )

    assert response.status_code == 200
    assert calls == {"sandbox_id": "sb-existing", "root": "custom-root"}
    assert response.json()["workspace"]["scope"]["key"] == "github:90"
    assert response.json()["workspace"]["execution"]["locator"] == "sb-existing"
    assert response.json()["is_github_source"] is True


def test_dashboard_workspace_resolve_daytona_with_repository_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    sandbox = WorkspaceRef(
        backend="daytona",
        locator="sb-day-2",
        label="daytona:sb-day-2",
        metadata={"root": "workspace"},
    )
    attached = WorkspaceRef(
        backend="daytona",
        locator="sb-day-2",
        label="acme/widgets",
        metadata={
            "root": "workspace",
            "source": "github",
            "repository_id": 91,
            "repository_full_name": "acme/widgets",
            "default_branch": "main",
            "repository_path": "acme/widgets",
        },
    )

    async def fake_create_daytona():
        return sandbox

    _patch_dashboard_attr(
        monkeypatch, "create_daytona_workspace", fake_create_daytona
    )

    async def fake_attach(workspace, *, repository_id, install_token=None):
        assert repository_id == 91
        return attached

    _patch_dashboard_attr(
        monkeypatch, "attach_github_repository_to_workspace", fake_attach
    )

    async def fake_remember(thread_id, workspace):
        return workspace

    _patch_dashboard_attr(
        monkeypatch, "remember_thread_workspace_ref", fake_remember
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "daytona", "repository_id": 91},
    )

    assert response.status_code == 200
    assert response.json()["workspace"]["scope"]["key"] == "github:91"
    assert response.json()["workspace"]["execution"]["metadata"]["source"] == "github"


def test_dashboard_workspace_resolve_modal_with_repository_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceRef

    sandbox = WorkspaceRef(
        backend="modal",
        locator="sb-mod-2",
        label="modal:sb-mod-2",
        metadata={"root": "/workspace"},
    )
    attached = WorkspaceRef(
        backend="modal",
        locator="sb-mod-2",
        label="acme/widgets",
        metadata={
            "root": "/workspace",
            "source": "github",
            "repository_id": 92,
            "repository_full_name": "acme/widgets",
            "default_branch": "main",
            "repository_path": "acme/widgets",
        },
    )

    async def fake_create_modal():
        return sandbox

    _patch_dashboard_attr(
        monkeypatch, "create_modal_workspace", fake_create_modal
    )

    async def fake_attach(workspace, *, repository_id, install_token=None):
        assert repository_id == 92
        return attached

    _patch_dashboard_attr(
        monkeypatch, "attach_github_repository_to_workspace", fake_attach
    )

    async def fake_remember(thread_id, workspace):
        return workspace

    _patch_dashboard_attr(
        monkeypatch, "remember_thread_workspace_ref", fake_remember
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "modal", "repository_id": 92},
    )

    assert response.status_code == 200
    assert response.json()["workspace"]["scope"]["key"] == "github:92"
    assert response.json()["workspace"]["execution"]["metadata"]["source"] == "github"


def test_dashboard_workspace_resolve_github_requires_repository_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_dashboard_attr(
        monkeypatch,
        "create_daytona_workspace",
        lambda: (_ for _ in ()).throw(AssertionError("should not be called")),
    )
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "github", "backend": "daytona"},
    )

    assert response.status_code == 400
    assert "Repository ID is required" in response.json()["detail"]


def test_dashboard_workspace_resolve_github_daytona_missing_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_create():
        raise ValueError("Daytona API key is not configured.")

    _patch_dashboard_attr(monkeypatch, "create_daytona_workspace", fake_create)
    client = _create_dashboard_client(ChannelManager())

    response = client.post(
        "/dashboard-api/workspace/resolve",
        json={"kind": "github", "backend": "daytona", "repository_id": 1},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Daytona API key is not configured."


@pytest.mark.asyncio
async def test_github_workspace_manager_clones_missing_shared_checkout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace_module = importlib.import_module("agent.modules.github.workspace")
    manager = workspace_module.GitHubWorkspaceManager(root=tmp_path)
    calls: list[dict[str, object]] = []

    async def fake_run_git(args, *, cwd, token=None, capture=False):
        calls.append({"args": args, "cwd": cwd, "token": token, "capture": capture})
        if args[0] == "clone":
            Path(args[-1]).mkdir(parents=True)
            (Path(args[-1]) / ".git").mkdir()
        return ""

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)

    path = await manager.ensure_shared_checkout(
        full_name="owner/repo",
        token="token-1",
    )

    assert path == tmp_path / "owner" / "repo"
    assert calls == [
        {
            "args": [
                "clone",
                "--origin",
                "origin",
                "https://github.com/owner/repo.git",
                str(tmp_path / "owner" / "repo"),
            ],
            "cwd": tmp_path / "owner",
            "token": "token-1",
            "capture": False,
        }
    ]


@pytest.mark.asyncio
async def test_github_workspace_manager_rejects_non_git_path(tmp_path: Path) -> None:
    workspace_module = importlib.import_module("agent.modules.github.workspace")
    manager = workspace_module.GitHubWorkspaceManager(root=tmp_path)
    (tmp_path / "owner" / "repo").mkdir(parents=True)

    with pytest.raises(ValueError, match="not a Git repository"):
        await manager.ensure_shared_checkout(
            full_name="owner/repo",
            token="token-1",
        )


def test_dashboard_workspace_tree_ignores_noisy_directories(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "package.js").write_text("ignored\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ignored\n", encoding="utf-8")

    client = _create_dashboard_client(ChannelManager())
    response = client.get(
        "/dashboard-api/workspace/tree",
        params={"backend": "local", "locator": str(tmp_path)},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["path"] == _absolute(tmp_path)
    names = [entry["name"] for entry in payload["entries"]]
    assert names == ["src"]
    assert payload["entries"][0]["path"] == _absolute(tmp_path / "src")


def test_dashboard_workspace_tree_blocks_directory_escape(tmp_path: Path) -> None:
    client = _create_dashboard_client(ChannelManager())

    response = client.get(
        "/dashboard-api/workspace/tree",
        params={"backend": "local", "locator": str(tmp_path), "path": ".."},
    )

    assert response.status_code == 400
    assert "escapes workspace" in response.json()["detail"]


def test_dashboard_workspace_tree_reports_unavailable_modal_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.modules.workspaces import WorkspaceUnavailableError

    class FakeBackend:
        def tree(self, path: str | None = None):
            del path
            raise WorkspaceUnavailableError(
                (
                    "Modal sandbox sb-expired is no longer available. "
                    "Create or attach a new Modal workspace for this thread."
                ),
                backend="modal",
                locator="sb-expired",
            )

    async def fake_get_workspace_browser(*args, **kwargs):
        del args, kwargs
        return FakeBackend()

    _patch_dashboard_attr(monkeypatch, "get_workspace_browser", fake_get_workspace_browser)
    client = _create_dashboard_client(ChannelManager())

    response = client.get(
        "/dashboard-api/workspace/tree",
        params={
            "thread_id": "thread-1",
            "backend": "modal",
            "locator": "sb-expired",
            "root": "/workspace",
        },
    )

    assert response.status_code == 410
    assert "no longer available" in response.json()["detail"]


def test_dashboard_workspace_file_reads_text_and_blocks_directory_escape(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    client = _create_dashboard_client(ChannelManager())

    response = client.get(
        "/dashboard-api/workspace/file",
        params={"backend": "local", "locator": str(tmp_path), "path": "src/app.py"},
    )
    absolute_response = client.get(
        "/dashboard-api/workspace/file",
        params={
            "backend": "local",
            "locator": str(tmp_path),
            "path": _absolute(tmp_path / "src" / "app.py"),
        },
    )
    escape_response = client.get(
        "/dashboard-api/workspace/file",
        params={"backend": "local", "locator": str(tmp_path), "path": "../outside.py"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["path"] == _absolute(tmp_path / "src" / "app.py")
    assert payload["content"].replace("\r\n", "\n") == "print('hello')\n"
    assert payload["binary"] is False
    assert absolute_response.status_code == 200
    assert absolute_response.json()["path"] == _absolute(tmp_path / "src" / "app.py")
    assert escape_response.status_code == 400
    assert "escapes workspace" in escape_response.json()["detail"]


def test_dashboard_workspace_rename_and_delete_return_absolute_paths(
    tmp_path: Path,
) -> None:
    old_path = tmp_path / "old.txt"
    new_path = tmp_path / "new.txt"
    old_path.write_text("rename me\n", encoding="utf-8")
    client = _create_dashboard_client(ChannelManager())

    rename_response = client.post(
        "/dashboard-api/workspace/rename",
        json={
            "workspace": _workspace_payload(tmp_path),
            "path": "old.txt",
            "new_name": "new.txt",
        },
    )

    assert rename_response.status_code == 200
    assert rename_response.json()["path"] == _absolute(old_path)
    assert rename_response.json()["new_path"] == _absolute(new_path)
    assert new_path.exists()

    delete_response = client.post(
        "/dashboard-api/workspace/delete",
        json={
            "workspace": _workspace_payload(tmp_path),
            "path": _absolute(new_path),
        },
    )

    assert delete_response.status_code == 200
    assert delete_response.json()["path"] == _absolute(new_path)
    assert delete_response.json()["kind"] == "file"
    assert not new_path.exists()


def test_dashboard_workspace_changes_and_diff_for_git_repo(tmp_path: Path) -> None:
    _require_git()
    repo = tmp_path
    _run_git(repo, "init")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Test User")
    (repo / "tracked.txt").write_text("before\n", encoding="utf-8")
    (repo / "deleted.txt").write_text("remove me\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "initial")

    (repo / "tracked.txt").write_text("after\n", encoding="utf-8")
    (repo / "deleted.txt").unlink()
    (repo / "new.txt").write_text("new file\n", encoding="utf-8")

    client = _create_dashboard_client(ChannelManager())
    response = client.get(
        "/dashboard-api/workspace/changes",
        params={"backend": "local", "locator": str(repo)},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["is_git_repo"] is True
    statuses = {change["path"]: change["status"] for change in payload["changes"]}
    assert statuses == {
        _absolute(repo / "deleted.txt"): "deleted",
        _absolute(repo / "new.txt"): "untracked",
        _absolute(repo / "tracked.txt"): "modified",
    }
    stats = {
        change["path"]: (change["additions"], change["deletions"])
        for change in payload["changes"]
    }
    assert stats == {
        _absolute(repo / "deleted.txt"): (0, 1),
        _absolute(repo / "new.txt"): (1, 0),
        _absolute(repo / "tracked.txt"): (1, 1),
    }

    diff_response = client.get(
        "/dashboard-api/workspace/diff",
        params={"backend": "local", "locator": str(repo), "path": "tracked.txt"},
    )
    assert diff_response.status_code == 200
    diff_payload = diff_response.json()
    assert diff_payload["path"] == _absolute(repo / "tracked.txt")
    diff = diff_payload["diff"]
    assert "-before" in diff
    assert "+after" in diff

    untracked_response = client.get(
        "/dashboard-api/workspace/diff",
        params={
            "backend": "local",
            "locator": str(repo),
            "path": _absolute(repo / "new.txt"),
        },
    )
    assert untracked_response.status_code == 200
    assert untracked_response.json()["path"] == _absolute(repo / "new.txt")
    assert "+++ b/new.txt" in untracked_response.json()["diff"]


def test_dashboard_workspace_changes_for_non_git_workspace() -> None:
    with tempfile.TemporaryDirectory(dir=Path.home()) as temp_dir:
        workspace = Path(temp_dir)
        (workspace / "file.txt").write_text("plain\n", encoding="utf-8")
        client = _create_dashboard_client(ChannelManager())

        changes_response = client.get(
            "/dashboard-api/workspace/changes",
            params={"backend": "local", "locator": str(workspace)},
        )
        diff_response = client.get(
            "/dashboard-api/workspace/diff",
            params={"backend": "local", "locator": str(workspace), "path": "file.txt"},
        )

    assert changes_response.status_code == 200
    assert changes_response.json()["is_git_repo"] is False
    assert changes_response.json()["changes"] == []
    assert diff_response.status_code == 200
    assert diff_response.json()["is_git_repo"] is False
    assert diff_response.json()["path"] == _absolute(workspace / "file.txt")
    assert "not a Git repository" in diff_response.json()["message"]


def test_dashboard_submit_background_task_records_default_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = {}

    class FakeManager:
        async def submit(self, **kwargs):
            captured.update(kwargs)
            return "task-1"

    _patch_dashboard_attr(monkeypatch, "get_background_task_manager", lambda: FakeManager(),
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.post(
        "/tasks",
        json={"request": "do work", "agent_name": "default"},
    )

    assert response.status_code == 200
    assert response.json()["task_id"] == "task-1"
    assert captured["workspace"].backend == "local"
    assert captured["workspace"].locator


def test_dashboard_chat_history_returns_workspace_metadata(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    conversations_module = importlib.import_module("agent.modules.conversations")
    workspace = _dashboard_attr("resolve_workspace_ref")(_workspace_payload(tmp_path))
    threads = [
        _conversation_thread("api_dashboard_with", "Thread with workspace"),
        _conversation_thread(
            "task_dashboard_without",
            "Background task without workspace",
            kind="background",
        ),
    ]

    async def fake_list_user_threads_with_stats(limit=None, offset=0):
        assert limit is None
        assert offset == 0
        return threads

    async def fake_get_checkpoint_stats(thread_id: str):
        return {"latest_checkpoint_id": f"{thread_id}-checkpoint", "checkpoint_count": 2}

    async def fake_get_thread_workspace_refs(thread_ids: list[str]):
        assert thread_ids == ["api_dashboard_with", "task_dashboard_without"]
        return {"api_dashboard_with": workspace}

    _patch_dashboard_attr(monkeypatch, "list_user_threads_with_stats", fake_list_user_threads_with_stats)
    _patch_dashboard_attr(monkeypatch, "get_checkpoint_stats", fake_get_checkpoint_stats)
    _patch_dashboard_attr(monkeypatch, "get_thread_workspace_refs", fake_get_thread_workspace_refs)

    client = _create_dashboard_client(ChannelManager())
    response = client.get("/dashboard-api/chat-history")

    assert response.status_code == 200
    payload = response.json()
    binding = bind_workspace_ref(workspace)
    assert payload["threads"][0]["workspace"] == binding.model_dump()
    assert payload["threads"][0]["workspace_key"] == f"local:{workspace.locator}"
    assert payload["threads"][0]["workspace_label"] == workspace.display_label()
    assert payload["threads"][1]["kind"] == "background"
    assert payload["threads"][1]["workspace"] is None
    assert payload["threads"][1]["workspace_key"] == "no-workspace"
    assert payload["threads"][1]["workspace_label"] == "No workspace"


def test_dashboard_chat_history_uses_background_task_workspace_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    conversations_module = importlib.import_module("agent.modules.conversations")
    workspace = _dashboard_attr("resolve_workspace_ref")(
        {
            **_workspace_payload(tmp_path),
            "label": "octo/example",
            "metadata": {"source": "github", "repository_full_name": "octo/example"},
        }
    )
    threads = [
        _conversation_thread(
            "task_dashboard_github",
            "GitHub task",
            kind="background",
        ),
    ]

    class FakeTaskManager:
        def get_by_thread_id(self, thread_id: str):
            assert thread_id == "task_dashboard_github"
            return {"workspace": workspace.model_dump()}

    async def fake_list_user_threads_with_stats(
        limit=None,
        offset=0,
    ):
        return threads

    async def fake_get_checkpoint_stats(thread_id: str):
        return {"latest_checkpoint_id": f"{thread_id}-checkpoint", "checkpoint_count": 1}

    async def fake_get_thread_workspace_refs(thread_ids: list[str]):
        assert thread_ids == ["task_dashboard_github"]
        return {}

    _patch_dashboard_attr(monkeypatch, "list_user_threads_with_stats", fake_list_user_threads_with_stats)
    _patch_dashboard_attr(monkeypatch, "get_checkpoint_stats", fake_get_checkpoint_stats)
    _patch_dashboard_attr(monkeypatch, "get_thread_workspace_refs", fake_get_thread_workspace_refs)
    _patch_dashboard_attr(monkeypatch, "get_background_task_manager", lambda: FakeTaskManager(),
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.get("/dashboard-api/chat-history")

    assert response.status_code == 200
    thread = response.json()["threads"][0]
    binding = bind_workspace_ref(workspace)
    assert thread["workspace"] == binding.model_dump()
    assert thread["workspace_key"] == "github:octo/example"
    assert thread["workspace_label"] == "octo/example"


def test_dashboard_chat_history_groups_temp_workspaces_together(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    temp_dirs = {
        "api_dashboard_temp_1": tmp_path / ".temp" / "thread-one",
        "api_dashboard_temp_2": tmp_path / ".temp" / "thread-two",
    }
    workspaces = {}
    for thread_id, directory in temp_dirs.items():
        workspaces[thread_id] = _dashboard_attr("resolve_workspace_ref")(
            {
                **_workspace_payload(directory),
                "label": "Temp workspace",
                "metadata": {"temp": True},
            }
        )
    threads = [
        _conversation_thread("api_dashboard_temp_1", "Temp 1"),
        _conversation_thread("api_dashboard_temp_2", "Temp 2"),
        _conversation_thread("api_dashboard_with", "With workspace"),
    ]

    async def fake_list_user_threads_with_stats(limit=None, offset=0):
        return threads

    async def fake_get_checkpoint_stats(thread_id: str):
        return {"latest_checkpoint_id": f"{thread_id}-checkpoint", "checkpoint_count": 1}

    async def fake_get_thread_workspace_refs(thread_ids: list[str]):
        assert set(thread_ids) == {thread["thread_id"] for thread in threads}
        return workspaces

    _patch_dashboard_attr(monkeypatch, "list_user_threads_with_stats", fake_list_user_threads_with_stats)
    _patch_dashboard_attr(monkeypatch, "get_checkpoint_stats", fake_get_checkpoint_stats)
    _patch_dashboard_attr(monkeypatch, "get_thread_workspace_refs", fake_get_thread_workspace_refs)

    client = _create_dashboard_client(ChannelManager())
    response = client.get("/dashboard-api/chat-history")

    assert response.status_code == 200
    by_id = {thread["thread_id"]: thread for thread in response.json()["threads"]}
    for thread_id, directory in temp_dirs.items():
        thread = by_id[thread_id]
        assert thread["workspace_key"] == "no-workspace"
        assert thread["workspace_label"] == "No workspace"
        binding = bind_workspace_ref(workspaces[thread_id])
        assert thread["workspace"] == binding.model_dump()
        # Per-thread execution scope is preserved so storage stays isolated.
        assert thread["workspace"]["scope"]["key"] == f"local:{_absolute(directory)}"
    assert by_id["api_dashboard_with"]["workspace"] is None
    assert by_id["api_dashboard_with"]["workspace_key"] == "no-workspace"
    assert by_id["api_dashboard_with"]["workspace_label"] == "No workspace"


def test_dashboard_chat_history_pagination_keeps_workspace_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversations_module = importlib.import_module("agent.modules.conversations")

    async def fake_list_user_threads_with_stats(
        limit=None,
        offset=0,
    ):
        assert limit == 2
        assert offset == 5
        return [
            _conversation_thread("api_dashboard_page_1", "Page 1"),
            _conversation_thread("api_dashboard_page_2", "Page 2"),
        ]

    async def fake_get_checkpoint_stats(thread_id: str):
        return {"latest_checkpoint_id": f"{thread_id}-checkpoint", "checkpoint_count": 1}

    async def fake_get_thread_workspace_refs(thread_ids: list[str]):
        assert thread_ids == ["api_dashboard_page_1", "api_dashboard_page_2"]
        return {}

    _patch_dashboard_attr(monkeypatch, "list_user_threads_with_stats", fake_list_user_threads_with_stats)
    _patch_dashboard_attr(monkeypatch, "get_checkpoint_stats", fake_get_checkpoint_stats)
    _patch_dashboard_attr(monkeypatch, "get_thread_workspace_refs", fake_get_thread_workspace_refs)

    client = _create_dashboard_client(ChannelManager())
    response = client.get(
        "/dashboard-api/chat-history",
        params={"limit": 1, "offset": 5},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["has_more"] is True
    assert payload["next_offset"] == 6
    assert len(payload["threads"]) == 1
    assert payload["threads"][0]["workspace"] is None
    assert payload["threads"][0]["workspace_key"] == "no-workspace"


def test_dashboard_chat_thread_messages_include_agent_and_model_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversations_module = importlib.import_module("agent.modules.conversations")

    async def fake_get_thread_messages_page(
        thread_id: str,
        checkpoint_id=None,
        include_branch_metadata=False,
        limit=100,
        before=None,
    ):
        assert thread_id == "api_dashboard_123"
        assert checkpoint_id is None
        assert include_branch_metadata is True
        assert limit == 100
        assert before is None
        return {
            "messages": [{"id": "user-1", "role": "user", "content": "hello"}],
            "active_checkpoint_id": "checkpoint-1", "total_messages": 1,
            "total_user_messages": 1,
            "has_more": False, "next_before": None,
        }

    async def fake_get_conversation_thread(thread_id: str):
        assert thread_id == "api_dashboard_123"
        return {
            "thread_id": thread_id,
            "platform": "api",
            "user_id": "dashboard",
            "channel_id": "123",
            "agent_name": "reviewer",
            "provider": "anthropic-main",
            "model": "claude-sonnet",
            "title": "hello",
            "kind": "user",
            "created_at": None,
            "updated_at": None,
        }

    async def fake_workspace_ref_for_thread(thread_id: str, include_default: bool):
        assert thread_id == "api_dashboard_123"
        assert include_default is False
        return None

    async def fake_get_thread_resume_error(thread_id: str, *, agent_name: str, checkpoint_id: str):
        assert thread_id == "api_dashboard_123"
        assert agent_name == "reviewer"
        assert checkpoint_id == "checkpoint-1"
        return {"checkpoint_id": checkpoint_id, "code": "execution_failed", "content": "Response failed."}

    _patch_dashboard_attr(monkeypatch, "get_thread_resume_error", fake_get_thread_resume_error)
    _patch_dashboard_attr(
        monkeypatch,
        "get_thread_messages_page",
        fake_get_thread_messages_page,
    )
    _patch_dashboard_attr(
        monkeypatch,
        "workspace_ref_for_thread",
        fake_workspace_ref_for_thread,
    )
    _patch_dashboard_attr(
        monkeypatch,
        "get_conversation_thread",
        fake_get_conversation_thread,
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.get("/dashboard-api/chat-history/api_dashboard_123")

    assert response.status_code == 200
    payload = response.json()
    assert payload["agent_name"] == "reviewer"
    assert payload["provider"] == "anthropic-main"
    assert payload["model"] == "claude-sonnet"
    assert payload["active_checkpoint_id"] == "checkpoint-1"
    assert payload["resume_error"] == {
        "checkpoint_id": "checkpoint-1", "code": "execution_failed", "content": "Response failed.",
    }


def test_dashboard_api_renames_chat_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    conversations_module = importlib.import_module("agent.modules.conversations")

    async def fake_rename(thread_id: str, title: str):
        assert thread_id == "api_dashboard_123"
        assert title == "New title"
        return {
            "thread_id": thread_id,
            "platform": "api",
            "user_id": "dashboard",
            "channel_id": "123",
            "agent_name": "default",
            "title": title,
            "kind": "user",
            "created_at": None,
            "updated_at": None,
        }

    async def fake_stats(thread_id: str):
        assert thread_id == "api_dashboard_123"
        return {"latest_checkpoint_id": "ckpt-1", "checkpoint_count": 2}

    async def fake_workspace_ref_for_thread(thread_id: str, include_default: bool = True):
        assert thread_id == "api_dashboard_123"
        assert include_default is False
        return None

    _patch_dashboard_attr(monkeypatch, "rename_conversation_thread", fake_rename)
    _patch_dashboard_attr(monkeypatch, "get_checkpoint_stats", fake_stats)
    _patch_dashboard_attr(monkeypatch, "workspace_ref_for_thread", fake_workspace_ref_for_thread)

    client = _create_dashboard_client(ChannelManager())
    response = client.patch(
        "/dashboard-api/chat-history/api_dashboard_123",
        json={"title": " New title "},
    )

    assert response.status_code == 200
    assert response.json()["title"] == "New title"
    assert response.json()["checkpoint_count"] == 2
    assert response.json()["workspace_key"] == "no-workspace"


def test_dashboard_api_compacts_chat_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_compact(thread_id: str, keep_recent_messages: int | None = None):
        assert thread_id == "api_dashboard_123"
        assert keep_recent_messages == 6
        return {
            "status": "compacted",
            "thread_id": thread_id,
            "active_checkpoint_id": "ckpt-compacted",
            "messages": [
                {"role": "user", "content": "summary"},
                {"role": "assistant", "content": "ack"},
            ],
            "compacted_count": 5,
            "kept_count": 4,
            "summary": "Sample summary",
        }

    async def fake_get_conversation_thread(thread_id: str):
        return {
            "thread_id": thread_id,
            "platform": "api",
            "user_id": "dashboard",
            "channel_id": "123",
            "agent_name": "default",
            "title": "Existing thread",
            "kind": "user",
        }

    async def fake_workspace_ref_for_thread(thread_id: str, include_default: bool = True):
        return None

    _patch_dashboard_attr(monkeypatch, "compact_conversation_thread", fake_compact)
    _patch_dashboard_attr(monkeypatch, "get_conversation_thread", fake_get_conversation_thread)
    _patch_dashboard_attr(monkeypatch, "workspace_ref_for_thread", fake_workspace_ref_for_thread)

    client = _create_dashboard_client(ChannelManager())
    response = client.post(
        "/dashboard-api/chat-history/api_dashboard_123/compact",
        json={"keep_recent_messages": 6},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "compacted"
    assert data["active_checkpoint_id"] == "ckpt-compacted"
    assert len(data["messages"]) == 2
    assert data["compacted_count"] == 5


def test_dashboard_background_task_events_streams_snapshot_and_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversations_module = importlib.import_module("agent.modules.conversations")
    thread_id = "task_dashboard_123"
    task = {
        "task_id": "123",
        "thread_id": thread_id,
        "request": "do work",
        "agent_name": "default",
        "workspace": None,
        "status": "completed",
        "result": "done",
        "error": "",
        "created_at": 1.0,
        "started_at": 2.0,
        "completed_at": 3.0,
        "elapsed_seconds": 1.0,
        "elapsed_display": "1s",
        "notify_channel": None,
    }

    class FakeManager:
        def __init__(self) -> None:
            self.unsubscribed = False

        def get_by_thread_id(self, requested_thread_id: str):
            assert requested_thread_id == thread_id
            return task

        def subscribe(self, requested_thread_id: str):
            assert requested_thread_id == thread_id
            import asyncio

            return asyncio.Queue()

        def unsubscribe(self, requested_thread_id: str, queue) -> None:
            assert requested_thread_id == thread_id
            self.unsubscribed = True

    async def fake_get_conversation_thread(requested_thread_id: str):
        assert requested_thread_id == thread_id
        return {
            "thread_id": thread_id,
            "platform": "task",
            "user_id": "dashboard",
            "channel_id": "123",
            "agent_name": "default",
            "title": "do work",
            "kind": "background",
            "created_at": None,
            "updated_at": None,
        }

    async def fake_get_thread_messages(requested_thread_id: str):
        assert requested_thread_id == thread_id
        return [{"id": "ai-1", "role": "assistant", "content": "done"}]

    manager = FakeManager()
    _patch_dashboard_attr(monkeypatch, "get_background_task_manager", lambda: manager)
    _patch_dashboard_attr(
        monkeypatch,
        "get_conversation_thread",
        fake_get_conversation_thread,
    )
    _patch_dashboard_attr(monkeypatch, "get_thread_messages", fake_get_thread_messages)
    _patch_dashboard_attr(monkeypatch, "get_active_session_registry", lambda: SimpleNamespace(list_active=lambda: []),
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.get(
        "/dashboard-api/background-task-events",
        params={"thread_id": thread_id},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: snapshot" in response.text
    assert '"thread_id": "task_dashboard_123"' in response.text
    assert '"role": "assistant"' in response.text
    assert '"task_id": "123"' in response.text
    assert "event: done" in response.text
    assert manager.unsubscribed is True


def test_dashboard_background_task_events_returns_404_for_unknown_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversations_module = importlib.import_module("agent.modules.conversations")

    class FakeManager:
        def get_by_thread_id(self, thread_id: str):
            return None

        def subscribe(self, thread_id: str):
            raise AssertionError("Unknown threads should not be subscribed.")

    async def fake_get_conversation_thread(thread_id: str):
        return None

    _patch_dashboard_attr(monkeypatch, "get_background_task_manager", lambda: FakeManager(),
    )
    _patch_dashboard_attr(
        monkeypatch,
        "get_conversation_thread",
        fake_get_conversation_thread,
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.get(
        "/dashboard-api/background-task-events",
        params={"thread_id": "task_dashboard_missing"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == (
        "Background task thread 'task_dashboard_missing' not found."
    )


@pytest.mark.asyncio
async def test_dashboard_delete_chat_thread_deletes_workflow_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversations_module = importlib.import_module("agent.modules.conversations")
    shell_manager_module = importlib.import_module(
        "agent.modules.tools"
    )
    workflows_module = importlib.import_module("agent.modules.workflows")
    workspaces_module = importlib.import_module("agent.modules.workspaces")
    calls: list[tuple[str, str]] = []

    class FakeSessionManager:
        def close_thread_sessions(self, thread_id: str) -> int:
            calls.append(("close_shell", thread_id))
            return 1

    async def fake_mark_deleted(thread_id: str) -> bool:
        calls.append(("mark_deleted", thread_id))
        return True

    async def fake_delete_tree(thread_id: str) -> None:
        calls.append(("delete_tree", thread_id))

    async def fake_delete_workspace(thread_id: str) -> None:
        calls.append(("delete_workspace", thread_id))

    _patch_dashboard_attr(
        monkeypatch,
        "mark_conversation_thread_deleted",
        fake_mark_deleted,
    )
    _patch_dashboard_attr(monkeypatch, "stop_thread_processes", FakeSessionManager().close_thread_sessions)
    _patch_dashboard_attr(
        monkeypatch,
        "delete_workflow_thread_tree",
        fake_delete_tree,
    )
    _patch_dashboard_attr(
        monkeypatch,
        "delete_thread_workspace",
        fake_delete_workspace,
    )

    result = await _dashboard_attr("delete_chat_thread")("api_dashboard_123")

    assert result == {"status": "deleted", "thread_id": "api_dashboard_123"}
    assert calls == [
        ("close_shell", "api_dashboard_123"),
        ("delete_workspace", "api_dashboard_123"),
        ("mark_deleted", "api_dashboard_123"),
        ("delete_tree", "api_dashboard_123"),
    ]


@pytest.mark.asyncio
async def test_dashboard_delete_background_task_thread_deletes_workflow_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_runtime_module = importlib.import_module("agent.modules.agent_runtime")
    conversations_module = importlib.import_module("agent.modules.conversations")
    shell_manager_module = importlib.import_module(
        "agent.modules.tools"
    )
    workflows_module = importlib.import_module("agent.modules.workflows")
    workspaces_module = importlib.import_module("agent.modules.workspaces")
    calls: list[tuple[str, str]] = []

    class FakeSessionManager:
        def close_thread_sessions(self, thread_id: str) -> int:
            calls.append(("close_shell", thread_id))
            return 1

    class FakeBackgroundTaskRepository:
        async def mark_deleted_by_thread_id(self, thread_id: str) -> bool:
            calls.append(("mark_task_deleted", thread_id))
            return True

    async def fake_mark_deleted(thread_id: str) -> bool:
        calls.append(("mark_thread_deleted", thread_id))
        return True

    async def fake_delete_tree(thread_id: str) -> None:
        calls.append(("delete_tree", thread_id))

    async def fake_delete_workspace(thread_id: str) -> None:
        calls.append(("delete_workspace", thread_id))

    _patch_dashboard_attr(
        monkeypatch,
        "get_background_task_repository",
        lambda: FakeBackgroundTaskRepository(),
    )
    _patch_dashboard_attr(
        monkeypatch,
        "mark_conversation_thread_deleted",
        fake_mark_deleted,
    )
    _patch_dashboard_attr(monkeypatch, "stop_thread_processes", FakeSessionManager().close_thread_sessions)
    _patch_dashboard_attr(
        monkeypatch,
        "delete_workflow_thread_tree",
        fake_delete_tree,
    )
    _patch_dashboard_attr(
        monkeypatch,
        "delete_thread_workspace",
        fake_delete_workspace,
    )

    result = await _dashboard_attr("delete_background_task_thread")(
        "task_dashboard_123"
    )

    assert result == {"status": "deleted", "thread_id": "task_dashboard_123"}
    assert calls == [
        ("close_shell", "task_dashboard_123"),
        ("delete_workspace", "task_dashboard_123"),
        ("mark_task_deleted", "task_dashboard_123"),
        ("mark_thread_deleted", "task_dashboard_123"),
        ("delete_tree", "task_dashboard_123"),
    ]


def _checkpoint_tuple(
    checkpoint_id: str,
    parent_id: str | None,
    messages: list,
    *,
    ts: str,
):
    return SimpleNamespace(
        config={
            "configurable": {
                "thread_id": "api_dashboard_123",
                "checkpoint_ns": "",
                "checkpoint_id": checkpoint_id,
            }
        },
        parent_config={
            "configurable": {
                "thread_id": "api_dashboard_123",
                "checkpoint_ns": "",
                "checkpoint_id": parent_id,
            }
        }
        if parent_id
        else None,
        checkpoint={
            "id": checkpoint_id,
            "ts": ts,
            "channel_values": {"messages": messages},
        },
    )


@pytest.mark.asyncio
async def test_dashboard_thread_messages_include_checkpoint_branch_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.messages import AIMessage, HumanMessage

    checkpoints = [
        _checkpoint_tuple("c0", None, [], ts="2026-01-01T00:00:00Z"),
        _checkpoint_tuple(
            "c1",
            "c0",
            [HumanMessage(content="original", id="h1")],
            ts="2026-01-01T00:00:01Z",
        ),
        _checkpoint_tuple(
            "c2",
            "c1",
            [
                HumanMessage(content="original", id="h1"),
                AIMessage(content="first", id="a1"),
            ],
            ts="2026-01-01T00:00:02Z",
        ),
        _checkpoint_tuple(
            "c3",
            "c0",
            [HumanMessage(content="edited", id="h1")],
            ts="2026-01-01T00:00:03Z",
        ),
        _checkpoint_tuple(
            "c4",
            "c3",
            [
                HumanMessage(content="edited", id="h1"),
                AIMessage(content="second", id="a2"),
            ],
            ts="2026-01-01T00:00:04Z",
        ),
    ]

    class FakeCheckpointer:
        async def aget_tuple(self, config):
            checkpoint_id = config["configurable"].get("checkpoint_id") or "c4"
            return next(
                checkpoint
                for checkpoint in checkpoints
                if checkpoint.config["configurable"]["checkpoint_id"] == checkpoint_id
            )

        async def alist(self, config):
            for checkpoint in reversed(checkpoints):
                yield checkpoint

    _patch_dashboard_attr(monkeypatch, "get_history_checkpointer", lambda: FakeCheckpointer())

    messages, active_checkpoint_id = await _dashboard_attr("get_thread_messages_payload")(
        "api_dashboard_123",
        include_branch_metadata=True,
    )

    assert active_checkpoint_id == "c4"
    user_message = messages[0]
    assert user_message["content"] == "edited"
    assert user_message["message_index"] == 0
    assert user_message["source_checkpoint_id"] == "c3"
    assert user_message["parent_checkpoint_id"] == "c0"
    assert user_message["branch"] == {
        "current": 2,
        "total": 2,
        "options": [
            {"checkpoint_id": "c2", "message": "original"},
            {"checkpoint_id": "c4", "message": "edited"},
        ],
    }


@pytest.mark.asyncio
async def test_dashboard_thread_messages_can_load_specific_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.messages import AIMessage, HumanMessage

    checkpoints = [
        _checkpoint_tuple("c0", None, [], ts="2026-01-01T00:00:00Z"),
        _checkpoint_tuple(
            "c1",
            "c0",
            [HumanMessage(content="original", id="h1")],
            ts="2026-01-01T00:00:01Z",
        ),
        _checkpoint_tuple(
            "c2",
            "c1",
            [
                HumanMessage(content="original", id="h1"),
                AIMessage(content="first", id="a1"),
            ],
            ts="2026-01-01T00:00:02Z",
        ),
        _checkpoint_tuple(
            "c3",
            "c0",
            [HumanMessage(content="edited", id="h1")],
            ts="2026-01-01T00:00:03Z",
        ),
        _checkpoint_tuple(
            "c4",
            "c3",
            [
                HumanMessage(content="edited", id="h1"),
                AIMessage(content="second", id="a2"),
            ],
            ts="2026-01-01T00:00:04Z",
        ),
    ]

    class FakeCheckpointer:
        async def aget_tuple(self, config):
            checkpoint_id = config["configurable"].get("checkpoint_id") or "c4"
            return next(
                checkpoint
                for checkpoint in checkpoints
                if checkpoint.config["configurable"]["checkpoint_id"] == checkpoint_id
            )

        async def alist(self, config):
            for checkpoint in reversed(checkpoints):
                yield checkpoint

    _patch_dashboard_attr(monkeypatch, "get_history_checkpointer", lambda: FakeCheckpointer())

    messages, active_checkpoint_id = await _dashboard_attr("get_thread_messages_payload")(
        "api_dashboard_123",
        checkpoint_id="c2",
        include_branch_metadata=True,
    )

    assert active_checkpoint_id == "c2"
    assert messages[0]["content"] == "original"
    assert messages[0]["branch"]["current"] == 1
    assert messages[1]["content"] == "first"


@pytest.mark.asyncio
async def test_dashboard_branch_metadata_only_marks_changed_user_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.messages import AIMessage, HumanMessage

    first_user = HumanMessage(content="first", id="h1")
    first_ai = AIMessage(content="first response", id="a1")
    checkpoints = [
        _checkpoint_tuple("c0", None, [], ts="2026-01-01T00:00:00Z"),
        _checkpoint_tuple("c1", "c0", [first_user], ts="2026-01-01T00:00:01Z"),
        _checkpoint_tuple("c2", "c1", [first_user, first_ai], ts="2026-01-01T00:00:02Z"),
        _checkpoint_tuple(
            "c3",
            "c2",
            [
                first_user,
                first_ai,
                HumanMessage(content="second original", id="h2"),
            ],
            ts="2026-01-01T00:00:03Z",
        ),
        _checkpoint_tuple(
            "c4",
            "c3",
            [
                first_user,
                first_ai,
                HumanMessage(content="second original", id="h2"),
                AIMessage(content="old second response", id="a2"),
            ],
            ts="2026-01-01T00:00:04Z",
        ),
        _checkpoint_tuple(
            "c5",
            "c2",
            [
                first_user,
                first_ai,
                HumanMessage(content="second edited", id="h2"),
            ],
            ts="2026-01-01T00:00:05Z",
        ),
        _checkpoint_tuple(
            "c6",
            "c5",
            [
                first_user,
                first_ai,
                HumanMessage(content="second edited", id="h2"),
                AIMessage(content="new second response", id="a3"),
            ],
            ts="2026-01-01T00:00:06Z",
        ),
    ]

    class FakeCheckpointer:
        async def aget_tuple(self, config):
            checkpoint_id = config["configurable"].get("checkpoint_id") or "c6"
            return next(
                checkpoint
                for checkpoint in checkpoints
                if checkpoint.config["configurable"]["checkpoint_id"] == checkpoint_id
            )

        async def alist(self, config):
            for checkpoint in reversed(checkpoints):
                yield checkpoint

    _patch_dashboard_attr(monkeypatch, "get_history_checkpointer", lambda: FakeCheckpointer())

    messages, _ = await _dashboard_attr("get_thread_messages_payload")(
        "api_dashboard_123",
        include_branch_metadata=True,
    )

    assert messages[0]["content"] == "first"
    assert "branch" not in messages[0]
    assert messages[2]["content"] == "second edited"
    assert messages[2]["branch"] == {
        "current": 2,
        "total": 2,
        "options": [
            {"checkpoint_id": "c4", "message": "second original"},
            {"checkpoint_id": "c6", "message": "second edited"},
        ],
    }


@pytest.mark.asyncio
async def test_dashboard_thread_messages_preserve_assistant_text_with_tool_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.messages import AIMessage, ToolMessage

    class FakeCheckpointer:
        async def aget_tuple(self, config):
            assert config == {
                "configurable": {
                    "thread_id": "api_dashboard_123",
                    "checkpoint_ns": "",
                }
            }
            return SimpleNamespace(
                checkpoint={
                    "channel_values": {
                        "messages": [
                            AIMessage(
                                content="I will inspect the files.",
                                id="ai-tool",
                                tool_calls=[
                                    {
                                        "id": "call-1",
                                        "name": "list_dir",
                                        "args": {"path": "."},
                                    }
                                ],
                            ),
                            ToolMessage(
                                content="README.md",
                                tool_call_id="call-1",
                                name="list_dir",
                                id="tool-result",
                            ),
                        ]
                    }
                }
            )

    _patch_dashboard_attr(monkeypatch, "get_history_checkpointer", lambda: FakeCheckpointer(),
    )

    messages = await _dashboard_attr("get_thread_messages")("api_dashboard_123")

    assert messages == [
        {
            "id": "ai-tool",
            "role": "assistant",
            "content": "I will inspect the files.",
            "tool_calls": [
                {
                    "id": "call-1",
                    "name": "list_dir",
                    "args": {"path": "."},
                }
            ],
        },
        {
            "id": "tool-result",
            "role": "tool",
            "name": "list_dir",
            "tool_call_id": "call-1",
            "content": "README.md",
        },
    ]


@pytest.mark.asyncio
async def test_dashboard_thread_messages_include_image_base64_for_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_core.messages import HumanMessage

    class FakeCheckpointer:
        async def aget_tuple(self, config):
            assert config == {
                "configurable": {
                    "thread_id": "api_dashboard_123",
                    "checkpoint_ns": "",
                }
            }
            return SimpleNamespace(
                checkpoint={
                    "channel_values": {
                        "messages": [
                            HumanMessage(
                                content=[
                                    {"type": "text", "text": "Review attachments"},
                                    {
                                        "type": "text",
                                        "text": "Attached image: screen.png",
                                    },
                                    {
                                        "type": "image",
                                        "base64": "raw-image-data",
                                        "mime_type": "image/png",
                                    },
                                ],
                                id="human-attachment",
                                additional_kwargs={
                                    "attachments": [
                                        {
                                            "name": "screen.png",
                                            "mime_type": "image/png",
                                            "size": 14,
                                            "kind": "image",
                                        }
                                    ]
                                },
                            ),
                        ]
                    }
                }
            )

    _patch_dashboard_attr(monkeypatch, "get_history_checkpointer", lambda: FakeCheckpointer(),
    )

    messages = await _dashboard_attr("get_thread_messages")("api_dashboard_123")

    # The dashboard serializer re-hydrates the image base64 from the message
    # content blocks so the chat UI can rebuild a data: preview URL when a
    # thread is reloaded. Without it the attachment only shows the filename.
    assert messages == [
        {
            "id": "human-attachment",
            "role": "user",
            "content": "Review attachments",
            "attachments": [
                {
                    "name": "screen.png",
                    "mime_type": "image/png",
                    "size": 14,
                    "kind": "image",
                    "base64": "raw-image-data",
                }
            ],
        }
    ]
    assert "raw-image-data" in str(messages)


def test_serialize_message_attachments_maps_image_base64_by_order() -> None:
    from langchain_core.messages import HumanMessage

    from agent.modules.conversations.history import _serialize_message_attachments

    message = HumanMessage(
        content=[
            {"type": "text", "text": "Review these files"},
            {"type": "text", "text": "Attached text file: notes.txt"},
            {"type": "text", "text": "Attached image: a.png"},
            {"type": "image", "base64": "aaa", "mime_type": "image/png"},
            {"type": "text", "text": "Attached image: b.jpg"},
            {"type": "image", "base64": "bbb", "mime_type": "image/jpeg"},
        ],
        id="user-multi",
        additional_kwargs={
            "attachments": [
                {
                    "name": "notes.txt",
                    "mime_type": "text/plain",
                    "size": 4,
                    "kind": "text",
                    "content": "hi",
                },
                {"name": "a.png", "mime_type": "image/png", "size": 3, "kind": "image"},
                {"name": "b.jpg", "mime_type": "image/jpeg", "size": 3, "kind": "image"},
            ]
        },
    )

    attachments = _serialize_message_attachments(message)

    # Image attachments pick up the base64 payload from the matching image
    # content block (in order), while text attachments keep their text content
    # and never receive a base64 field.
    assert attachments == [
        {
            "name": "notes.txt",
            "mime_type": "text/plain",
            "size": 4,
            "kind": "text",
            "content": "hi",
        },
        {
            "name": "a.png",
            "mime_type": "image/png",
            "size": 3,
            "kind": "image",
            "base64": "aaa",
        },
        {
            "name": "b.jpg",
            "mime_type": "image/jpeg",
            "size": 3,
            "kind": "image",
            "base64": "bbb",
        },
    ]


def test_dashboard_api_github_returns_repository_bindings(monkeypatch: pytest.MonkeyPatch) -> None:

    class FakeService:
        async def list_repository_bindings(self):
            return [{"repository_id": 100, "full_name": "octo/example"}]

    class FakeCatalog:
        def list_agent_cards(self):
            return [SimpleNamespace(name="default", valid=True)]

    _patch_dashboard_attr(monkeypatch, "get_github_settings", lambda: SimpleNamespace(
            is_configured=True,
            enabled=True,
            app_slug="k41-agent",
            default_agent="default",
            trigger_label="k41-agent",
            mention_triggers=("@k41-agent", "/k41"),
            platform_env_status={"app_id": True, "app_slug": True, "private_key": True, "webhook_secret": True},
            missing_requirements=lambda: [],
        ),
    )
    _patch_dashboard_attr(monkeypatch, "get_github_automation_service", lambda _req=None: FakeService(),
    )
    _patch_dashboard_attr(monkeypatch, "get_catalog_service", lambda: FakeCatalog(),
    )

    client = _create_dashboard_client(ChannelManager())
    response = client.get("/dashboard-api/github")

    assert response.status_code == 200
    data = response.json()
    assert data["configured"] is True
    assert data["install_url"] == "https://github.com/apps/k41-agent/installations/new"
    assert data["repositories"] == [{"repository_id": 100, "full_name": "octo/example"}]
    assert data["agent_names"] == ["default"]


def test_dashboard_api_github_repository_detail_and_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeService:
        def __init__(self) -> None:
            self.submissions: list[dict[str, object]] = []
            self.updates: list[dict[str, object]] = []

        async def get_repository_binding(self, repository_id: int):
            if repository_id != 100:
                raise KeyError("missing")
            return {
                "repository_id": 100,
                "installation_id": 10,
                "full_name": "octo/example",
                "enabled": True,
                "agent_name": "default",
                "trigger_label": "k41-agent",
                "mention_triggers": ["@k41-agent"],
                "allowed_tools": ["read"],
                "allowed_skills": ["code-style"],
            }

        async def submit_repository_task(self, repository_id: int, **kwargs):
            self.submissions.append({"repository_id": repository_id, **kwargs})
            return "task-1"

        async def update_repository_binding(self, repository_id: int, **kwargs):
            self.updates.append({"repository_id": repository_id, **kwargs})
            return {"repository_id": repository_id, **kwargs}

    fake_service = FakeService()

    async def fake_agent_cards():
        return {"agent_names": ["default"], "cards": []}

    async def fake_agent_tools():
        return {
            "tools": ["read"],
            "tool_groups": [{"category": "file", "tools": ["read"]}],
            "tool_config_schemas": {},
        }

    async def fake_agent_providers():
        return {
            "provider_names": ["main"],
            "default_provider": "main",
            "default_model": "model",
            "model_catalogs": [],
            "model_catalog_error": "",
        }

    async def fake_identities():
        return []

    _patch_dashboard_attr(monkeypatch, "get_github_automation_service", lambda _req=None: fake_service)
    _patch_dashboard_attr(monkeypatch, "agent_cards_payload", fake_agent_cards)
    _patch_dashboard_attr(monkeypatch, "agent_tools_payload", fake_agent_tools)
    _patch_dashboard_attr(monkeypatch, "agent_provider_options_payload", fake_agent_providers)
    _patch_dashboard_attr(monkeypatch, "paired_identities", fake_identities)
    _patch_dashboard_attr(
        monkeypatch,
        "list_available_skills",
        lambda: [
            SimpleNamespace(
                name="code-style",
                description="Code style instructions.",
                path=Path("skills/code-style"),
            )
        ],
    )
    _patch_dashboard_attr(monkeypatch, "get_repository_skill_dir", lambda: ".agent/skills")

    client = _create_dashboard_client(ChannelManager())
    response = client.get("/dashboard-api/github/repositories/100")

    assert response.status_code == 200
    data = response.json()
    assert data["repository"]["full_name"] == "octo/example"
    assert data["repository"]["allowed_skills"] == ["code-style"]
    assert data["agent_names"] == ["default"]
    assert data["tools"] == ["read"]
    assert data["skills"][0]["name"] == "code-style"
    assert data["repository_skill_dir"] == ".agent/skills"

    missing = client.get("/dashboard-api/github/repositories/101")
    assert missing.status_code == 404

    updated = client.put(
        "/dashboard-api/github/repositories/100/binding",
        json={
            "enabled": True,
            "agent_name": "default",
            "trigger_label": "repo-agent",
            "mention_triggers": ["@repo"],
            "issue_label_enabled": False,
            "issue_comment_enabled": True,
            "pr_review_comment_enabled": False,
            "repository_instructions": "Run tests first.",
            "provider_name": "main",
            "model_name": "model",
            "context_compact_threshold": 75,
            "tool_policy_mode": "custom",
            "allowed_tools": ["read"],
            "allowed_skills": ["code-style"],
            "branch_prefix": "repo-bot",
        },
    )
    assert updated.status_code == 200
    assert fake_service.updates[0]["repository_instructions"] == "Run tests first."
    assert fake_service.updates[0]["allowed_tools"] == ["read"]
    assert fake_service.updates[0]["allowed_skills"] == ["code-style"]

    submitted = client.post(
        "/dashboard-api/github/repositories/100/tasks",
        json={"request": "Fix build", "notify_platform": "telegram", "notify_external_id": "123"},
    )
    assert submitted.status_code == 200
    assert submitted.json() == {"status": "submitted", "task_id": "task-1"}
    assert fake_service.submissions == [
        {
            "repository_id": 100,
            "request": "Fix build",
            "notify_platform": "telegram",
            "notify_external_id": "123",
            "notify_channel_id": "",
        }
    ]


def test_dashboard_api_failed_github_webhooks_list_and_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deliveries = [
        {
            "delivery_id": "deliv-1",
            "event": "issues",
            "action": "labeled",
            "repository_full_name": "octo/example",
            "subject_number": 7,
            "task_id": "task-1",
            "attempts": 1,
            "failed_at": "2026-11-28T12:00:00+00:00",
            "last_error": "Interrupted by server restart",
            "publishing": True,
        }
    ]
    retried: list[str] = []

    class FakeService:
        store = SimpleNamespace(list_failed_deliveries=AsyncMock(return_value=deliveries))
        webhook_queue = SimpleNamespace(
            retry_failed=AsyncMock(side_effect=lambda delivery_id: (retried.append(delivery_id) or delivery_id == "deliv-1")),
        )

    _patch_dashboard_attr(monkeypatch, "get_github_automation_service", lambda _req=None: FakeService())
    client = _create_dashboard_client(ChannelManager())

    listed = client.get("/dashboard-api/github/webhooks/failed?limit=10")
    assert listed.status_code == 200
    assert listed.json() == {"deliveries": deliveries}
    FakeService.store.list_failed_deliveries.assert_awaited_once_with(limit=10)

    queued = client.post("/dashboard-api/github/webhooks/deliv-1/retry")
    assert queued.status_code == 202
    assert queued.json() == {"status": "queued", "delivery_id": "deliv-1"}

    missing = client.post("/dashboard-api/github/webhooks/unknown/retry")
    assert missing.status_code == 409
    assert retried == ["deliv-1", "unknown"]


def test_dashboard_api_requires_json_auth() -> None:
    app = FastAPI()
    app.state.channel_manager = ChannelManager()
    app.include_router(dashboard_router)
    client = TestClient(app)

    response = client.get("/dashboard-api/session")

    assert response.status_code == 401
    assert response.json()["detail"] == "Not authenticated"


def test_login_route_serves_public_spa_index() -> None:
    app = FastAPI()
    app.include_router(auth_router)
    client = TestClient(app)

    response = client.get("/login")

    assert response.status_code == 200
    assert '<div id="root">' in response.text


def test_dashboard_assets_are_public_when_built() -> None:
    asset = next((STATIC_DIR / "assets").glob("*.js"))
    app = FastAPI()
    app.mount(
        "/dashboard-assets",
        StaticFiles(directory=STATIC_DIR, check_dir=False),
        name="dashboard-assets",
    )
    client = TestClient(app)

    response = client.get(f"/dashboard-assets/assets/{asset.name}")

    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


def test_login_json_sets_admin_cookie(monkeypatch: pytest.MonkeyPatch) -> None:
    auth_router_module = importlib.import_module("agent.delivery.http.dashboard.auth_router")

    class Admin:
        id = 123
        session_version = 0

    class FakeAuthService:
        def check_login_allowed(self, client):
            pass

        async def authenticate(self, password: str):
            return Admin() if password == "secret" else None

    monkeypatch.setattr(
        auth_router_module,
        "get_admin_auth_service",
        lambda: FakeAuthService(),
    )
    monkeypatch.setattr(auth_router_module, "create_access_token", lambda _: "token-value")

    app = FastAPI()
    app.include_router(auth_router_module.router)
    client = TestClient(app)

    response = client.post(
        "/login",
        json={"password": "secret"},
        headers={"accept": "application/json"},
    )

    assert response.status_code == 200
    assert response.json() == {"status": "success", "password_change_required": False}
    assert response.cookies.get("admin_token") == "token-value"


@pytest.mark.asyncio
async def test_create_scheduler_job_accepts_relative_trigger(monkeypatch) -> None:
    from agent.modules.scheduler import triggers as trigger_module
    scheduler = FakeScheduler()
    now = datetime(2026, 4, 13, 22, 30, 0, tzinfo=scheduler.timezone)
    _patch_dashboard_attr(monkeypatch, "get_scheduler_or_503", lambda: scheduler)
    monkeypatch.setattr(trigger_module, "_scheduler_now", lambda _: now)

    body = _dashboard_attr("CreateJobBody")(
        task="eat",
        platform="telegram",
        user_id="123",
        trigger_type="relative",
        trigger_args={"minutes": 2},
    )

    result = await _dashboard_attr("create_scheduler_job")(body, admin="7")

    assert result["status"] == "created"
    assert result["job"]["trigger_type"] == "date"
    assert scheduler.calls[0]["trigger"] == "date"
    assert scheduler.calls[0]["trigger_args"]["run_date"] == now + timedelta(minutes=2)
    assert scheduler.calls[0]["kwargs"]["browser_owner_id"] == "admin:7"


@pytest.mark.asyncio
async def test_run_scheduler_job_now_queues_existing_job(monkeypatch) -> None:
    scheduler = FakeScheduler()
    job = FakeJob(
        DateTrigger(),
        {"platform": "telegram", "user_id": "123", "task": "eat"},
        datetime(2026, 4, 14, 9, 0, 0, tzinfo=scheduler.timezone),
    )
    scheduler.jobs[job.id] = job
    _patch_dashboard_attr(monkeypatch, "get_scheduler_or_503", lambda: scheduler)

    background_tasks = BackgroundTasks()
    result = await _dashboard_attr("run_scheduler_job_now")(job.id, background_tasks, admin="7")

    assert result == {"status": "queued", "job_id": job.id}
    assert len(background_tasks.tasks) == 1
    task = background_tasks.tasks[0]
    assert task.func is _dashboard_attr("execute_scheduled_task")
    assert task.kwargs == {
        "platform": "telegram",
        "user_id": "123",
        "task": "eat",
        "scheduler_job_id": job.id,
        "trigger_source": "manual",
        "project_id": None,
        "browser_owner_id": "admin:7",
    }
