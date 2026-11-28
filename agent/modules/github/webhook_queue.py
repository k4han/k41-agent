from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from agent.modules.github.prompts import optional_int
from agent.shared.infrastructure.db.base import utcnow

if TYPE_CHECKING:
    from agent.modules.github.models import GitHubWebhookDelivery
    from agent.modules.github.service import GitHubAutomationService

logger = logging.getLogger(__name__)

INSTALLATION_EVENTS = {"installation", "installation_repositories"}
WEBHOOK_EVENTS = {"issues", "issue_comment", "pull_request_review_comment", *INSTALLATION_EVENTS}
DELIVERY_RETENTION = timedelta(days=30)
DELIVERY_CONCURRENCY = 4
DELIVERY_RETRY_DELAYS = (5, 30)
DELIVERY_POLL_SECONDS = 2


def delivery_was_processed(result: dict[str, Any]) -> bool:
    return result["status"] in {"submitted", "synced"} or result.get("reason") == "duplicate_issue_task"


class GitHubWebhookQueue:
    def __init__(self, service: GitHubAutomationService, *, claim_ttl: timedelta) -> None:
        self.service = service
        self.claim_ttl = claim_ttl
        self._wake = asyncio.Event()
        self._runner: asyncio.Task[None] | None = None

    async def enqueue(self, *, event: str, delivery_id: str, payload: dict[str, Any]) -> None:
        if event not in WEBHOOK_EVENTS:
            return
        subject = payload.get("pull_request") if event == "pull_request_review_comment" else payload.get("issue")
        repository = payload.get("repository")
        number = optional_int(subject.get("number")) if isinstance(subject, dict) else None
        full_name = str(repository.get("full_name") or "") if isinstance(repository, dict) else ""
        await self.service.store.mark_delivery_seen(
            delivery_id or uuid4().hex,
            event=event,
            action=str(payload.get("action") or ""),
            repository_full_name=full_name.casefold() if event not in INSTALLATION_EVENTS else "",
            subject_number=number if number and 0 < number < 2**31 else 0,
            payload=payload,
        )
        self._wake.set()

    async def start(self) -> None:
        if self._runner is None:
            # Background task execution belongs to this application runtime.
            await self.service.store.clear_issue_task_claims()
            self._runner = asyncio.create_task(self._run(), name="github-webhook-queue")

    async def shutdown(self) -> None:
        if self._runner is not None:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
            self._runner = None

    async def _run(self) -> None:
        active: dict[str, asyncio.Task[None]] = {}
        prune_at = utcnow()
        try:
            while True:
                self._wake.clear()
                active = {key: task for key, task in active.items() if not task.done()}
                try:
                    if utcnow() >= prune_at:
                        await self.service.store.prune_deliveries(max_age=DELIVERY_RETENTION)
                        prune_at = utcnow() + timedelta(days=1)
                    slots = DELIVERY_CONCURRENCY - len(active)
                    if slots:
                        deliveries = await self.service.store.ready_deliveries(
                            limit=slots, active=set(active), claim_cutoff=utcnow() - self.claim_ttl,
                        )
                        for delivery in deliveries:
                            task = asyncio.create_task(self._process(delivery), name="github-webhook-delivery")
                            active[delivery.delivery_id] = task
                            task.add_done_callback(lambda _: self._wake.set())
                except Exception:
                    logger.exception("Could not read the GitHub webhook queue.")
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=DELIVERY_POLL_SECONDS)
                except TimeoutError:
                    pass
        finally:
            for task in active.values():
                task.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)

    async def _process(self, delivery: GitHubWebhookDelivery) -> None:
        store = self.service.store
        try:
            try:
                result = await self.service.handle_webhook(
                    event=delivery.event, delivery_id=delivery.delivery_id,
                    payload=json.loads(delivery.payload_json), queued=True,
                )
            except Exception:
                logger.exception(
                    "GitHub webhook processing failed: event=%s delivery=%s action=%s repo=%s",
                    delivery.event, delivery.delivery_id, delivery.action, delivery.repository_full_name,
                )
                if delivery.attempts < len(DELIVERY_RETRY_DELAYS):
                    await store.defer_delivery(
                        delivery.delivery_id, seconds=DELIVERY_RETRY_DELAYS[delivery.attempts], failed=True,
                    )
                else:
                    await store.finish_delivery(delivery.delivery_id, keep=False)
                return

            if result["status"] == "deferred":
                await store.defer_delivery(
                    delivery.delivery_id, seconds=DELIVERY_POLL_SECONDS, blocked_by=result["blocked_by"],
                )
                return

            await store.finish_delivery(delivery.delivery_id, keep=delivery_was_processed(result))
            logger.info(
                "GitHub webhook handled: event=%s delivery=%s action=%s repo=%s status=%s reason=%s",
                delivery.event, delivery.delivery_id, delivery.action, delivery.repository_full_name,
                result["status"], result.get("reason", ""),
            )
        except Exception:
            logger.exception("Could not update GitHub webhook delivery %s.", delivery.delivery_id)
            await asyncio.sleep(DELIVERY_POLL_SECONDS)
