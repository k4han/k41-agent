"""Project skill preferences at the dashboard and execution boundaries."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi import FastAPI
from langchain_core.messages import HumanMessage
import pytest
import pytest_asyncio

from agent.delivery.http.dashboard.router import router
from agent.modules.admin_auth import get_current_admin
from agent.modules.projects import add_project, get_project_workspace_service
from agent.modules.projects.models import Project
from agent.modules.projects.workspaces import ProjectWorkspaceService, register_workspace
from agent.modules.skills import get_effective_skills_catalog_xml, get_effective_skill_content_xml, get_skill_packages
from agent.modules.skills.context import active_context
from agent.modules.skills.repository import FilesystemSkillRepository
from agent.modules.tools.builtin.file.adapter import targeted_context
from agent.modules.tools.builtin.file.models import CodingError
from agent.modules.tools.builtin.file.service import get_coding_service
from agent.modules.workspaces import WorkspaceRef
from agent.modules.workspaces.repository import ThreadWorkspaceRepository
from agent.shared.infrastructure.db.session import get_async_session
from agent.shared.infrastructure.revisions import SKILLS_REVISION, get_revision


def write_skill(root: Path, name: str, body: str, *, valid: bool = True) -> Path:
    directory = root / name
    directory.mkdir(parents=True)
    document = f"---\nname: {name}\ndescription: Test skill.\n---\n{body}" if valid else body
    (directory / "SKILL.md").write_text(document, encoding="utf-8")
    return directory


@pytest_asyncio.fixture
async def project_skills(tmp_path, isolated_container, monkeypatch):
    repository = FilesystemSkillRepository(tmp_path / "skills")
    isolated_container._skill_repository = repository
    monkeypatch.setattr("agent.modules.skills.packages.global_repositories", lambda repo: (repo,))
    monkeypatch.setattr(ProjectWorkspaceService, "start", lambda self: None)
    await isolated_container.initialize_persistence()
    try:
        projects = []
        for name in ("main", "other"):
            root = tmp_path / name
            root.mkdir()
            projects.append(await add_project(WorkspaceRef(locator=str(root))))
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_admin] = lambda: "test-admin"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            yield client, projects, repository.root
    finally:
        await isolated_container.close_persistence()


def settings_url(project: dict) -> str:
    return f"/dashboard-api/projects/{project['id']}/skills"


@pytest.mark.asyncio
async def test_skill_choices_are_inherited_and_isolated_by_project(project_skills):
    client, (main, other), shared_root = project_skills
    write_skill(shared_root, "demo", "Global instructions.")
    for project in (main, other):
        write_skill(Path(project["workspace"]["execution"]["locator"]) / ".agent/skills", "demo", "Project instructions.")
    write_skill(Path(main["workspace"]["execution"]["locator"]) / ".agents/skills",
                "broken", "Invalid document.", valid=False)
    shared = (await get_skill_packages().inventory(scope="global"))[0]
    await get_skill_packages().enabled(shared.id, False)

    url = settings_url(main)
    rows = (await client.get(url)).json()["packages"]
    local = next(item for item in rows if item["id"] != shared.id and item["name"] == "demo")
    broken = next(item for item in rows if item["name"] == "broken")
    global_row = next(item for item in rows if item["id"] == shared.id)
    assert global_row["mode"] == "inherit" and not global_row["default_enabled"] and global_row["shadowed"]
    assert local["mode"] == "inherit" and local["enabled"] and not local["shadowed"]
    assert (await client.put(f"{url}/{broken['id']}", json={"mode": "enabled"})).status_code == 400
    assert (await client.put(f"{url}/{local['id']}", json={"mode": "invalid"})).status_code == 422
    assert (await client.put(f"{settings_url(other)}/{local['id']}", json={"mode": "disabled"})).status_code == 404
    assert (await client.get("/dashboard-api/projects/99999/skills")).status_code == 404

    before = get_revision(SKILLS_REVISION)
    responses = await asyncio.gather(
        client.put(f"{url}/{local['id']}", json={"mode": "disabled"}),
        client.put(f"{url}/{shared.id}", json={"mode": "enabled"}),
    )
    assert [response.status_code for response in responses] == [204, 204]
    assert get_revision(SKILLS_REVISION) > before
    rows = {item["id"]: item for item in (await client.get(url)).json()["packages"]}
    assert rows[local["id"]]["mode"] == "disabled" and not rows[local["id"]]["enabled"]
    assert rows[shared.id]["mode"] == "enabled" and rows[shared.id]["enabled"] and not rows[shared.id]["shadowed"]
    other_rows = (await client.get(settings_url(other))).json()["packages"]
    assert all(item["mode"] == "inherit" for item in other_rows)
    assert not next(item for item in other_rows if item["id"] == shared.id)["enabled"]

    suggestion_url = "/dashboard-api/skill-packages"
    params = {"workspace": json.dumps(main["workspace"]), "effective": "true"}
    suggestions = (await client.get(suggestion_url, params=params)).json()["packages"]
    assert [item["id"] for item in suggestions if item["enabled"] and not item["shadowed"]] == [shared.id]
    baseline = (await client.get(suggestion_url, params={"scope": "global"})).json()["packages"]
    assert not baseline[0]["enabled"]

    workspace = main["workspace"]["execution"]
    content = await get_effective_skill_content_xml("demo", workspace=workspace)
    assert "Global instructions." in content
    assert await get_effective_skill_content_xml("demo", workspace=workspace, allowed_names=[]) is None
    assert "<name>demo</name>" in await get_effective_skills_catalog_xml(workspace=workspace)
    assert "<name>demo</name>" not in await get_effective_skills_catalog_xml(workspace=workspace, allowed_names=[])
    active = await get_skill_packages().activate("demo", workspace=workspace, thread_id="global-skill", agent_name="default")
    assert active.id == shared.id
    with pytest.raises(PermissionError, match="unavailable"):
        await get_skill_packages().activate("demo", workspace=workspace, thread_id="global-skill",
                                            agent_name="default", allowed_names=[])
    for identity in (shared.id, local["id"]):
        assert (await client.put(f"{url}/{identity}", json={"mode": "inherit"})).status_code == 204
    assert "Project instructions." in await get_effective_skill_content_xml("demo", workspace=workspace)


@pytest.mark.asyncio
async def test_disabling_project_skill_revokes_pinned_context_and_coding_access(project_skills, tmp_path):
    client, (main, _), _ = project_skills
    root = Path(main["workspace"]["execution"]["locator"])
    write_skill(root / ".agent/skills", "demo", "Main instructions.")
    session_root = tmp_path / "session"
    write_skill(session_root / ".agent/skills", "demo", "Session instructions.")
    write_skill(session_root / ".agents/skills", "session-only", "Session only.")
    async with await get_async_session() as session:
        project = await session.get(Project, main["id"])
        binding = await register_workspace(session, project, WorkspaceRef(locator=str(session_root)), kind="session")
        await session.commit()
    thread_id = "project-skill-thread"
    await ThreadWorkspaceRepository().upsert(thread_id=thread_id, workspace=binding)

    url = settings_url(main)
    settings = (await client.get(url)).json()["packages"]
    assert [item["name"] for item in settings] == ["demo"]
    assert settings[0]["source"]["root"] == str(root)
    options = {"workspace": binding.execution, "thread_id": thread_id,
               "agent_name": "default", "names": None, "tools": [SimpleNamespace(name="skill")]}
    history, active, processed = await active_context({"messages": [HumanMessage(content="/skill demo")]}, **options)
    entry = next(iter(active.values()))
    assert entry["id"] != settings[0]["id"]
    assert "Session instructions." in entry["content"]
    state = {"messages": [*history, HumanMessage(content="Continue")],
             "active_skills": active, "processed_skill_messages": processed}
    runtime = SimpleNamespace(context={"workspace": binding.execution}, state=state,
                              config={"configurable": {"thread_id": thread_id}})
    context = await targeted_context(runtime, None)
    assert context.skill_roots == (entry["skill_root"],)
    assert dict(context.skill_environment)["K41_SKILL_ROOT"] == entry["skill_root"]

    assert (await client.put(f"{url}/{settings[0]['id']}", json={"mode": "disabled"})).status_code == 204
    content, retained, _ = await active_context(state, **options)
    assert not retained and all("Session instructions." not in message.content for message in content)
    context = await targeted_context(runtime, None)
    assert not context.skill_roots and not context.skill_environment
    with pytest.raises(CodingError, match="Skill resource is not active"):
        get_coding_service().permissions.resolve_path(context, str(Path(entry["skill_root"]) / "SKILL.md"), "read")
    with pytest.raises(PermissionError, match="unavailable"):
        await get_skill_packages().activate("demo", workspace=binding.execution, thread_id=thread_id, agent_name="default")
    suggestions = await client.get("/dashboard-api/skill-packages", params={"effective": "true", "thread_id": thread_id})
    assert [item["name"] for item in suggestions.json()["packages"] if item["enabled"]] == ["session-only"]


@pytest.mark.asyncio
async def test_skills_use_saved_project_files_and_allow_global_changes_when_missing(project_skills, tmp_path):
    client, (main, other), shared_root = project_skills
    root = Path(main["workspace"]["execution"]["locator"])
    write_skill(root / ".agent/skills", "local", "Saved instructions.")
    write_skill(shared_root, "global-demo", "Global instructions.")
    projects = get_project_workspace_service()
    await projects.checkpoint(main["id"], main["workspace"]["project_workspace_id"])
    offline = root.rename(tmp_path / "offline")
    try:
        rows = (await client.get(settings_url(main))).json()
        saved = next(item for item in rows["packages"] if item["name"] == "local")
        assert rows["project_scan_error"] is None
        assert any(item["code"] == "saved_copy" for item in saved["diagnostics"])
    finally:
        offline.rename(root)

    other_root = Path(other["workspace"]["execution"]["locator"])
    offline = other_root.rename(tmp_path / "offline")
    try:
        rows = (await client.get(settings_url(other))).json()
        assert rows["project_scan_error"]
        assert len(rows["packages"]) == 1
        assert (await client.put(f"{settings_url(other)}/{rows['packages'][0]['id']}", json={"mode": "disabled"})).status_code == 204
    finally:
        offline.rename(other_root)
