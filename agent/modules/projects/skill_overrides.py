"""Project-wide skill choices shared by dashboard and runtime."""

from dataclasses import asdict
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from agent.modules.projects import service as catalog
from agent.modules.projects.models import ProjectSkillOverride
from agent.modules.projects.workspaces import ProjectWorkspaceError, get_project_workspace_service
from agent.modules.skills.sources import SkillOverrides, skill_override_key
from agent.modules.workspaces import WorkspaceBinding, WorkspaceUnavailableError
from agent.shared.infrastructure.revisions import SKILLS_REVISION, bump_revision

SkillMode = Literal["inherit", "enabled", "disabled"]


async def get_skill_overrides(project_id: int) -> SkillOverrides:
    try:
        async with await catalog.get_async_session() as session:
            rows = (await session.execute(select(ProjectSkillOverride).where(
                ProjectSkillOverride.project_id == project_id,
            ))).scalars()
            return {(row.source_scope, row.source_key): row.enabled for row in rows}
    except SQLAlchemyError as exc:
        raise ProjectWorkspaceError("Project skill settings are temporarily unavailable.") from exc


async def resolve_skill_overrides(workspace, *, thread_id: str | None = None) -> tuple[WorkspaceBinding | None, SkillOverrides]:
    from agent.bootstrap.container import get_active_container

    container = get_active_container()
    if container is None or not container.persistence_ready or (workspace is None and thread_id is None):
        return None, {}
    binding = await get_project_workspace_service(container).find_binding(workspace, thread_id=thread_id)
    if binding is None:
        return None, {}
    return binding, await get_skill_overrides(binding.project_id)


async def _inventory(project_id: int):
    from agent.modules.skills import get_skill_packages

    packages = get_skill_packages()
    try:
        binding = await get_project_workspace_service().binding(project_id)
    except ProjectWorkspaceError as exc:
        if exc.code != "migration_required":
            raise
        return await packages.inventory(scope="global"), str(exc)
    return await packages.project_inventory(binding.execution)


async def list_project_skills(project_id: int) -> dict:
    from agent.modules.skills.packages import apply_skill_overrides

    packages, scan_error = await _inventory(project_id)
    overrides = await get_skill_overrides(project_id)
    effective = apply_skill_overrides(packages, overrides)
    result = []
    for default, package in zip(packages, effective, strict=True):
        source = package.source
        override = overrides.get(skill_override_key(source.scope, package.id, source.directory))
        mode = "inherit" if override is None else "enabled" if override else "disabled"
        result.append({**asdict(package), "default_enabled": default.enabled, "mode": mode})
    return {"packages": result, "project_scan_error": scan_error}


async def set_project_skill(project_id: int, package_id: str, mode: SkillMode) -> None:
    packages, scan_error = await _inventory(project_id)
    package = next((item for item in packages if item.id == package_id), None)
    if package is None:
        if scan_error:
            raise WorkspaceUnavailableError(scan_error)
        raise FileNotFoundError("Skill package was not found in this project.")
    if mode == "enabled" and not package.valid:
        raise ValueError("Fix the skill package errors before enabling it.")
    source_scope, source_key = skill_override_key(package.source.scope, package.id, package.source.directory)
    try:
        async with await catalog.get_async_session() as session:
            row = ProjectSkillOverride
            if mode == "inherit":
                statement = delete(row).where(
                    row.project_id == project_id, row.source_scope == source_scope, row.source_key == source_key,
                )
            else:
                insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
                statement = insert(row).values(
                    project_id=project_id, source_scope=source_scope, source_key=source_key, enabled=mode == "enabled",
                )
                statement = statement.on_conflict_do_update(
                    index_elements=[row.project_id, row.source_scope, row.source_key],
                    set_={"enabled": statement.excluded.enabled},
                )
            await session.execute(statement)
            await session.commit()
    except SQLAlchemyError as exc:
        raise ProjectWorkspaceError("Project skill settings could not be saved.") from exc
    bump_revision(SKILLS_REVISION)
