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
    from agent.modules.github.service import GitHubAutomationService

logger = logging.getLogger(__name__)

INSTALLATION_EVENTS = {"installation", "installation_repositories"}
WEBHOOK_EVENTS = {"issues", "issue_comment", "pull_request_review_comment", *INSTALLATION_EVENTS}
DELIVERY_RETENTION = timedelta(days=30)
DELIVERY_CONCURRENCY = 4
DELIVERY_RETRY_DELAYS = (5, 30)
DELIVERY_POLL_SECONDS = 2
DELIVERY_LEASE_SECONDS = 60
DELIVERY_HEARTBEAT_SECONDS = 10


class WebhookProcessingError(RuntimeError):
    """A webhook failure message safe to show in the dashboard."""


def delivery_was_processed(result: dict[str, Any]) -> bool:
    return result["status"] in {"submitted", "synced"} or result.get("reason") == "duplicate_issue_task"


class GitHubWebhookQueue:
    def __init__(self, service: GitHubAutomationService, *, claim_ttl: timedelta) -> None:
        self.service = service
        self.claim_ttl = claim_ttl
        self._wake = asyncio.Event()
        self._runner: asyncio.Task[None] | None = None
        self._task_tokens: set[str] = set()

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
            self._runner = asyncio.create_task(self._run(), name="github-webhook-queue")

    def track_task(self, token: str) -> None:
        self._task_tokens.add(token)

    async def settle_task(self, delivery_id: str, token: str, *, error: str | None) -> None:
        try:
            await self.service.store.settle_delivery_task(delivery_id, token, error=error)
        finally:
            self._task_tokens.discard(token)
            self._wake.set()

    async def retry_failed(self, delivery_id: str) -> bool:
        retried = await self.service.store.retry_failed_delivery(delivery_id)
        if retried:
            self._wake.set()
        return retried

    async def shutdown(self) -> None:
        if self._runner is not None:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
            self._runner = None
            self._task_tokens.clear()

    async def _run(self) -> None:
        active: dict[str, tuple[str, asyncio.Task[None]]] = {}
        prune_at = utcnow()
        heartbeat_at = utcnow()
        try:
            while True:
                self._wake.clear()
                active = {key: work for key, work in active.items() if not work[1].done()}
                try:
                    if utcnow() >= heartbeat_at:
                        tokens = self._task_tokens | {token for token, _ in active.values()}
                        await self.service.store.renew_delivery_leases(tokens, lease_seconds=DELIVERY_LEASE_SECONDS)
                        recovered = await self.service.store.recover_expired_deliveries() or []
                        if recovered:
                            from agent.bootstrap.container import get_active_container

                            container = get_active_container()
                            task_manager = getattr(container, "_task_manager", None) if container is not None else None
                            if task_manager is not None:
                                for item in recovered:
                                    task_manager.mark_recovered_failure(
                                        item["task_id"],
                                        error=item["error"],
                                        completed_at=item["completed_at"],
                                    )
                        heartbeat_at = utcnow() + timedelta(seconds=DELIVERY_HEARTBEAT_SECONDS)
                    if utcnow() >= prune_at:
                        await self.service.store.prune_deliveries(max_age=DELIVERY_RETENTION)
                        prune_at = utcnow() + timedelta(days=1)
                    slots = DELIVERY_CONCURRENCY - len(active)
                    if slots and await self.service.webhook_enabled():
                        deliveries = await self.service.store.ready_deliveries(
                            limit=slots, active=set(active), claim_cutoff=utcnow() - self.claim_ttl,
                        )
                        for delivery in deliveries:
                            token = uuid4().hex
                            task = asyncio.create_task(
                                self._process(delivery.delivery_id, token), name="github-webhook-delivery",
                            )
                            active[delivery.delivery_id] = token, task
                            task.add_done_callback(lambda _: self._wake.set())
                except Exception:
                    logger.exception("Could not read the GitHub webhook queue.")
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=DELIVERY_POLL_SECONDS)
                except TimeoutError:
                    pass
        finally:
            tasks = [task for _, task in active.values()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _process(self, delivery_id: str, token: str) -> None:
        store = self.service.store
        try:
            delivery = await store.claim_delivery(delivery_id, token, lease_seconds=DELIVERY_LEASE_SECONDS)
            if delivery is None:
                return
            try:
                result = await self.service.handle_webhook(
                    event=delivery.event, delivery_id=delivery.delivery_id,
                    payload=json.loads(delivery.payload_json), lease_token=token,
                )
            except asyncio.CancelledError:
                await store.defer_delivery(delivery_id, token, seconds=0)
                raise
            except Exception as exc:
                logger.exception(
                    "GitHub webhook processing failed: event=%s delivery=%s action=%s repo=%s",
                    delivery.event, delivery_id, delivery.action, delivery.repository_full_name,
                )
                error = (
                    str(exc) if isinstance(exc, WebhookProcessingError)
                    else f"Webhook processing failed ({type(exc).__name__})."
                )
                if delivery.attempts < len(DELIVERY_RETRY_DELAYS):
                    await store.defer_delivery(
                        delivery_id, token, seconds=DELIVERY_RETRY_DELAYS[delivery.attempts], error=error,
                    )
                else:
                    await store.fail_delivery(delivery_id, token, error=error)
                return
            if result["status"] in {"deferred", "paused"}:
                await store.defer_delivery(
                    delivery_id, token, seconds=DELIVERY_POLL_SECONDS, blocked_by=result.get("blocked_by"),
                )
                return
            if result["status"] != "submitted":
                await store.finish_delivery(delivery_id, token, keep=delivery_was_processed(result))
            logger.info(
                "GitHub webhook handled: event=%s delivery=%s action=%s repo=%s status=%s reason=%s",
                delivery.event, delivery_id, delivery.action, delivery.repository_full_name,
                result["status"], result.get("reason", ""),
            )
        except Exception:
            logger.exception("Could not update GitHub webhook delivery %s.", delivery_id)
