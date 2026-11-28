from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Header, HTTPException, Request

from agent.shared.infrastructure.validation import is_placeholder_value

router = APIRouter(tags=["github"])
logger = logging.getLogger(__name__)

MAX_WEBHOOK_BODY_BYTES = 25_000_000


@router.post("/channels/github/webhook", status_code=202)
async def github_webhook(
    request: Request,
    event: str | None = Header(default=None, alias="X-GitHub-Event", max_length=100),
    delivery_id: str | None = Header(default=None, alias="X-GitHub-Delivery", max_length=255),
    signature: str | None = Header(default=None, alias="X-Hub-Signature-256"),
) -> dict[str, str]:
    from agent.modules.github import (
        get_github_automation_service,
        get_github_settings,
        verify_webhook_signature,
    )

    settings = await asyncio.to_thread(get_github_settings, fresh_enabled=True)
    if not settings.enabled:
        raise HTTPException(status_code=503, detail="GitHub webhook is disabled.")
    if is_placeholder_value(settings.webhook_secret):
        raise HTTPException(status_code=503, detail="GitHub webhook secret is not configured.")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_WEBHOOK_BODY_BYTES:
            raise HTTPException(status_code=413, detail="GitHub webhook payload is too large.")
        body.extend(chunk)
    if not verify_webhook_signature(secret=settings.webhook_secret, body=body, signature_header=signature):
        raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature.")

    try:
        payload = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(status_code=400, detail="Invalid GitHub webhook payload.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid GitHub webhook payload.")

    try:
        service = get_github_automation_service(request)
        await service.webhook_queue.enqueue(event=event or "", delivery_id=delivery_id or "", payload=payload)
    except Exception as exc:
        logger.exception("Could not persist GitHub webhook delivery %s.", delivery_id)
        raise HTTPException(status_code=503, detail="GitHub webhook queue is unavailable.") from exc
    return {"status": "accepted", "delivery_id": delivery_id or ""}
