from __future__ import annotations

import json
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request

from agent.modules.channels.webhooks import (
    WEBHOOK_PATH_PREFIX,
    WEBHOOK_SECRET_HEADER,
    WebhookTargetUnavailable,
    deliver_webhook_message,
    get_enabled_webhook,
    validate_webhook_message,
    verify_webhook_secret,
)

router = APIRouter(tags=["custom-webhooks"])
MAX_BODY_BYTES = 64 * 1024
TEXT_MEDIA_TYPES = {"text/plain", "text/markdown"}


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


async def _read_message(request: Request) -> str:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in TEXT_MEDIA_TYPES and content_type != "application/json":
        raise HTTPException(415, "Use text/plain, text/markdown, or application/json.")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, "Webhook body exceeds 64 KiB.")
        body.extend(chunk)

    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(400, "Request body must be UTF-8.") from exc

    if content_type in TEXT_MEDIA_TYPES:
        return text
    try:
        payload = json.loads(text, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(400, "Invalid JSON body.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        raise HTTPException(422, "Send a JSON object with a string 'text' field.")
    return payload["text"]


@router.post(
    f"{WEBHOOK_PATH_PREFIX}{{webhook_id:uuid}}",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "text/plain": {"schema": {"type": "string"}},
                "text/markdown": {"schema": {"type": "string"}},
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["text"],
                        "properties": {"text": {"type": "string"}},
                    }
                },
            },
        }
    },
)
async def receive_custom_webhook(
    webhook_id: UUID,
    request: Request,
    secret: str | None = Header(default=None, alias=WEBHOOK_SECRET_HEADER),
) -> dict[str, str]:
    webhook = await get_enabled_webhook(str(webhook_id))
    if webhook is None:
        raise HTTPException(404, "Webhook not found.")
    if not verify_webhook_secret(webhook, secret):
        raise HTTPException(401, "Invalid webhook secret.")

    message = await _read_message(request)
    try:
        validate_webhook_message(webhook.platform, message)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    try:
        delivered = await deliver_webhook_message(webhook, message)
    except WebhookTargetUnavailable as exc:
        raise HTTPException(503, "Destination channel is not ready.") from exc
    except TimeoutError as exc:
        raise HTTPException(504, "Channel delivery timed out.") from exc
    if not delivered:
        raise HTTPException(502, "Could not send the message to the channel.")
    return {"status": "sent"}
