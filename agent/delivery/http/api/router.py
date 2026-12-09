
import asyncio
import json
import logging
from contextlib import aclosing

from fastapi import APIRouter, Depends, HTTPException, Request

from agent.delivery.http.common.streaming import ChatStreamingResponse, stream_chat_chunks

from agent.modules.admin_auth import get_current_admin
from agent.modules.agents import get_catalog_service
from agent.modules.workflows import ACP_AGENT_GRAPH_TYPE, thread_is_acp
from agent.delivery.http.api.schemas import (
    ChatRequest,
    ChatResponse,
    EditChatRequest,
    GraphListResponse,
    HealthResponse,
    ModelCatalog,
    ModelCatalogListResponse,
    ModelOption,
    PairingCodeResponse,
    ProviderListResponse,
    ProviderSummary,
)
from agent.delivery.http.api.mcp import router as mcp_router
from agent.modules.agent_runtime import (
    build_run_params,
    run_agent,
    run_agent_full,
)
from agent.modules.agent_runtime import application_event
from agent.modules.conversations import create_thread_id
from agent.modules.notifications import RunAdmissionConflict, active_manager
from agent.shared.thread_ids import resolve_thread_id
from agent.modules.providers import (
    ModelPoolExhausted,
    list_provider_model_catalog,
    list_provider_model_catalogs,
    list_providers,
)
from agent.modules.users import Platform, get_pairing_service
from agent.modules.workspaces import (
    WorkspaceBinding,
    create_temp_workspace,
    get_thread_workspace_ref,
    is_temp_workspace,
    remember_thread_workspace_ref,
    resolve_workspace_ref,
)
from agent.modules.workflows import list_registered_workflows
from agent.shared.infrastructure.errors import classify_agent_error


logger = logging.getLogger(__name__)

DASHBOARD_USER_ID = "dashboard"

# Headers for streaming responses: disable caching and proxy buffering (e.g.
# nginx) so chunks reach the client as soon as they are yielded.
STREAM_RESPONSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


def _agent_error_event(exc: BaseException) -> dict[str, str]:
    agent_error = classify_agent_error(exc)
    return {
        "type": "error",
        "code": agent_error.code,
        "content": agent_error.message,
    }


async def _stream_agent_chunks(params: dict[str, object]):
    try:
        async with aclosing(run_agent(**params)) as chunks:
            async for chunk in chunks:
                yield chunk
    except RunAdmissionConflict as exc:
        yield json.dumps({"type": "error", "code": "response_conflict", "content": str(exc)}) + "\n"
    except Exception as exc:
        logger.exception("Failed to stream agent response")
        yield json.dumps(_agent_error_event(exc), ensure_ascii=False) + "\n"


async def accept_chat_response(request: ChatRequest, thread_id: str, admin: str):
    from agent.modules.agent_runtime import get_chat_stream_manager

    notifications = active_manager()
    if notifications is None or request.resume_payload is None:
        return None
    streams = get_chat_stream_manager()
    previous = await streams.get_session(thread_id)
    try:
        job_id = await notifications.accept_manual(
            thread_id=thread_id, interrupt_id=request.interrupt_id,
            payload=request.resume_payload.model_dump(exclude_none=True), owner_id=f"admin:{admin}",
            permission_mode=request.permission_mode,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    if job_id is None:
        return None
    for _ in range(100):
        session = await streams.get_session(thread_id)
        if session is not None and session is not previous and session.params.get("_execution_id") == job_id:
            return session
        await asyncio.sleep(0.05)
    raise HTTPException(503, "The response was saved and is queued. Reconnect to follow its execution.")


async def _resume_chunks(session, *, stream_messages=False, raise_errors=False):
    streamed_ids = set()
    async with aclosing(session.subscribe()) as events:
        async for event in events:
            update = application_event(event)
            if not update:
                continue
            event_type = update.get("type")
            if event_type in {"message", "final"}:
                content = str(update.get("content") or "")
                message_id = str(update.get("message_id") or "").removeprefix("lc_run--")
                if event_type == "message" and stream_messages and content:
                    streamed_ids.add(message_id)
                    yield content
                elif event_type == "final":
                    if message_id not in streamed_ids:
                        yield content
                    streamed_ids.discard(message_id)
            elif event_type == "error":
                if raise_errors:
                    message = update.get("content") or "Chat execution failed."
                    if update.get("code") == ModelPoolExhausted.code:
                        raise HTTPException(503, detail={
                            "code": update["code"], "message": message,
                            "pool_name": update.get("pool_name"), "retry_at": update.get("retry_at"),
                        })
                    raise HTTPException(500, detail=message)
                yield json.dumps(update, ensure_ascii=False) + "\n"


router = APIRouter(
    prefix="/v1/api",
    tags=["agent"],
    dependencies=[Depends(get_current_admin)],
)

router.include_router(mcp_router)


def _request_to_run_params(request: ChatRequest) -> dict[str, object]:
    thread_id = resolve_thread_id(request.thread_id) if request.thread_id else None
    if request.new_thread and not thread_id:
        thread_id = create_thread_id(
            platform=Platform.API,
            user_id=request.user_id,
        )

    params = {
        "platform": Platform.API,
        "user_id": request.user_id,
        "user_input": request.message,
        "workflow": request.workflow,
        "workspace": request.workspace,
        "agent_name": request.agent_name or "default",
        "provider": request.provider,
        "model": request.model,
        "resume": request.resume,
    }
    if request.permission_mode is not None:
        params["permission_mode"] = request.permission_mode
    if request.reasoning_effort is not None:
        params["reasoning_effort"] = request.reasoning_effort
    if request.acp_config_options:
        params["acp_config_options"] = request.acp_config_options
    if request.resume_payload is not None:
        params["resume_payload"] = request.resume_payload.model_dump(exclude_none=True)
    if request.checkpoint_id:
        params["checkpoint_id"] = request.checkpoint_id
    if request.attachments:
        params["attachments"] = [
            attachment.model_dump() for attachment in request.attachments
        ]
    if thread_id:
        params["thread_id"] = thread_id
    return build_run_params(**params)


async def _apply_workspace_to_run_params(
    request: ChatRequest | EditChatRequest,
    params: dict[str, object],
) -> None:
    thread_id = str(params.get("thread_id") or "")
    if not thread_id:
        return

    requested_workspace = request.workspace
    project_id = project_workspace_id = execution_backend = None
    if isinstance(request, ChatRequest):
        project_id = request.project_id
        project_workspace_id = request.project_workspace_id
        execution_backend = request.execution_backend

    from agent.modules.projects import get_project_workspace_service
    projects = get_project_workspace_service()
    owned = await projects.find_binding(
        requested_workspace,
        thread_id=request.thread_id,
        project_id=project_id,
        workspace_id=project_workspace_id,
    )
    if owned:
        if not request.thread_id:
            owned = await projects.prepare_chat(owned.project_id)
        await remember_thread_workspace_ref(thread_id, owned)
        if execution_backend and execution_backend != owned.execution.backend:
            if request.thread_id:
                raise HTTPException(status_code=400, detail="Use the session backend switch endpoint for an existing conversation.")
            operation = await projects.sessions.request(owned.project_id, thread_id, execution_backend,
                                                       owned.runtime_generation, owned.project_workspace_id)
            operation_workspace = operation["workspace"]["project_workspace_id"]
            task = projects.switcher.tasks.get(operation_workspace)
            if task:
                await asyncio.shield(task)
            owned = await projects.resolve_thread(thread_id)
            if owned.execution.backend != execution_backend:
                raise HTTPException(status_code=409, detail="The session backend could not be prepared. Retry the backend switch.")
        params["workspace"] = owned.execution
        return
    if (
        request.user_id == DASHBOARD_USER_ID
        and not request.thread_id
        and requested_workspace is not None
        and is_temp_workspace(requested_workspace)
    ):
        requested_workspace = None
    stored_workspace = None
    if requested_workspace is None and request.thread_id:
        try:
            stored_workspace = await get_thread_workspace_ref(request.thread_id)
        except Exception as exc:
            logger.debug(
                "Failed to load workspace for thread %s: %s",
                request.thread_id,
                exc,
            )

    effective_workspace = requested_workspace or stored_workspace
    if effective_workspace is not None:
        resolved = resolve_workspace_ref(effective_workspace)
        params["workspace"] = resolved
    elif request.user_id == DASHBOARD_USER_ID and not request.thread_id:
        # Dashboard chats may start without an explicit project. Provision a
        # hidden temporary local workspace for the thread instead of tying the
        # session to the default workspace root. It is remembered for the
        # thread and removed when the thread is deleted.
        resolved = await create_temp_workspace(thread_id)
        params["workspace"] = resolved
    else:
        resolved = resolve_workspace_ref(None)

    try:
        remembered_workspace = (
            requested_workspace.model_copy(update={"execution": resolved})
            if isinstance(requested_workspace, WorkspaceBinding) else resolved
        )
        await remember_thread_workspace_ref(thread_id, remembered_workspace)
    except Exception as exc:
        logger.debug(
            "Failed to remember workspace for thread %s: %s",
            thread_id,
            exc,
        )


def _ensure_chat_agent_available(agent_name: str | None) -> None:
    agent = get_catalog_service().get_agent_card(agent_name or "default")
    if agent is not None and agent.internal:
        raise HTTPException(status_code=403, detail="Internal agents can only be used by the system.")


async def check_scheduled_chat(thread_id: str | None, owner_id: str, *, allow_managed_resume=False):
    """Keep chat requests from bypassing the scheduled execution queue."""
    from agent.modules.agent_runtime import active_async_subagent_service
    from agent.modules.scheduler import waiting_run

    managed = active_async_subagent_service()
    if not thread_id or managed is None or not managed.container._persistence_ready:
        return None
    try:
        scheduled = await waiting_run(managed, resolve_thread_id(thread_id), owner_id, strict=True)
    except LookupError as exc:
        raise HTTPException(404, detail=str(exc)) from None
    if scheduled and not allow_managed_resume:
        raise HTTPException(409, detail="This scheduled run is managed by the execution queue. Use the scheduler API to resume or cancel it.")
    return scheduled


async def prepare_run_params(request: ChatRequest, browser_owner_id: str | None = None) -> dict[str, object]:
    _ensure_chat_agent_available(request.agent_name)
    _validate_pool_request(request)
    if request.thread_id:
        request = request.model_copy(update={"thread_id": resolve_thread_id(request.thread_id)})
    params = _request_to_run_params(request)
    if browser_owner_id is not None:
        params["browser_owner_id"] = browser_owner_id
    try:
        await _apply_workspace_to_run_params(request, params)
    except (KeyError, RuntimeError) as exc:
        from agent.modules.projects import ProjectWorkspaceError
        from agent.delivery.http.dashboard.routes.helpers.workspace import workspace_http_error
        if isinstance(exc, (KeyError, ProjectWorkspaceError)):
            raise workspace_http_error(exc) from exc
        raise
    return params


def _validate_pool_request(request: ChatRequest | EditChatRequest) -> None:
    from agent.modules.providers import get_model_pool_service, selected_pool_name, validate_pool_effort

    card = get_catalog_service().get_agent_card(request.agent_name or "default")
    if getattr(card, "graph_type", "") == ACP_AGENT_GRAPH_TYPE:
        # The external agent picks its own model; a remembered pool does not apply.
        return
    provider = request.provider or getattr(card, "provider", None)
    model = request.model or getattr(card, "model", None)
    try:
        pool = selected_pool_name(provider, model)
        if pool is not None:
            get_model_pool_service().get(pool)
            validate_pool_effort("@pool", request.reasoning_effort)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/chat", response_model=ChatResponse)
async def chat_sync(request: ChatRequest, admin: str = Depends(get_current_admin)):
    """Send a chat message and return the full agent response synchronously."""
    await check_scheduled_chat(request.thread_id, f"admin:{admin}")
    params = await prepare_run_params(request, browser_owner_id=f"admin:{admin}")

    try:
        session = None
        if request.resume_payload is not None:
            session = await accept_chat_response(request, str(params["thread_id"]), admin)
        if session is None:
            response = await run_agent_full(**params)
        else:
            response = ""
            async with aclosing(_resume_chunks(session, raise_errors=True)) as chunks:
                async for chunk in chunks:
                    response = chunk
    except RunAdmissionConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ModelPoolExhausted as exc:
        raise HTTPException(503, {"code": exc.code, "message": str(exc), "pool_name": exc.pool_name,
                                  "retry_at": exc.retry_at}) from exc
    return ChatResponse(
        response=response,
        thread_id=params["thread_id"],
        workflow=params["workflow"],
    )


@router.post("/chat/stream")
async def chat_stream(request: ChatRequest, http_request: Request, admin: str = Depends(get_current_admin)):
    """Stream the agent response as plain text chunks."""
    await check_scheduled_chat(request.thread_id, f"admin:{admin}")
    params = await prepare_run_params(request, browser_owner_id=f"admin:{admin}")

    session = None
    if request.resume_payload is not None:
        session = await accept_chat_response(request, str(params["thread_id"]), admin)
    elif not request.resume and (notifications := active_manager()) is not None:
        try:
            await notifications.prepare_new_run(str(params["thread_id"]), check_only=True)
        except RunAdmissionConflict as exc:
            raise HTTPException(409, str(exc)) from None
    chunks = _resume_chunks(session, stream_messages=True) if session else _stream_agent_chunks(params)
    return ChatStreamingResponse(
        stream_chat_chunks(chunks, http_request),
        media_type="text/plain",
        headers=STREAM_RESPONSE_HEADERS,
    )


async def prepare_edit_params(request: EditChatRequest, admin: str):
    """Validate an edit and prepare the shared runtime parameters."""
    if not request.message.strip():
        raise HTTPException(status_code=400, detail="Edited message cannot be empty.")

    _ensure_chat_agent_available(request.agent_name)
    requested_graph = request.workflow or getattr(get_catalog_service().get_agent_card(request.agent_name or "default"), "graph_type", "")
    if requested_graph == ACP_AGENT_GRAPH_TYPE or await thread_is_acp(resolve_thread_id(request.thread_id)):
        raise HTTPException(status_code=409, detail="Messages in ACP agent conversations cannot be edited: the agent's session cannot rewind.")
    _validate_pool_request(request)
    request = request.model_copy(update={"thread_id": resolve_thread_id(request.thread_id)})
    params = build_run_params(
        platform=Platform.API,
        user_id=request.user_id,
        user_input=request.message,
        thread_id=request.thread_id,
        workflow=request.workflow,
        workspace=request.workspace,
        agent_name=request.agent_name or "default",
        provider=request.provider,
        model=request.model,
        reasoning_effort=request.reasoning_effort,
        permission_mode=request.permission_mode,
    )

    params["message_index"] = request.message_index
    params["browser_owner_id"] = f"admin:{admin}"
    params["source_checkpoint_id"] = request.source_checkpoint_id
    # The dashboard always receives reasoning; its own toggle decides display.
    params["emit_thinking"] = True
    try:
        await _apply_workspace_to_run_params(request, params)
    except (KeyError, RuntimeError) as exc:
        from agent.modules.projects import ProjectWorkspaceError
        from agent.delivery.http.dashboard.routes.helpers.workspace import workspace_http_error
        if isinstance(exc, (KeyError, ProjectWorkspaceError)):
            raise workspace_http_error(exc) from exc
        raise

    return params


@router.get("/graphs", response_model=GraphListResponse)
async def list_graphs():
    """List all registered workflow graphs."""
    return {"graphs": list_registered_workflows()}


def _provider_summary(provider) -> ProviderSummary:
    return ProviderSummary(
        name=provider.name,
        type=str(provider.provider_type),
        default_model=provider.default_model,
        models=list(provider.models),
        enabled=provider.enabled,
    )


def _model_catalog(catalog) -> ModelCatalog:
    return ModelCatalog(
        provider=catalog.provider,
        provider_type=catalog.provider_type,
        default_model=catalog.default_model,
        can_list_models=catalog.can_list_models,
        models=[
            ModelOption(
                id=option.id,
                label=option.label,
                source=option.source,
                reasoning_effort_levels=list(option.reasoning_effort_levels) if option.reasoning_effort_levels is not None else None,
                reasoning_effort_default=option.reasoning_effort_default,
                context_window=option.context_window,
                input_types=list(option.input_types)
                if option.input_types is not None
                else None,
                output_types=list(option.output_types)
                if option.output_types is not None
                else None,
            )
            for option in catalog.models
        ],
        error=catalog.error,
    )


@router.get("/providers", response_model=ProviderListResponse)
async def api_list_providers():
    """List all configured LLM providers and their available models."""
    providers = list_providers()
    return ProviderListResponse(
        providers=[_provider_summary(provider) for provider in providers]
    )


@router.get("/providers/models", response_model=ModelCatalogListResponse)
async def api_list_provider_models(refresh: bool = False):
    """List model catalogs for all configured providers. Use refresh=true to re-fetch from upstream."""
    catalogs = await list_provider_model_catalogs(include_remote=refresh)
    return ModelCatalogListResponse(
        providers=[_model_catalog(catalog) for catalog in catalogs]
    )


@router.get("/providers/{provider_name}/models", response_model=ModelCatalog)
async def api_list_provider_models_for_provider(
    provider_name: str,
    refresh: bool = False,
):
    """List model catalog for a specific provider. Use refresh=true to re-fetch from upstream."""
    catalog = await list_provider_model_catalog(
        provider_name,
        include_remote=refresh,
    )
    return _model_catalog(catalog)


@router.get("/health", response_model=HealthResponse)
async def health():
    """Health check endpoint returning service status and registered graphs."""
    return {"status": "ok", "graphs": list_registered_workflows()}


@router.post("/users/pairing-code", response_model=PairingCodeResponse)
async def generate_pairing_code():
    """Generate a one-time pairing code for client authentication."""
    pairing_service = get_pairing_service()
    pairing_code, user_id = await pairing_service.create_pairing_root_user_and_code()
    return PairingCodeResponse(user_id=str(user_id), pairing_code=pairing_code)
