"""Resolve legacy named imports without loading implementation modules eagerly."""

from importlib import import_module


_EXPORT_GROUPS = {
    "execution": (
        'resolve_dispatched_calls',
    ),
    "builtin.image.generate_image": (
        'get_generated_images_dir',
    ),
    "builtin.utility.plan_mode": (
        'PLAN_MODE_TOOL_NAME', 'PLAN_REVIEW_APPROVED_PREFIX', 'PLAN_REVIEW_INTERRUPT_TYPE',
        'PLAN_REVIEW_REVISION_PREFIX', 'PlanModeRespondInput', 'PlanModeResumePayload',
        'REQUEST_PLAN_REVIEW_TOOL_NAME', 'RequestPlanReviewInput', 'plan_mode_respond',
        'request_plan_review',
    ),
    "builtin.utility.plan_resume": (
        'PlanResumePayload',
    ),
    "builtin.utility.ask_user": (
        'ASK_USER_INTERRUPT_TYPE', 'ASK_USER_TOOL_NAME', 'AskUserAnswerResumePayload',
        'AskUserFreeText', 'AskUserInput', 'AskUserOption', 'AskUserQuestion',
        '_validate_answer_payload', 'HumanResumePayload', 'UserQuestionAnswer',
    ),
    "builtin.file.adapter": (
        'coding_message_for_model', 'prepare_tool_batch',
    ),
    "builtin.file.service": (
        'clear_conversation_storage', 'stop_thread_processes',
    ),
    "builtin.file.processes": (
        'resolve_shell',
    ),
    "permissions.batch": (
        'prepare_permissions',
    ),
    "permissions": (
        'get_permissions',
    ),
    "permissions.authorization": (
        'permission_execution',
    ),
    "permissions.engine": (
        'Permissions', 'evaluate', 'operation_policy',
    ),
    "permissions.events": (
        'pending_permission_requests', 'permission_request_event',
    ),
    "permissions.models": (
        'AcpPermissionResume', 'PermissionResume', 'offered_decision',
    ),
    "permissions.modes": (
        'PermissionMode', 'resolve_mode',
    ),
    "permissions.risk": (
        'RiskLevel', 'acp_operations', 'acp_shell_binding', 'classify_acp_tool_call',
    ),
    "runtime.context": (
        'ToolContext', 'get_thread_id', ('get_runtime_context_value', 'get_context_value'),
    ),
    "runtime.contracts": (
        'CodingError', 'InvocationContext',
    ),
    "runtime.invocation": (
        'invocation_context',
    ),
    "runtime.output_policy": (
        'TextCapture', ('bound_tool_text', 'bounded_text'),
    ),
    "runtime.output_retention": (
        'retain_tool_messages',
    ),
    "runtime.path_guard": (
        'resolve_safe_path',
    ),
    "runtime.paths": (
        'comparable_path',
    ),
    "runtime.process_control": (
        ('kill_process_tree', 'kill_tree'), ('spawn_contained_process', 'spawn_contained'),
    ),
    "runtime.windows_job": (
        'WindowsJob',
    ),
    "runtime.remote": (
        'coding_authorization_scope',
    ),
    "runtime.results": (
        'ToolResult',
    ),
    "runtime.sandbox": (
        'build_safe_env',
    ),
    "runtime.secret_policy": (
        'validate_execution_secrets', 'validate_secret_name', 'validate_secret_value',
    ),
    "runtime.shell_guard": (
        'check_command_blocked',
    ),
    "runtime.storage": (
        'atomic_json', 'conversation_key',
    ),
    "runtime.targets": (
        'forget_machine',
    ),
    "runtime.thread_storage": (
        'THREAD_STORAGE_BASE_DIR', 'THREAD_STORAGE_DIRS', 'attachment_upload_path',
        'ensure_git_exclude', 'ensure_physical_workspace_storage', 'ensure_sandbox_workspace_storage',
        'ensure_workspace_storage_root', 'generated_images_dir_for_workspace',
        'hydrate_workspace_storage', 'hydrate_workspace_storage_to_sandbox', 'ingest_attachment_file',
        'ingest_attachment_file_to_sandbox', 'root_thread_id', 'sanitize_thread_id',
        'sanitize_workspace_key', 'save_generated_image', 'sync_back_workspace_storage',
        'virtual_generated_image_path', 'workspace_storage_root',
    ),
    "_compat": (
        'get_coding_service',
    ),
}


def _legacy_exports():
    for module, names in _EXPORT_GROUPS.items():
        for entry in names:
            alias, name = entry if isinstance(entry, tuple) else (entry, entry)
            yield alias, (module, name)


_EXPORTS = dict(_legacy_exports())


def get_coding_service(*args, **kwargs):
    from agent.modules.tools.builtin.file import service

    return service.get_coding_service(*args, **kwargs)


def legacy_export(name: str):
    entry = _EXPORTS.get(name)
    if entry is None:
        raise AttributeError(f"module 'agent.modules.tools' has no attribute {name!r}")
    module, attribute = entry
    return getattr(import_module(f"agent.modules.tools.{module}"), attribute)
