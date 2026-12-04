from agent.modules.projects.models import Project, ProjectSecret, ProjectSkillOverride, ProjectWorkspace, WorkspaceRuntime


def __getattr__(name):
    from importlib import import_module
    modules = {
        "get_project_workspace_service": "workspaces", "ProjectWorkspaceService": "workspaces",
        "ProjectWorkspaceError": "workspaces", "source_key": "workspaces", "managed_backend": "backend",
        "get_project_instructions": "resources", "save_project_instructions": "resources",
        "project_instructions_context": "resources",
        "register_thread_project": "repository", "cursor_condition": "repository", "encode_cursor": "repository",
        "storage_timestamp": "workspaces", "_session": "workspaces",
        "project_secret_context": "secrets", "resolve_execution_secrets": "secrets",
        "SkillMode": "skill_overrides", "resolve_skill_overrides": "skill_overrides",
        "list_project_skills": "skill_overrides", "set_project_skill": "skill_overrides",
        "LocalProjectStorage": "storage",
        "ACTIVE_PHASES": "runtime_switch", "transition_summary": "runtime_switch", "transition_state": "runtime_switch",
        "apply_workspace_revision": "local_sync", "diff_workspace_revision": "local_sync",
        "has_conflicting_revision": "local_sync", "read_workspace_snapshot": "local_sync",
        "_apply": "local_sync", "_capture": "local_sync", "_plan": "local_sync",
        "_recover_replacement": "local_sync", "_run_writer": "local_sync", "_same_entry": "local_sync",
        "_sweep_temporary": "local_sync", "_verify": "local_sync", "plan_changes": "local_sync",
    }
    if name not in modules:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f"{__name__}.{modules[name]}"), name)


from agent.modules.projects.service import add_project, get_project, import_existing_projects, list_projects, update_project

__all__ = ["Project", "ProjectSecret", "ProjectSkillOverride", "ProjectWorkspace", "WorkspaceRuntime", "add_project", "get_project", "import_existing_projects", "list_projects", "update_project"]
__all__ += ["get_project_workspace_service", "ProjectWorkspaceService", "ProjectWorkspaceError", "source_key", "managed_backend",
            "get_project_instructions", "save_project_instructions", "project_instructions_context",
            "register_thread_project", "cursor_condition", "encode_cursor",
            "storage_timestamp", "_session", "project_secret_context", "resolve_execution_secrets",
            "SkillMode", "resolve_skill_overrides", "list_project_skills", "set_project_skill",
            "LocalProjectStorage", "ACTIVE_PHASES", "transition_summary", "transition_state",
            "apply_workspace_revision", "diff_workspace_revision", "has_conflicting_revision", "read_workspace_snapshot",
            "_apply", "_capture", "_plan", "_recover_replacement", "_run_writer", "_same_entry", "_sweep_temporary", "_verify", "plan_changes"]
