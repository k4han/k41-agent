from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response

from agent.modules.admin_auth import get_current_admin
from agent.modules.channels.models import CustomWebhook
from agent.modules.channels.webhooks import (
    WEBHOOK_PATH_PREFIX,
    WebhookDestination,
    WebhookSettings,
    create_webhook,
    delete_webhook,
    list_webhooks,
    list_webhook_destinations,
    rotate_webhook_secret,
    update_webhook,
)

router = APIRouter(prefix="/dashboard-api/channels/webhooks")
CurrentAdmin = Annotated[str, Depends(get_current_admin)]


class WebhookView(WebhookSettings):
    id: UUID
    path: str


class WebhookWithSecret(WebhookView):
    secret: str


def _view(webhook: CustomWebhook) -> WebhookView:
    return WebhookView(
        id=webhook.public_id,
        path=f"{WEBHOOK_PATH_PREFIX}{webhook.public_id}",
        name=webhook.name,
        platform=webhook.platform,
        channel_id=webhook.channel_id,
        enabled=webhook.enabled,
    )


def _with_secret(webhook: CustomWebhook, secret: str, response: Response) -> WebhookWithSecret:
    response.headers["Cache-Control"] = "no-store"
    return WebhookWithSecret(**_view(webhook).model_dump(), secret=secret)


@router.get("")
async def get_webhooks(admin: CurrentAdmin) -> dict[str, list[WebhookView]]:
    return {"webhooks": [_view(webhook) for webhook in await list_webhooks(int(admin))]}


@router.get("/destinations")
async def get_webhook_destinations() -> dict[str, list[WebhookDestination]]:
    return {"destinations": await list_webhook_destinations()}


@router.post("", status_code=201)
async def post_webhook(body: WebhookSettings, response: Response, admin: CurrentAdmin) -> WebhookWithSecret:
    webhook, secret = await create_webhook(int(admin), body)
    return _with_secret(webhook, secret, response)


@router.put("/{webhook_id:uuid}")
async def put_webhook(webhook_id: UUID, body: WebhookSettings, admin: CurrentAdmin) -> WebhookView:
    webhook = await update_webhook(int(admin), str(webhook_id), body)
    if webhook is None:
        raise HTTPException(404, "Webhook not found.")
    return _view(webhook)


@router.delete("/{webhook_id:uuid}", status_code=204, response_class=Response)
async def remove_webhook(webhook_id: UUID, admin: CurrentAdmin) -> Response:
    if not await delete_webhook(int(admin), str(webhook_id)):
        raise HTTPException(404, "Webhook not found.")
    return Response(status_code=204)


@router.post("/{webhook_id:uuid}/rotate-secret")
async def post_rotate_secret(webhook_id: UUID, response: Response, admin: CurrentAdmin) -> WebhookWithSecret:
    rotated = await rotate_webhook_secret(int(admin), str(webhook_id))
    if rotated is None:
        raise HTTPException(404, "Webhook not found.")
    webhook, secret = rotated
    return _with_secret(webhook, secret, response)
