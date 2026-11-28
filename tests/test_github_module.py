from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from agent.modules.agent_runtime.background_tasks import BackgroundTask, BackgroundTaskCompletionError, TaskStatus
from agent.modules.github.service import GitHubAutomationService, GitHubTaskContext, verify_webhook_signature
from agent.modules.github.workspace import PreparedWorkspace, GitHubWorkspaceManager, sanitize_branch_name

INITIAL_COMMIT = "a" * 40


@pytest_asyncio.fixture()
async def github_store_db(tmp_path):
    from agent.shared.infrastructure.db import (
        Base,
        close_async_engine,
        initialize_async_engine,
    )
    from agent.shared.infrastructure.db.models import load_orm_models

    await close_async_engine()

    db_path = tmp_path / "github_store.sqlite"
    db_url = f"sqlite:///{db_path.resolve().as_posix()}"

    from agent.bootstrap.container import create_test_container, set_active_container

    set_active_container(create_test_container(database_url=db_url))

    load_orm_models()
    await initialize_async_engine(metadata=Base.metadata)

    try:
        yield
    finally:
        await close_async_engine()


class FakeClient:
    def __init__(self) -> None:
        self.comments: list[dict] = []
        self.pull_requests: list[dict] = []
        self.review_comment_replies: list[dict] = []
        self.reactions: list[dict] = []
        self.linked_pull_requests: list[dict] = []
        self.open_pull_requests: list[dict] = []
        self.get_repository_permission = AsyncMock(return_value="none")
        self.get_organization_membership_role = AsyncMock(return_value="")
        self.installations = [
            {"id": 10, "account": {"login": "octo", "type": "Organization"}}
        ]
        self.repositories = [
            {
                "id": 100,
                "full_name": "octo/example",
                "private": False,
                "default_branch": "main",
                "owner": {"login": "octo"},
            }
        ]

    async def get_installation_token(self, installation_id: int) -> str:
        return f"token-{installation_id}"

    async def get_repository_read_token(self, installation_id: int, repository_id: int) -> str:
        return f"read-token-{installation_id}-{repository_id}"

    async def list_installations(self):
        return self.installations

    async def list_installation_repositories(self, installation_id: int):
        return self.repositories

    async def create_issue_comment(self, **kwargs):
        self.comments.append(kwargs)
        return {"html_url": "https://github.com/octo/example/issues/1#comment"}

    async def create_pull_request(self, **kwargs):
        self.pull_requests.append(kwargs)
        return {"html_url": "https://github.com/octo/example/pull/2"}

    async def create_pull_request_review_comment_reply(self, **kwargs):
        self.review_comment_replies.append(kwargs)
        return {"html_url": "https://github.com/octo/example/pull/2#discussion_r123"}

    async def list_issue_comments(self, **kwargs):
        return []

    async def list_pull_requests_for_issue(self, **kwargs):
        return list(self.linked_pull_requests)

    async def iter_open_pull_request_pages(self, **kwargs):
        yield self.open_pull_requests

    async def get_pull_request(self, *, pull_request_number, **kwargs):
        pull_requests = [*self.open_pull_requests, review_comment_payload()["pull_request"]]
        return next(pr for pr in pull_requests if pr["number"] == pull_request_number)

    async def acknowledge_trigger(self, **kwargs):
        self.reactions.append(kwargs)


class FakeStore:
    def __init__(self, binding=None, first_seen: bool = True, claim_ok=True) -> None:
        self.binding = binding
        self.first_seen = first_seen
        self.claim_ok = claim_ok
        self.claims = []
        self.released_claims = []
        self.installations = []
        self.repositories = []

    async def mark_delivery_seen(self, *args, **kwargs) -> bool:
        return self.first_seen

    async def forget_delivery_marker(self, delivery_id):
        pass

    async def try_claim_issue_task(self, *args, **kwargs) -> bool:
        self.claims.append((args, kwargs))
        if isinstance(self.claim_ok, list):
            return self.claim_ok.pop(0)
        return self.claim_ok

    async def release_issue_task_claim(self, *args, **kwargs) -> None:
        self.released_claims.append(args)

    async def get_binding_by_repository_id(self, repository_id: int):
        return self.binding

    async def upsert_installation(self, installation):
        self.installations.append(installation)

    async def remove_unlisted_installations(self, installation_ids):
        pass

    async def disable_repositories(self, installation_id, **kwargs):
        pass

    async def upsert_repository(self, repository, **kwargs):
        self.repositories.append((repository, kwargs))
        return {"repository_id": repository["id"]}


class FakeWorkspace:
    def __init__(self, tmp_path: Path, has_changes: bool = True) -> None:
        self.tmp_path = tmp_path
        self.has_changes_value = has_changes
        self.prepared = []
        self.shared_checkouts = []
        self.commits = []
        self.pushes = []
        self.discarded_worktrees = []
        self.preserved = []

    async def ensure_shared_checkout(self, **kwargs):
        self.shared_checkouts.append(kwargs)
        return self.tmp_path

    async def prepare(self, **kwargs):
        self.prepared.append(kwargs)
        return PreparedWorkspace(
            path=self.tmp_path,
            branch=sanitize_branch_name(kwargs["branch"]),
            base_branch=kwargs["default_branch"],
            initial_commit=INITIAL_COMMIT,
        )

    async def prepare_existing_branch(self, **kwargs):
        self.prepared.append(kwargs)
        return PreparedWorkspace(
            path=self.tmp_path,
            branch=kwargs["branch"],
            base_branch=kwargs["base_branch"],
            initial_commit=INITIAL_COMMIT,
        )

    async def has_changes(self, path: Path, *, initial_commit: str = "") -> bool:
        return self.has_changes_value

    async def commit_all(self, **kwargs) -> None:
        self.commits.append(kwargs)

    async def push_branch(self, **kwargs) -> None:
        self.pushes.append(kwargs)

    async def discard_worktree(self, **kwargs) -> None:
        self.discarded_worktrees.append(kwargs)

    async def prune_orphaned_worktrees(self) -> int:
        return 0

    async def preserve_worktree_changes(self, **kwargs) -> None:
        self.preserved.append(kwargs)


class FakeTaskManager:
    def __init__(self) -> None:
        self.submissions = []

    async def submit(self, **kwargs) -> str:
        self.submissions.append(kwargs)
        return "task-1"


def binding(**overrides):
    data = {
        "enabled": True,
        "repository_id": 100,
        "installation_id": 10,
        "full_name": "octo/example",
        "default_branch": "main",
        "agent_name": "default",
        "trigger_label": "k41-agent",
        "mention_triggers_json": '["@k41-agent", "/k41"]',
        "notify_platform": None,
        "notify_external_id": None,
        "notify_channel_id": None,
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def issue_payload(**overrides):
    payload = {
        "action": "opened",
        "repository": {"id": 100, "full_name": "octo/example", "default_branch": "main"},
        "installation": {"id": 10},
        "sender": {"type": "User", "login": "octocat"},
        "issue": {
            "number": 7,
            "title": "Fix failing test",
            "body": "The test fails.",
            "html_url": "https://github.com/octo/example/issues/7",
            "labels": [{"name": "k41-agent"}],
            "user": {"login": "octocat"},
            "author_association": "MEMBER",
        },
    }
    payload.update(overrides)
    return payload


def issue_comment_payload(**overrides):
    payload = issue_payload(action="created")
    payload["comment"] = {"id": 77, "author_association": "MEMBER", "body": "@k41-agent please handle this"}
    payload.update(overrides)
    return payload


def review_comment_payload(**overrides):
    payload = {
        "action": "created",
        "repository": {"id": 100, "full_name": "octo/example", "default_branch": "main"},
        "installation": {"id": 10},
        "sender": {"type": "User", "login": "reviewer"},
        "pull_request": {
            "number": 2,
            "state": "open",
            "title": "Fix failing test",
            "html_url": "https://github.com/octo/example/pull/2",
            "head": {
                "ref": "k41/default/issue-7-delivery",
                "sha": "abc123",
                "repo": {"full_name": "octo/example"},
            },
            "base": {"ref": "main"},
        },
        "comment": {
            "id": 123,
            "author_association": "COLLABORATOR",
            "body": "@k41-agent Please handle the None case here.",
            "path": "agent/example.py",
            "line": 42,
            "diff_hunk": "@@ -39,7 +39,7 @@",
            "html_url": "https://github.com/octo/example/pull/2#discussion_r123",
        },
    }
    payload.update(overrides)
    return payload


def make_service(tmp_path: Path, store: FakeStore) -> GitHubAutomationService:
    service = GitHubAutomationService(
        client=FakeClient(),
        workspace_manager=FakeWorkspace(tmp_path),
    )
    service.store = store
    return service


def test_verify_webhook_signature_accepts_valid_signature() -> None:
    import hmac
    from hashlib import sha256

    body = b'{"ok": true}'
    secret = "secret"
    signature = "sha256=" + hmac.new(secret.encode(), body, sha256).hexdigest()

    assert verify_webhook_signature(secret=secret, body=body, signature_header=signature)
    assert not verify_webhook_signature(secret=secret, body=body, signature_header="sha256=bad")


def test_github_workspace_manager_uses_configured_github_workspace_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configured_root = tmp_path / "github-workspaces"

    class FakeConfig:
        def get_path(self, key: str, default: str = "") -> Path:
            assert key == "workspace.github.root"
            assert default == "~/.k41-agent/github-workspaces"
            return configured_root

    monkeypatch.setattr(
        "agent.modules.github.config.get_config_service",
        lambda: FakeConfig(),
    )

    manager = GitHubWorkspaceManager()

    assert manager.root == configured_root


@pytest.mark.asyncio
async def test_webhook_ignores_duplicate_delivery(tmp_path: Path) -> None:
    service = make_service(tmp_path, FakeStore(binding(), first_seen=False))

    result = await service.handle_webhook(
        event="issues",
        delivery_id="delivery-1",
        payload=issue_payload(),
    )

    assert result == {"status": "ignored", "reason": "duplicate_delivery"}


@pytest.mark.asyncio
async def test_issue_opened_and_labeled_pair_submits_single_task(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    store = FakeStore(binding())
    service = make_service(tmp_path, store)

    opened = await service.handle_webhook(
        event="issues",
        delivery_id="delivery-opened",
        payload=issue_payload(action="opened"),
    )
    labeled = await service.handle_webhook(
        event="issues",
        delivery_id="delivery-labeled",
        payload=issue_payload(action="labeled", label={"name": "k41-agent"}),
    )

    assert opened == {"status": "submitted", "task_id": "task-1"}
    assert labeled == {"status": "ignored", "reason": "duplicate_issue_task"}
    assert len(task_manager.submissions) == 1
    assert len(store.claims) == 1
    assert store.claims[0][0] == ("octo/example", 7)


@pytest.mark.asyncio
async def test_issue_trigger_ignored_when_issue_task_already_claimed(tmp_path: Path) -> None:
    service = make_service(tmp_path, FakeStore(binding(), claim_ok=False))

    result = await service.handle_webhook(
        event="issues",
        delivery_id="delivery-1",
        payload=issue_payload(),
    )

    assert result == {"status": "ignored", "reason": "duplicate_issue_task"}


@pytest.mark.asyncio
async def test_comment_trigger_claims_the_issue(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    store = FakeStore(binding())
    service = make_service(tmp_path, store)
    result = await service.handle_webhook(
        event="issue_comment",
        delivery_id="comment-1",
        payload=issue_comment_payload(),
    )

    assert result == {"status": "submitted", "task_id": "task-1"}
    assert [args for args, _ in store.claims] == [("octo/example", 7)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("threshold", "expected"),
    [
        (50000, None),
        (-1, None),
        (0, None),
        (101, None),
        ("invalid", None),
        (None, None),
        (1, 1),
        (75, 75),
        (100, 100),
    ],
)
async def test_repository_binding_reads_normalize_compact_threshold(
    github_store_db,
    threshold,
    expected,
) -> None:
    from agent.modules.github.models import GitHubRepositoryBinding
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db.session import get_async_session

    session = await get_async_session()
    async with session:
        session.add(
            GitHubRepositoryBinding(
                repository_id=100,
                installation_id=10,
                full_name="octo/example",
                context_compact_threshold=threshold,
            )
        )
        await session.commit()

    store = GitHubRepositoryStore()
    listed = await store.list_bindings()
    by_name = await store.get_binding_by_full_name("octo/example")
    by_id = await store.get_serialized_binding_by_repository_id(100)

    assert listed[0]["context_compact_threshold"] == expected
    assert by_name["context_compact_threshold"] == expected
    assert by_id["context_compact_threshold"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("threshold", [-1, 0, 101, 50000, True, False, 75.5, "75"])
async def test_repository_binding_writes_reject_invalid_compact_threshold(
    github_store_db,
    threshold,
) -> None:
    from agent.modules.github.models import GitHubRepositoryBinding
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db.session import get_async_session

    session = await get_async_session()
    async with session:
        session.add(
            GitHubRepositoryBinding(
                repository_id=100,
                installation_id=10,
                full_name="octo/example",
                context_compact_threshold=75,
            )
        )
        await session.commit()

    store = GitHubRepositoryStore()
    with pytest.raises(ValueError, match="integer between 1 and 100"):
        await store.update_binding(
            100,
            enabled=True,
            agent_name="default",
            trigger_label="k41-agent",
            mention_triggers=["@k41-agent"],
            context_compact_threshold=threshold,
        )

    persisted = await store.get_serialized_binding_by_repository_id(100)
    assert persisted["context_compact_threshold"] == 75
    assert persisted["enabled"] is False


@pytest.mark.asyncio
async def test_try_claim_issue_task_dedupes_within_ttl(github_store_db) -> None:
    from agent.modules.github.repository import GitHubRepositoryStore

    store = GitHubRepositoryStore()

    first = await store.try_claim_issue_task(
        "octo/example", 7, delivery_id="d1", action="opened", ttl_seconds=600
    )
    second = await store.try_claim_issue_task(
        "octo/example", 7, delivery_id="d2", action="labeled", ttl_seconds=600
    )
    other_issue = await store.try_claim_issue_task(
        "octo/example", 8, delivery_id="d3", action="opened", ttl_seconds=600
    )

    assert first is True
    assert second is False
    assert other_issue is True


@pytest.mark.asyncio
async def test_try_claim_issue_task_allows_takeover_after_expiry(github_store_db) -> None:
    from agent.modules.github.repository import GitHubRepositoryStore

    store = GitHubRepositoryStore()

    first = await store.try_claim_issue_task(
        "octo/example", 7, delivery_id="d1", action="opened", ttl_seconds=600
    )
    expired = await store.try_claim_issue_task(
        "octo/example", 7, delivery_id="d2", action="labeled", ttl_seconds=0
    )

    assert first is True
    assert expired is True
    await store.release_issue_task_claim("octo/example", 7, delivery_id="d1")
    assert not await store.try_claim_issue_task(
        "octo/example", 7, delivery_id="d3", action="created", ttl_seconds=600,
    )
    await store.release_issue_task_claim("octo/example", 7, delivery_id="d2")
    assert await store.try_claim_issue_task(
        "octo/example", 7, delivery_id="d3", action="created", ttl_seconds=600,
    )


@pytest.mark.asyncio
async def test_issue_label_trigger_submits_agent_task(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    service = make_service(tmp_path, FakeStore(binding()))

    result = await service.handle_webhook(
        event="issues",
        delivery_id="abcdef123456",
        payload=issue_payload(),
    )

    assert result == {"status": "submitted", "task_id": "task-1"}
    submission = task_manager.submissions[0]
    assert submission["agent_name"] == "default"
    assert submission["workspace"].locator == str(tmp_path)
    assert submission["workspace"].label == "octo/example"
    assert submission["workspace"].metadata["source"] == "github"
    assert submission["workspace"].metadata["repository_full_name"] == "octo/example"
    assert submission["workspace"].metadata["branch"] == "k41/default/issue-7-abcdef12"
    assert submission["workspace"].metadata["initial_commit"] == INITIAL_COMMIT
    assert service.workspace_manager.prepared[0]["token"] == "read-token-10-100"
    assert service.client.reactions[0]["target"] == "issues/7"
    assert submission["github_webhook_repository_id"] == 100
    assert "`gh pr view`" in submission["request"]
    assert "Fix failing test" in submission["request"]

    stopped = AsyncMock()
    monkeypatch.setattr("agent.modules.tools.clear_conversation_storage", stopped)
    service.workspace_manager.reset_for_retry = AsyncMock()
    task = BackgroundTask(thread_id="bg:dashboard:task-1", workspace=submission["workspace"])
    await submission["retry_hook"](task)
    stopped.assert_awaited_once_with(task.thread_id)
    service.workspace_manager.reset_for_retry.assert_awaited_once_with(path=tmp_path, initial_commit=INITIAL_COMMIT)


@pytest.mark.asyncio
async def test_issue_task_cleanup_hook_discards_worktree(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    service = make_service(tmp_path, FakeStore(binding()))

    result = await service.handle_webhook(
        event="issues",
        delivery_id="abcdef123456",
        payload=issue_payload(),
    )

    assert result == {"status": "submitted", "task_id": "task-1"}
    cleanup_hook = task_manager.submissions[0]["cleanup_hook"]
    assert cleanup_hook is not None

    await cleanup_hook(BackgroundTask(status=TaskStatus.FAILED, error="Internal workspace path"))

    assert service.workspace_manager.discarded_worktrees == [
        {"full_name": "octo/example", "path": Path(str(tmp_path))}
    ]
    assert service.store.released_claims == [("octo/example", 7)]
    assert "could not finish" in service.client.comments[0]["body"]
    assert "Internal workspace path" not in service.client.comments[0]["body"]


@pytest.mark.asyncio
async def test_issue_label_scope_can_disable_repository_automation(tmp_path: Path) -> None:
    service = make_service(tmp_path, FakeStore(binding(issue_label_enabled=False)))

    result = await service.handle_webhook(
        event="issues",
        delivery_id="delivery-1",
        payload=issue_payload(),
    )

    assert result == {"status": "ignored", "reason": "issue_label_disabled"}


@pytest.mark.asyncio
async def test_comment_mention_trigger_submits_agent_task(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    service = make_service(tmp_path, FakeStore(binding()))
    result = await service.handle_webhook(
        event="issue_comment",
        delivery_id="comment-1",
        payload=issue_comment_payload(),
    )

    assert result == {"status": "submitted", "task_id": "task-1"}
    assert service.client.reactions[0]["target"] == "issues/comments/77"


@pytest.mark.asyncio
async def test_issue_comment_waits_for_active_task_and_reuses_open_pull_request(tmp_path, monkeypatch):
    task_manager = FakeTaskManager()
    monkeypatch.setattr("agent.modules.github.service.get_background_task_manager", lambda: task_manager)
    store = FakeStore(binding())
    service = make_service(tmp_path, store)
    await service.handle_webhook(event="issues", delivery_id="initial", payload=issue_payload())
    queued = asyncio.create_task(service.handle_webhook(
        event="issue_comment", delivery_id="follow-up", payload=issue_comment_payload(),
    ))
    await asyncio.sleep(0)
    assert len(service.workspace_manager.prepared) == 1
    assert not queued.done()

    service.client.open_pull_requests = [review_comment_payload()["pull_request"]]
    await task_manager.submissions[0]["cleanup_hook"](BackgroundTask())
    assert (await asyncio.wait_for(queued, timeout=1))["status"] == "submitted"
    assert service.workspace_manager.prepared[1]["branch"] == "k41/default/issue-7-delivery"
    assert [args for args, _ in store.claims] == [("octo/example", 7), ("octo/example", 7), ("octo/example", 2)]
    await task_manager.submissions[1]["completion_hook"](BackgroundTask(result="Updated"))
    assert not service.client.pull_requests
    assert service.client.comments[0]["issue_number"] == 7
    assert "https://github.com/octo/example/pull/2" in service.client.comments[0]["body"]
    await task_manager.submissions[1]["cleanup_hook"](BackgroundTask())


@pytest.mark.asyncio
@pytest.mark.parametrize("event, make_payload", [
    ("issue_comment", issue_comment_payload), ("pull_request_review_comment", review_comment_payload),
])
async def test_webhook_rejects_untrusted_comment_authors(tmp_path, event, make_payload):
    service = make_service(tmp_path, FakeStore(binding()))
    payload = make_payload()
    payload["comment"]["author_association"] = "NONE"

    result = await service.handle_webhook(event=event, delivery_id="unauthorized", payload=payload)

    assert result == {"status": "ignored", "reason": "unauthorized_sender"}
    assert not service.workspace_manager.prepared
    assert not service.client.reactions


@pytest.mark.asyncio
async def test_label_trigger_checks_labeling_sender_instead_of_issue_author(tmp_path, monkeypatch):
    task_manager = FakeTaskManager()
    monkeypatch.setattr("agent.modules.github.service.get_background_task_manager", lambda: task_manager)
    service = make_service(tmp_path, FakeStore(binding()))
    payload = issue_payload(
        action="labeled", label={"name": "k41-agent"}, sender={"type": "User", "login": "maintainer"},
    )
    payload["issue"]["author_association"] = "NONE"
    service.client.get_repository_permission.return_value = "write"

    result = await service.handle_webhook(event="issues", delivery_id="authorized", payload=payload)

    assert result["status"] == "submitted"
    service.client.get_repository_permission.assert_awaited_once_with(
        installation_id=10, full_name="octo/example", username="maintainer",
    )


@pytest.mark.asyncio
async def test_comment_scope_can_disable_repository_automation(tmp_path: Path) -> None:
    service = make_service(tmp_path, FakeStore(binding(issue_comment_enabled=False)))

    result = await service.handle_webhook(
        event="issue_comment",
        delivery_id="comment-1",
        payload=issue_comment_payload(),
    )

    assert result == {"status": "ignored", "reason": "issue_comment_disabled"}


@pytest.mark.asyncio
async def test_review_comment_submits_agent_task_on_pr_branch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    store = FakeStore(binding())
    service = make_service(tmp_path, store)
    workspace = service.workspace_manager

    result = await service.handle_webhook(
        event="pull_request_review_comment",
        delivery_id="review-1",
        payload=review_comment_payload(),
    )

    assert result == {"status": "submitted", "task_id": "task-1"}
    assert workspace.prepared[0]["branch"] == "k41/default/issue-7-delivery"
    assert workspace.prepared[0]["base_branch"] == "main"
    submission = task_manager.submissions[0]
    assert submission["workspace"].locator == str(tmp_path)
    assert submission["workspace"].label == "octo/example"
    assert submission["workspace"].metadata["repository_full_name"] == "octo/example"
    assert submission["workspace"].metadata["branch"] == "k41/default/issue-7-delivery"
    assert submission["github_webhook_repository_id"] == 100
    assert "`gh pr diff`" in submission["request"]
    assert "Review comment:" in submission["request"]
    assert "Please handle the None case here." in submission["request"]
    assert "agent/example.py" in submission["request"]
    task = BackgroundTask(result="Done")
    await submission["completion_hook"](task)
    assert service.client.review_comment_replies[0]["comment_id"] == 123
    assert service.client.review_comment_replies[0]["pull_request_number"] == 2
    assert service.workspace_manager.pushes[0]["expected_head"] == INITIAL_COMMIT
    assert service.client.reactions[0]["target"] == "pulls/comments/123"


@pytest.mark.asyncio
async def test_review_comments_on_same_pr_run_in_order_and_reply_to_thread(tmp_path, monkeypatch):
    task_manager = FakeTaskManager()
    monkeypatch.setattr("agent.modules.github.service.get_background_task_manager", lambda: task_manager)
    service = make_service(tmp_path, FakeStore(binding()))
    event = "pull_request_review_comment"
    await service.handle_webhook(event=event, delivery_id="first", payload=review_comment_payload())
    follow_up = review_comment_payload()
    follow_up["comment"].update(id=456, in_reply_to_id="123", body="@k41-agent Also cover the empty input.")
    queued = asyncio.create_task(service.handle_webhook(event=event, delivery_id="second", payload=follow_up))
    await asyncio.sleep(0)
    assert not queued.done()
    assert len(service.workspace_manager.prepared) == 1

    await task_manager.submissions[0]["cleanup_hook"](BackgroundTask())
    assert (await asyncio.wait_for(queued, timeout=1))["status"] == "submitted"
    await task_manager.submissions[1]["completion_hook"](BackgroundTask(result="Done"))

    assert "Also cover the empty input." in task_manager.submissions[1]["request"]
    assert service.client.review_comment_replies[0]["comment_id"] == 123
    assert service.client.reactions[1]["target"] == "pulls/comments/456"
    await task_manager.submissions[1]["cleanup_hook"](BackgroundTask())


@pytest.mark.asyncio
async def test_review_comment_scope_can_disable_repository_automation(tmp_path: Path) -> None:
    service = make_service(tmp_path, FakeStore(binding(pr_review_comment_enabled=False)))

    result = await service.handle_webhook(
        event="pull_request_review_comment",
        delivery_id="review-1",
        payload=review_comment_payload(),
    )

    assert result == {"status": "ignored", "reason": "pr_review_comment_disabled"}


@pytest.mark.asyncio
async def test_review_comment_ignores_fork_pull_request(tmp_path: Path) -> None:
    service = make_service(tmp_path, FakeStore(binding()))
    payload = review_comment_payload(
        pull_request={
            "number": 2,
            "state": "open",
            "title": "Fix failing test",
            "html_url": "https://github.com/octo/example/pull/2",
            "head": {
                "ref": "contrib-fix",
                "sha": "abc123",
                "repo": {"full_name": "contrib/example"},
            },
            "base": {"ref": "main"},
        },
    )

    result = await service.handle_webhook(
        event="pull_request_review_comment",
        delivery_id="review-1",
        payload=payload,
    )

    assert result == {"status": "ignored", "reason": "fork_pull_request"}


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["Looks good", "/k410", "https://example.test/k41", "@k41-agent-extra"])
async def test_review_comments_require_a_standalone_trigger(tmp_path, body):
    service = make_service(tmp_path, FakeStore(binding()))
    payload = review_comment_payload()
    payload["comment"]["body"] = body

    result = await service.handle_webhook(event="pull_request_review_comment", delivery_id="review", payload=payload)

    assert result == {"status": "ignored", "reason": "review_comment_not_triggered"}
    assert not service.workspace_manager.prepared


@pytest.mark.asyncio
async def test_review_comment_checks_live_pr_state_under_claim(tmp_path):
    store = FakeStore(binding())
    service = make_service(tmp_path, store)
    payload = review_comment_payload()

    async def live_pr(**kwargs):
        assert store.claims
        return dict(payload["pull_request"], state="closed")

    service.client.get_pull_request = live_pr
    result = await service.handle_webhook(event="pull_request_review_comment", delivery_id="review", payload=payload)

    assert result == {"status": "ignored", "reason": "pull_request_closed"}
    assert store.released_claims == [("octo/example", 2)]
    assert not service.workspace_manager.prepared


@pytest.mark.asyncio
async def test_pr_conversation_mention_updates_the_existing_branch(tmp_path, monkeypatch):
    manager = FakeTaskManager()
    monkeypatch.setattr("agent.modules.github.service.get_background_task_manager", lambda: manager)
    service = make_service(tmp_path, FakeStore(binding()))
    payload = issue_comment_payload()
    payload["issue"].update(number=2, pull_request={"url": "https://api.github.com/repos/octo/example/pulls/2"})

    result = await service.handle_webhook(event="issue_comment", delivery_id="conversation", payload=payload)

    assert result["status"] == "submitted"
    assert service.workspace_manager.prepared[0]["branch"] == "k41/default/issue-7-delivery"
    submission = manager.submissions[0]
    assert "Pull request: #2" in submission["request"]
    await submission["completion_hook"](BackgroundTask(result="Done"))
    assert service.client.comments[0]["issue_number"] == 2
    assert not service.client.pull_requests
    await submission["cleanup_hook"](BackgroundTask())


@pytest.mark.asyncio
@pytest.mark.parametrize("role, allowed", [("member", True), ("", False)])
async def test_org_member_labeling_another_users_issue_requires_membership(tmp_path, role, allowed):
    service = make_service(tmp_path, FakeStore(binding(allowed_author_associations_json='["OWNER", "MEMBER"]')))
    payload = issue_payload(sender={"login": "reviewer"})
    payload["repository"]["owner"] = {"type": "Organization", "login": "octo"}
    service.client.get_repository_permission.return_value = "write"
    service.client.get_organization_membership_role.return_value = role

    assert await service._is_trigger_authorized("issues", payload, service.store.binding) is allowed


@pytest.mark.asyncio
async def test_closed_issue_label_does_not_submit_a_task(tmp_path):
    service = make_service(tmp_path, FakeStore(binding()))
    payload = issue_payload(action="labeled", label={"name": "k41-agent"})
    payload["issue"]["state"] = "closed"

    result = await service.handle_webhook(event="issues", delivery_id="closed", payload=payload)

    assert result["reason"] == "issue_not_triggered"
    assert not service.workspace_manager.prepared


@pytest.mark.asyncio
async def test_persisted_delivery_survives_restart_and_stale_claim(github_store_db, tmp_path):
    from agent.modules.github.models import GitHubRepositoryBinding
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db.session import get_async_session

    session = await get_async_session()
    async with session:
        session.add(GitHubRepositoryBinding(
            repository_id=100, installation_id=10, full_name="octo/example", enabled=True,
        ))
        await session.commit()

    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    delivery = dict(event="issue_comment", delivery_id="queued", payload=issue_comment_payload())
    await service.webhook_queue.enqueue(**delivery)
    await service.webhook_queue.enqueue(**delivery)
    assert await store.claim_delivery("queued", "old", lease_seconds=-1)
    assert await store.try_claim_issue_task("octo/example", 7, delivery_id="old", action="opened", ttl_seconds=7200)

    class CapturingManager(FakeTaskManager):
        async def submit(self, **kwargs):
            await super().submit(**kwargs)
            submitted.set()
            return "task-1"

    submitted = asyncio.Event()
    manager = CapturingManager()
    restarted = make_service(tmp_path, store)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(restarted, "webhook_enabled", AsyncMock(return_value=True))
        patch.setattr("agent.modules.github.service.get_background_task_manager", lambda: manager)
        await restarted.webhook_queue.start()
        try:
            await asyncio.wait_for(submitted.wait(), timeout=3)
            assert [task["github_delivery_id"] for task in manager.submissions] == ["queued"]
            await manager.submissions[0]["cleanup_hook"](BackgroundTask())
        finally:
            await restarted.webhook_queue.shutdown()


@pytest.mark.asyncio
async def test_task_submission_consumes_delivery_in_the_same_transaction(github_store_db, tmp_path):
    from agent.modules.agent_runtime.repository import BackgroundTaskRepository
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.modules.workspaces import workspace_ref_from_local_path

    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    await service.webhook_queue.enqueue(event="issues", delivery_id="queued", payload=issue_payload())
    assert await store.claim_delivery("queued", "worker", lease_seconds=60)
    repository = BackgroundTaskRepository()
    fields = dict(
        request="Review task", agent_name="default", working_dir=None, notify_platform="", notify_external_id="",
        notify_channel_id="", status="pending", result="", error="", created_at=1, started_at=None, completed_at=None,
        github_delivery_id="queued", github_delivery_token="worker",
        workspace=workspace_ref_from_local_path(str(tmp_path), metadata={"workspace_kind": "github_task"}),
    )

    await repository.upsert(task_id="first", thread_id="first", **fields)
    assert await store.ready_deliveries(limit=4, active=set()) == []
    with pytest.raises(RuntimeError, match="no longer pending"):
        await repository.upsert(task_id="retry", thread_id="retry", **fields)
    assert [task["task_id"] for task in await repository.list()] == ["first"]


@pytest.mark.asyncio
async def test_delivery_can_be_redelivered_after_a_repository_was_disabled(github_store_db, tmp_path, monkeypatch):
    from agent.modules.github.repository import GitHubRepositoryStore

    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    monkeypatch.setattr(service, "webhook_enabled", AsyncMock(return_value=True))
    delivery = dict(event="issues", delivery_id="queued", payload=issue_payload())
    await service.webhook_queue.enqueue(**delivery)
    await service.webhook_queue._process("queued", "worker")

    await service.webhook_queue.enqueue(**delivery)
    assert [item.delivery_id for item in await store.ready_deliveries(limit=4, active=set())] == ["queued"]


@pytest.mark.asyncio
async def test_two_workers_cannot_consume_the_same_delivery(github_store_db, tmp_path, monkeypatch):
    from agent.modules.agent_runtime.background_tasks import BackgroundTaskManager
    from agent.modules.agent_runtime.repository import BackgroundTaskRepository
    from agent.modules.github.models import GitHubRepositoryBinding
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db import get_async_session

    async with await get_async_session() as session:
        session.add(GitHubRepositoryBinding(
            repository_id=100, installation_id=10, full_name="octo/example", enabled=True,
        ))
        await session.commit()
    store = GitHubRepositoryStore()
    first, second = (make_service(tmp_path, store) for _ in range(2))
    for service in (first, second):
        monkeypatch.setattr(service, "webhook_enabled", AsyncMock(return_value=True))
    await first.webhook_queue.enqueue(event="issues", delivery_id="shared", payload=issue_payload())

    manager = BackgroundTaskManager()
    submitted = asyncio.Event()
    release = asyncio.Event()
    task = BackgroundTask()

    async def submit(**kwargs):
        submitted.set()
        await release.wait()
        await manager._persist_task(
            task, github_delivery_id=kwargs["github_delivery_id"],
            github_delivery_token=kwargs["github_delivery_token"],
        )
        return task.task_id

    submit_task = AsyncMock(side_effect=submit)
    monkeypatch.setattr(
        "agent.modules.github.service.get_background_task_manager", lambda: SimpleNamespace(submit=submit_task),
    )
    processing = asyncio.create_task(first.webhook_queue._process("shared", "first"))
    try:
        await asyncio.wait_for(submitted.wait(), timeout=5)
        await second.webhook_queue._process("shared", "second")
    finally:
        release.set()
        await processing

    submit_task.assert_awaited_once()
    assert [record["task_id"] for record in await BackgroundTaskRepository().list()] == [task.task_id]
    assert await store.ready_deliveries(limit=4, active=set()) == []
    await submit_task.call_args.kwargs["cleanup_hook"](task)


@pytest.mark.asyncio
async def test_interrupted_webhook_task_can_be_retried_after_its_lease_expires(github_store_db, tmp_path, monkeypatch):
    from datetime import timedelta, timezone

    from agent.bootstrap.container import get_active_container
    from agent.modules.agent_runtime.background_tasks import BackgroundTaskManager
    from agent.modules.agent_runtime.repository import BackgroundTaskRepository
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db.base import utcnow

    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    await service.webhook_queue.enqueue(event="issues", delivery_id="original", payload=issue_payload())
    assert await store.claim_delivery("original", "lost", lease_seconds=60)
    assert await store.try_claim_issue_task("octo/example", 7, delivery_id="lost", action="opened", ttl_seconds=7200)
    task = BackgroundTask(status=TaskStatus.RUNNING, github_webhook_repository_id=100)
    task.thread_id = "task_dashboard_interrupted"
    manager = get_active_container().task_manager
    await manager._persist_task(task, github_delivery_id="original", github_delivery_token="lost")
    assert await store.mark_delivery_publishing("original", "lost")

    assert await store.owned_delivery_task_ids([task.task_id]) == {task.task_id}
    await manager.restore_from_persistence()
    assert manager.get(task.task_id)["status"] == "running"
    record, = await BackgroundTaskRepository().list()
    assert record["status"] == "running"
    assert await store.list_failed_deliveries(limit=50) == []

    future = utcnow() + timedelta(seconds=61)
    monkeypatch.setattr("agent.modules.github.repository.utcnow", lambda: future)
    assert await store.owned_delivery_task_ids([task.task_id]) == set()
    recovered = await store.recover_expired_deliveries()
    assert len(recovered) == 1
    manager.mark_recovered_failure(
        recovered[0]["task_id"], error=recovered[0]["error"], completed_at=recovered[0]["completed_at"],
    )
    assert manager.get(task.task_id)["status"] == "failed"
    record, = await BackgroundTaskRepository().list()
    assert record["status"] == "failed"
    failed, = await store.list_failed_deliveries(limit=50)
    assert failed["task_id"] == task.task_id
    assert failed["failed_at"].tzinfo == timezone.utc
    assert failed["publishing"] is True
    assert "interrupted" in failed["last_error"]
    assert not await store.mark_delivery_publishing("original", "lost")
    assert await store.try_claim_issue_task("octo/example", 7, delivery_id="other", action="opened", ttl_seconds=7200)

    retried = await asyncio.gather(*(service.webhook_queue.retry_failed("original") for _ in range(2)))
    assert sorted(retried) == [False, True]
    pending, = await store.ready_deliveries(limit=4, active=set())
    assert pending.delivery_id == "original"
    assert pending.task_id is None
    assert pending.attempts == 0


@pytest.mark.asyncio
async def test_expired_webhook_task_restored_on_restart_is_still_retryable(github_store_db, tmp_path, monkeypatch):
    from datetime import timedelta

    from agent.modules.agent_runtime.background_tasks import BackgroundTaskManager
    from agent.modules.agent_runtime.repository import BackgroundTaskRepository
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db.base import utcnow

    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    await service.webhook_queue.enqueue(event="issues", delivery_id="stale-restart", payload=issue_payload())
    assert await store.claim_delivery("stale-restart", "lost", lease_seconds=60)
    task = BackgroundTask(status=TaskStatus.RUNNING, github_webhook_repository_id=100)
    task.thread_id = "task_dashboard_stale_restart"
    await BackgroundTaskManager()._persist_task(task, github_delivery_id="stale-restart", github_delivery_token="lost")

    future = utcnow() + timedelta(seconds=61)
    monkeypatch.setattr("agent.modules.github.repository.utcnow", lambda: future)
    await BackgroundTaskManager().restore_from_persistence()
    record, = await BackgroundTaskRepository().list()
    assert record["status"] == "failed"
    assert record["error"] == "Interrupted by server restart"

    await store.recover_expired_deliveries()
    failed, = await store.list_failed_deliveries(limit=50)
    assert failed["delivery_id"] == "stale-restart"
    assert failed["task_id"] == task.task_id
    assert failed["last_error"] == "Interrupted by server restart"
    assert await service.webhook_queue.retry_failed("stale-restart") is True
    pending, = await store.ready_deliveries(limit=4, active=set())
    assert pending.delivery_id == "stale-restart"
    assert pending.task_id is None


@pytest.mark.asyncio
async def test_switching_off_automation_during_setup_preserves_the_queued_delivery(github_store_db, tmp_path, monkeypatch):
    from agent.modules.github.models import GitHubRepositoryBinding
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db import get_async_session

    async with await get_async_session() as session:
        session.add(GitHubRepositoryBinding(
            repository_id=100, installation_id=10, full_name="octo/example", enabled=True,
        ))
        await session.commit()
    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    enabled = AsyncMock(side_effect=[True, False])
    monkeypatch.setattr(service, "webhook_enabled", enabled)
    submit = AsyncMock()
    monkeypatch.setattr(
        "agent.modules.github.service.get_background_task_manager", lambda: SimpleNamespace(submit=submit),
    )
    monkeypatch.setattr("agent.modules.github.webhook_queue.DELIVERY_POLL_SECONDS", 0)
    await service.webhook_queue.enqueue(event="issues", delivery_id="paused", payload=issue_payload())

    await service.webhook_queue._process("paused", "worker")
    submit.assert_not_awaited()
    assert service.workspace_manager.discarded_worktrees
    pending, = await store.ready_deliveries(limit=4, active=set())
    assert pending.delivery_id == "paused"


@pytest.mark.asyncio
async def test_disabled_webhook_cannot_push_task_result(tmp_path, monkeypatch):
    service = make_service(tmp_path, FakeStore(binding()))
    monkeypatch.setattr(service, "webhook_enabled", AsyncMock(return_value=False))
    context = GitHubTaskContext(
        installation_id=10, repository_full_name="octo/example", issue_number=7, issue_title="Task",
        issue_url="", branch="k41/default/issue-7-example", base_branch="main", workspace_path=tmp_path,
        webhook_repository_id=100, webhook_delivery_id="delivery", webhook_lease_token="worker",
    )

    with pytest.raises(BackgroundTaskCompletionError, match="disabled before publication"):
        await service.publish_task_result(BackgroundTask(result="Done"), context)
    assert not service.workspace_manager.pushes
    assert not service.client.pull_requests
    assert not service.client.comments


@pytest.mark.asyncio
async def test_lost_lease_skips_failure_status_comment_during_cleanup(github_store_db, tmp_path, monkeypatch):
    from datetime import timedelta

    from agent.modules.agent_runtime.background_tasks import BackgroundTaskManager
    from agent.modules.github.models import GitHubRepositoryBinding
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db import get_async_session
    from agent.shared.infrastructure.db.base import utcnow

    async with await get_async_session() as session:
        session.add(GitHubRepositoryBinding(
            repository_id=100, installation_id=10, full_name="octo/example", enabled=True,
        ))
        await session.commit()

    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    monkeypatch.setattr(service, "webhook_enabled", AsyncMock(return_value=True))
    submit_task = AsyncMock(return_value="task-lost")
    monkeypatch.setattr(
        "agent.modules.github.service.get_background_task_manager", lambda: SimpleNamespace(submit=submit_task),
    )
    await service.webhook_queue.enqueue(event="issues", delivery_id="lost-cleanup", payload=issue_payload())
    await service.webhook_queue._process("lost-cleanup", "stale-token")

    task = BackgroundTask(task_id="task-lost", status=TaskStatus.FAILED)
    await BackgroundTaskManager()._persist_task(task, github_delivery_id="lost-cleanup", github_delivery_token="stale-token")
    future = utcnow() + timedelta(seconds=61)
    monkeypatch.setattr("agent.modules.github.repository.utcnow", lambda: future)
    await store.recover_expired_deliveries()

    await submit_task.call_args.kwargs["cleanup_hook"](task)
    assert not service.client.comments


@pytest.mark.asyncio
async def test_resolve_task_cli_token_uses_fresh_enabled_and_get_fresh_handles_bad_json(tmp_path, monkeypatch):
    from sqlalchemy import update

    from agent.shared.config.database_source import DatabaseConfigSource
    from agent.shared.infrastructure.db.runtime_settings import RuntimeSetting

    db_path = tmp_path / "fresh_config.sqlite"
    source = DatabaseConfigSource(f"sqlite:///{db_path.resolve().as_posix()}")
    try:
        from agent.shared.infrastructure.db.base import Base

        Base.metadata.create_all(source._engine)
        source.update_setting("channels.github.enabled", True)
        assert source.get_fresh("channels.github.enabled") is True
        with source._session_maker.begin() as session:
            session.execute(
                update(RuntimeSetting)
                .where(RuntimeSetting.key == "channels.github.enabled")
                .values(value_json="{bad-json")
            )
        assert source.get_fresh("channels.github.enabled") is None
    finally:
        source.close()

    service = make_service(tmp_path, FakeStore(binding()))
    monkeypatch.setattr(service, "webhook_enabled", AsyncMock(return_value=False))
    with pytest.raises(ValueError, match="unavailable"):
        await service.resolve_task_cli_token(100, webhook=True)


@pytest.mark.asyncio
async def test_permission_lookup_error_retries_then_keeps_the_failed_delivery(github_store_db, tmp_path, monkeypatch):
    import httpx

    from agent.modules.github.models import GitHubRepositoryBinding
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db import get_async_session

    async with await get_async_session() as session:
        session.add(GitHubRepositoryBinding(
            repository_id=100, installation_id=10, full_name="octo/example", enabled=True,
            allowed_author_associations_json='["MEMBER"]',
        ))
        await session.commit()
    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    monkeypatch.setattr(service, "webhook_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr("agent.modules.github.webhook_queue.DELIVERY_RETRY_DELAYS", (0, 0))
    request = httpx.Request("GET", "https://api.github.com/example")
    service.client.get_repository_permission.return_value = "write"
    service.client.get_organization_membership_role.side_effect = httpx.HTTPStatusError(
        "Forbidden", request=request, response=httpx.Response(403, request=request),
    )
    payload = issue_payload(action="labeled", label={"name": "k41-agent"}, sender={"login": "reviewer"})
    payload["repository"]["owner"] = {"type": "Organization", "login": "octo"}
    await service.webhook_queue.enqueue(event="issues", delivery_id="authorization", payload=payload)

    for index in range(3):
        await service.webhook_queue._process("authorization", f"attempt-{index}")

    assert service.client.get_organization_membership_role.await_count == 3
    assert await store.ready_deliveries(limit=4, active=set()) == []
    failed, = await store.list_failed_deliveries(limit=50)
    assert failed["attempts"] == 3
    assert "Members: read" in failed["last_error"]
    assert "payload_json" not in failed


@pytest.mark.asyncio
async def test_delivery_waits_for_linked_pr_claim_without_blocking_other_issues(github_store_db, tmp_path):
    from datetime import timedelta

    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db.base import utcnow

    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    for delivery_id in ("waiting", "follow-up"):
        await service.webhook_queue.enqueue(event="issue_comment", delivery_id=delivery_id, payload=issue_comment_payload())
    other = issue_comment_payload()
    other["issue"]["number"] = 8
    await service.webhook_queue.enqueue(event="issue_comment", delivery_id="other", payload=other)
    await store.try_claim_issue_task("octo/example", 2, delivery_id="claim", action="created", ttl_seconds=7200)
    assert await store.claim_delivery("waiting", "worker", lease_seconds=60)
    await store.defer_delivery("waiting", "worker", seconds=0, blocked_by=("octo/example", 2))

    options = dict(limit=4, active=set(), claim_cutoff=utcnow() - timedelta(hours=2))
    assert [item.delivery_id for item in await store.ready_deliveries(**options)] == ["other"]
    await store.release_issue_task_claim("octo/example", 2, delivery_id="claim")
    assert [item.delivery_id for item in await store.ready_deliveries(**options)] == ["waiting", "other"]


@pytest.mark.asyncio
async def test_removed_repository_and_installation_disable_only_matching_bindings(github_store_db, tmp_path):
    from agent.modules.github.models import GitHubInstallation, GitHubRepositoryBinding
    from agent.modules.github.repository import GitHubRepositoryStore
    from agent.shared.infrastructure.db.session import get_async_session
    from sqlalchemy import select

    session = await get_async_session()
    async with session:
        session.add(GitHubInstallation(installation_id=10, account_login="octo"))
        for repo_id, installation_id in [(100, 10), (101, 10), (102, 11)]:
            session.add(GitHubRepositoryBinding(
                repository_id=repo_id, installation_id=installation_id, full_name=f"octo/repo-{repo_id}", enabled=True,
            ))
        await session.commit()

    store = GitHubRepositoryStore()
    service = make_service(tmp_path, store)
    await service.handle_webhook(event="installation_repositories", delivery_id="remove", payload={
        "action": "removed", "installation": {"id": 10}, "repositories_removed": [{"id": 100}, {"id": 102}],
    })
    assert not (await store.get_binding_by_repository_id(100)).enabled
    assert (await store.get_binding_by_repository_id(101)).enabled
    await service.handle_webhook(event="installation", delivery_id="delete", payload={
        "action": "deleted", "installation": {"id": 10},
    })
    assert not (await store.get_binding_by_repository_id(101)).enabled
    assert (await store.get_binding_by_repository_id(102)).enabled
    session = await get_async_session()
    async with session:
        assert await session.scalar(select(GitHubInstallation)) is None


@pytest.mark.asyncio
async def test_repository_optimization_settings_flow_to_background_task(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    optimized_binding = binding(
        repository_instructions="Always run uv tests.",
        provider_name="main-provider",
        model_name="fast-model",
        context_compact_threshold=75,
        tool_policy_mode="custom",
        allowed_tools_json='["read", "write"]',
        allowed_skills_json='["repo-skill"]',
        branch_prefix="repo-bot",
    )
    service = make_service(tmp_path, FakeStore(optimized_binding))

    result = await service.handle_webhook(
        event="issues",
        delivery_id="abcdef123456",
        payload=issue_payload(),
    )

    assert result == {"status": "submitted", "task_id": "task-1"}
    submission = task_manager.submissions[0]
    assert "Always run uv tests." in submission["request"]
    assert submission["provider"] == "main-provider"
    assert submission["model"] == "fast-model"
    assert submission["context_compact_threshold"] == 75
    assert submission["allowed_tool_names"] == ["read", "write"]
    assert submission["allowed_skill_names"] == ["repo-skill"]
    assert submission["workspace"].metadata["branch"] == "repo-bot/default/issue-7-abcdef12"


@pytest.mark.asyncio
async def test_sync_installations_upserts_repositories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore()
    service = make_service(tmp_path, store)
    monkeypatch.setattr(
        "agent.modules.github.service.get_github_settings",
        lambda **kwargs: SimpleNamespace(
            is_configured=True,
            default_agent="default",
            trigger_label="k41-agent",
            mention_triggers=("@k41-agent", "/k41"),
        ),
    )

    result = await service.sync_installations()

    assert result == {"installations": 1, "repositories": 1}
    assert store.installations[0]["id"] == 10
    assert store.repositories[0][0]["full_name"] == "octo/example"


@pytest.mark.asyncio
async def test_submit_repository_task_uses_repository_settings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    optimized_binding = binding(
        repository_instructions="Prefer small focused changes.",
        provider_name="repo-provider",
        model_name="repo-model",
        context_compact_threshold=75,
        tool_policy_mode="custom",
        allowed_tools_json='["read"]',
        allowed_skills_json='["repo-skill"]',
        notify_platform="telegram",
        notify_external_id="123",
        notify_channel_id="123",
    )
    service = make_service(tmp_path, FakeStore(optimized_binding))

    task_id = await service.submit_repository_task(
        100,
        request="Fix the failing build",
    )

    assert task_id == "task-1"
    submission = task_manager.submissions[0]
    assert "Fix the failing build" in submission["request"]
    assert "Prefer small focused changes." in submission["request"]
    assert submission["agent_name"] == "default"
    assert submission["provider"] == "repo-provider"
    assert submission["model"] == "repo-model"
    assert submission["context_compact_threshold"] == 75
    assert submission["allowed_tool_names"] == ["read"]
    assert submission["allowed_skill_names"] == ["repo-skill"]
    assert submission["notify_channel"].platform == "telegram"
    assert submission["workspace"].metadata["repository_full_name"] == "octo/example"
    assert submission["github_manual_repository_id"] == 100
    assert "github_webhook_repository_id" not in submission


def test_github_migration_upgrades_bindings_and_legacy_delivery_records(tmp_path: Path) -> None:
    from sqlalchemy import create_engine, inspect, text

    from agent.modules.github.migrations import migrate_github_tables

    db_path = tmp_path / "github.sqlite"
    database_url = f"sqlite:///{db_path.as_posix()}"
    engine = create_engine(database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE github_repository_bindings ("
                    "id INTEGER PRIMARY KEY, repository_id INTEGER NOT NULL)"
                )
            )
            conn.execute(text(
                "CREATE TABLE github_webhook_deliveries ("
                "id INTEGER PRIMARY KEY, delivery_id VARCHAR(255), repository_full_name VARCHAR(255))"
            ))
            conn.execute(text("INSERT INTO github_webhook_deliveries (id, delivery_id) VALUES (1, 'legacy')"))
    finally:
        engine.dispose()

    migrate_github_tables(database_url)
    migrate_github_tables(database_url)

    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        columns = {column["name"] for column in inspector.get_columns("github_repository_bindings")}
        delivery_columns = {column["name"] for column in inspector.get_columns("github_webhook_deliveries")}
        delivery_indexes = {index["name"] for index in inspector.get_indexes("github_webhook_deliveries")}
        with engine.connect() as conn:
            legacy = conn.execute(text(
                "SELECT payload_json, subject_number, attempts, publishing FROM github_webhook_deliveries WHERE delivery_id='legacy'"
            )).one()
        assert legacy == (None, 0, 0, 0)
    finally:
        engine.dispose()

    assert {"lease_token", "lease_until", "task_id", "failed_at", "last_error", "publishing"} <= delivery_columns
    assert "ix_github_webhook_delivery_lease" in delivery_indexes

    assert "repository_instructions" in columns
    assert "provider_name" in columns
    assert "model_name" in columns
    assert "allowed_tools_json" in columns
    assert "allowed_skills_json" in columns
    assert "branch_prefix" in columns
    assert "allowed_author_associations_json" in columns
    assert "close_issue_on_merge" in columns


@pytest.mark.asyncio
async def test_push_branch_creates_remote_branch_from_detached_worktree(tmp_path: Path) -> None:
    import shutil

    from agent.modules.github.workspace import _run_git

    if shutil.which("git") is None:
        pytest.skip("Git is required for the worktree push regression test.")

    origin = tmp_path / "origin.git"
    checkout = tmp_path / "checkout"
    worktree = tmp_path / "detached-worktree"
    branch = "k41/github-issue-fixer/issue-76"
    await _run_git(["init", "--bare", str(origin)], cwd=tmp_path)
    await _run_git(["init", str(checkout)], cwd=tmp_path)
    await _run_git(["remote", "add", "origin", str(origin)], cwd=checkout)
    (checkout / "app.py").write_text("print('base')\n", encoding="utf-8")
    manager = GitHubWorkspaceManager(root=tmp_path)
    await manager.commit_all(path=checkout, message="Base")
    await _run_git(["worktree", "add", "--detach", str(worktree), "HEAD"], cwd=checkout)
    initial = (await _run_git(["rev-parse", "HEAD"], cwd=worktree, capture=True)).strip()
    assert not await manager.has_changes(worktree, initial_commit=initial)
    (worktree / "app.py").write_text("print('fixed')\n", encoding="utf-8")
    await manager.commit_all(path=worktree, message="Fix issue")
    assert not await manager.has_changes(worktree)
    assert await manager.has_changes(worktree, initial_commit=initial)
    await manager.commit_all(path=worktree, message="Extra commit")

    await manager.push_branch(path=worktree, branch=branch, token="")

    head = await _run_git(["rev-parse", "HEAD"], cwd=worktree, capture=True)
    published = await _run_git(["rev-parse", f"refs/heads/{branch}"], cwd=origin, capture=True)
    assert published.strip() == head.strip()

    (worktree / "app.py").write_text("partial edits", encoding="utf-8")
    (worktree / "tmp.txt").write_text("partial output", encoding="utf-8")
    await manager.reset_for_retry(path=worktree, initial_commit=initial)
    assert (worktree / "app.py").read_text(encoding="utf-8") == "print('base')\n"
    assert not (worktree / "tmp.txt").exists()
    assert not await manager.has_changes(worktree, initial_commit=initial)


@pytest.mark.asyncio
async def test_pr_branch_push_refuses_new_remote_head_after_fetch(tmp_path):
    from agent.modules.github.workspace import _run_git

    origin = tmp_path / "origin.git"
    checkout = tmp_path / "checkout"
    other = tmp_path / "other"
    await _run_git(["init", "--bare", str(origin)], cwd=tmp_path)
    await _run_git(["init", str(checkout)], cwd=tmp_path)
    await _run_git(["remote", "add", "origin", str(origin)], cwd=checkout)
    manager = GitHubWorkspaceManager(root=tmp_path)
    (checkout / "app.py").write_text("initial", encoding="utf-8")
    await manager.commit_all(path=checkout, message="Initial PR")
    await manager.push_branch(path=checkout, branch="topic", token="", expected_head="")
    initial = (await _run_git(["rev-parse", "HEAD"], cwd=checkout, capture=True)).strip()
    await _run_git(["worktree", "add", "--detach", str(other), initial], cwd=checkout)
    (other / "app.py").write_text("new remote change", encoding="utf-8")
    await manager.commit_all(path=other, message="Update PR")
    await manager.push_branch(path=other, branch="topic", token="", expected_head=initial)

    (checkout / "app.py").write_text("stale agent change", encoding="utf-8")
    await manager.commit_all(path=checkout, message="Agent changes")
    await _run_git(["fetch", "origin"], cwd=checkout)
    with pytest.raises(RuntimeError, match="stale info"):
        await manager.push_branch(path=checkout, branch="topic", token="", expected_head=initial)
    remote_head = await _run_git(["rev-parse", "refs/heads/topic"], cwd=origin, capture=True)
    assert remote_head == await _run_git(["rev-parse", "HEAD"], cwd=other, capture=True)


@pytest.mark.asyncio
async def test_workspace_prepare_uses_isolated_worktree_per_task(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = []

    async def fake_run_git(args, *, cwd, token=None, capture=False):
        calls.append({"args": args, "cwd": cwd, "token": token})
        return INITIAL_COMMIT if capture else ""

    import agent.modules.github.workspace as workspace_module

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)
    manager = GitHubWorkspaceManager(root=tmp_path)

    prepared = await manager.prepare(
        full_name="octo/example",
        default_branch="main",
        branch="k41/default/issue-1-delivery",
        token="secret-token",
    )

    worktrees_root = tmp_path / "octo" / "example.worktrees"
    assert prepared.path.parent == worktrees_root
    assert prepared.path.name.startswith("k41-default-issue-1-delivery-")
    assert prepared.branch == "k41/default/issue-1-delivery"
    assert prepared.base_branch == "main"
    assert calls[0]["args"][0] == "clone"
    assert calls[0]["token"] == "secret-token"
    assert calls[1]["args"] == ["fetch", "--prune", "origin"]
    assert calls[2]["args"] == ["rev-parse", "--verify", "refs/remotes/origin/main^{commit}"]
    worktree_add = calls[3]
    assert worktree_add["args"][:3] == ["worktree", "add", "--detach"]
    assert worktree_add["args"][3] == str(prepared.path)
    assert worktree_add["args"][4] == prepared.initial_commit == INITIAL_COMMIT
    assert worktree_add["cwd"] == tmp_path / "octo" / "example"


@pytest.mark.asyncio
async def test_workspace_prepare_creates_distinct_worktrees_for_concurrent_tasks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def fake_run_git(args, *, cwd, token=None, capture=False):
        return ""

    import agent.modules.github.workspace as workspace_module

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)
    manager = GitHubWorkspaceManager(root=tmp_path)

    first = await manager.prepare(
        full_name="octo/example",
        default_branch="main",
        branch="k41/default/issue-1-aaaaaaaa",
        token="secret-token",
    )
    second = await manager.prepare(
        full_name="octo/example",
        default_branch="main",
        branch="k41/default/issue-1-bbbbbbbb",
        token="secret-token",
    )

    assert first.path != second.path
    assert first.path.parent == second.path.parent


@pytest.mark.asyncio
async def test_workspace_prepare_existing_branch_uses_remote_pr_branch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = []

    async def fake_run_git(args, *, cwd, token=None, capture=False):
        calls.append({"args": args, "cwd": cwd, "token": token})
        return INITIAL_COMMIT if capture else ""

    import agent.modules.github.workspace as workspace_module

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)
    manager = GitHubWorkspaceManager(root=tmp_path)

    prepared = await manager.prepare_existing_branch(
        full_name="octo/example",
        branch="k41/default/issue-7-delivery",
        base_branch="main",
        token="secret-token",
    )

    assert prepared.path.parent == tmp_path / "octo" / "example.worktrees"
    assert prepared.path.name.startswith("k41-default-issue-7-delivery-")
    assert prepared.branch == "k41/default/issue-7-delivery"
    assert calls[0]["args"][0] == "clone"
    assert calls[2]["args"][-1] == "refs/remotes/origin/k41/default/issue-7-delivery^{commit}"
    worktree_add = calls[3]
    assert worktree_add["args"][:3] == ["worktree", "add", "--detach"]
    assert worktree_add["args"][4] == prepared.initial_commit == INITIAL_COMMIT


@pytest.mark.asyncio
async def test_discard_worktree_removes_task_worktree(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = []

    async def fake_run_git(args, *, cwd, token=None, capture=False):
        calls.append({"args": args, "cwd": cwd, "token": token})
        return ""

    import agent.modules.github.workspace as workspace_module

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)
    manager = GitHubWorkspaceManager(root=tmp_path)
    repo_path = tmp_path / "octo" / "example"
    (repo_path / ".git").mkdir(parents=True)
    worktree_path = tmp_path / "octo" / "example.worktrees" / "k41-task-12345678"

    await manager.discard_worktree(full_name="octo/example", path=worktree_path)

    assert calls == [
        {
            "args": ["worktree", "remove", "--force", str(worktree_path)],
            "cwd": repo_path,
            "token": None,
        }
    ]


@pytest.mark.asyncio
async def test_discard_worktree_skips_missing_base_clone(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = []

    async def fake_run_git(args, *, cwd, token=None, capture=False):
        calls.append({"args": args, "cwd": cwd, "token": token})
        return ""

    import agent.modules.github.workspace as workspace_module

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)
    manager = GitHubWorkspaceManager(root=tmp_path)

    await manager.discard_worktree(
        full_name="octo/example",
        path=tmp_path / "octo" / "example.worktrees" / "k41-task-12345678",
    )

    assert calls == []


@pytest.mark.asyncio
async def test_publish_task_result_opens_pr_when_diff_exists(tmp_path: Path) -> None:
    client = FakeClient()
    workspace = FakeWorkspace(tmp_path, has_changes=True)
    service = GitHubAutomationService(client=client, workspace_manager=workspace)
    context = GitHubTaskContext(
        installation_id=10,
        repository_full_name="octo/example",
        issue_number=7,
        issue_title="Fix failing test",
        issue_url="https://github.com/octo/example/issues/7",
        branch="k41/default/issue-7-delivery",
        base_branch="main",
        workspace_path=tmp_path,
    )
    task = BackgroundTask(result=(
        'Validation is ready.\n<publish_metadata>{"outcome":"ready_for_pr","commit_message":"feat: add validation",'
        '"pr_title":"Add input validation","pr_body":"Validate inputs before saving."}</publish_metadata>\nDone'
    ))

    await service.publish_task_result(task, context)

    assert workspace.commits[0]["message"] == "feat: add validation"
    assert workspace.pushes
    assert client.pull_requests[0]["head"] == "k41/default/issue-7-delivery"
    assert client.pull_requests[0]["title"] == "Add input validation"
    assert client.pull_requests[0]["body"] == "Closes #7\n\nValidate inputs before saving.\n"
    assert "publish_metadata" not in task.result
    assert "Validation is ready." in task.result
    assert "Pull request:" in task.result


@pytest.mark.asyncio
async def test_remote_publish_persists_only_the_public_origin_url(monkeypatch):
    import shlex
    from unittest.mock import AsyncMock

    from agent.modules import workspaces
    from agent.modules.github.workspace_helpers import remote_publish_branch

    executor = SimpleNamespace(execute=AsyncMock(return_value=workspaces.CommandResult(exit_code=0, output="")))
    monkeypatch.setattr(workspaces, "get_workspace_command_executor", AsyncMock(return_value=executor))
    ref = workspaces.WorkspaceRef(
        backend="modal", locator="sandbox", metadata={"repository_full_name": "octo/example"},
    )
    await remote_publish_branch(ref, "Update files", "topic", "backend-write-token")

    command = executor.execute.call_args.args[0]
    origin, push = command.split(" && ")[-2:]
    assert shlex.split(origin) == ["git", "remote", "set-url", "origin", "https://github.com/octo/example.git"]
    push_args = shlex.split(push)
    assert push_args[:2] == ["git", "-c"]
    assert push_args[2].startswith("http.https://github.com/.extraHeader=Authorization: Basic ")
    assert push_args[3:] == ["push", "--no-verify", "--force-with-lease=refs/heads/topic:", "origin", "HEAD:refs/heads/topic"]
    assert "backend-write-token" not in command


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["daytona", "modal", "instabox"])
async def test_remote_review_workspace_checks_out_pr_head_and_tracks_changes(monkeypatch, backend):
    from agent.modules import workspaces
    from agent.modules.github.workspace_helpers import prepare_workspace_for_binding, remote_has_changes

    raw = workspaces.WorkspaceRef(backend=backend, locator="sandbox", metadata={"root": "/workspace"})
    clone = AsyncMock(return_value="example")
    execute = AsyncMock(side_effect=[
        workspaces.CommandResult(exit_code=0, output=INITIAL_COMMIT + "\n"),
        workspaces.CommandResult(exit_code=0, output=INITIAL_COMMIT),
        workspaces.CommandResult(exit_code=0, output="b" * 40),
        workspaces.CommandResult(exit_code=0, output="dirty\n"),
    ])
    monkeypatch.setattr(workspaces, "create_workspace_backend", AsyncMock(return_value=raw))
    monkeypatch.setattr(workspaces, "create_workspace_runtime_backend", AsyncMock(return_value=SimpleNamespace(execute=execute)))
    monkeypatch.setattr(
        "agent.modules.workspaces.service.get_workspace_repository_cloner",
        AsyncMock(return_value=SimpleNamespace(clone_repository=clone)),
    )

    ref = await prepare_workspace_for_binding(
        binding(workspace_backend=backend), workspace_manager=None, client=FakeClient(),
        branch="topic/review", default_branch="release", existing_branch=True,
    )

    clone.assert_awaited_once_with(owner="octo", repo="example", default_branch="topic/review", token="read-token-10-100")
    assert "refs/remotes/origin/topic/review" in execute.call_args_list[0].args[0]
    assert ref.metadata["base_branch"] == "release"
    assert ref.metadata["initial_commit"] == INITIAL_COMMIT
    assert not await remote_has_changes(ref, initial_commit=INITIAL_COMMIT)
    assert await remote_has_changes(ref, initial_commit=INITIAL_COMMIT)
    assert await remote_has_changes(ref, initial_commit=INITIAL_COMMIT)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["clone", "checkout"])
async def test_remote_workspace_is_deleted_when_preparation_fails(monkeypatch, stage):
    from agent.modules import workspaces
    from agent.modules.github.workspace_helpers import prepare_workspace_for_binding

    ref = workspaces.WorkspaceRef(backend="daytona", locator="sandbox")
    clone = AsyncMock(side_effect=RuntimeError("clone failed")) if stage == "clone" else AsyncMock(return_value=ref)
    delete = AsyncMock()
    monkeypatch.setattr(workspaces, "create_workspace_backend", AsyncMock(return_value=ref))
    monkeypatch.setattr(workspaces, "attach_github_repository_to_daytona_workspace", clone)
    monkeypatch.setattr(workspaces, "get_workspace_lifecycle_manager", AsyncMock(return_value=SimpleNamespace(delete_workspace=delete)))
    monkeypatch.setattr(
        "agent.modules.github.workspace_helpers._remote_git_output", AsyncMock(side_effect=RuntimeError("checkout failed")),
    )

    with pytest.raises(RuntimeError, match=f"{stage} failed"):
        await prepare_workspace_for_binding(
            binding(workspace_backend="daytona"), workspace_manager=None, client=FakeClient(), branch="topic",
        )

    delete.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("submission_fails", [True, False])
async def test_remote_task_deletes_sandbox_after_submit_failure_or_checkpoint(tmp_path, monkeypatch, submission_fails):
    from agent.modules import workspaces

    workspace = workspaces.WorkspaceRef(backend="modal", locator="sandbox", metadata={
        "branch": "topic", "base_branch": "main", "initial_commit": INITIAL_COMMIT,
    })
    monkeypatch.setattr("agent.modules.github.service.prepare_workspace_for_binding", AsyncMock(return_value=workspace))
    events = []

    async def checkpoint(*args):
        events.append("checkpoint")

    async def delete():
        events.append("delete")

    async def release(*args):
        events.append("release")

    projects = SimpleNamespace(
        find_binding=AsyncMock(return_value=SimpleNamespace(project_id=1, project_workspace_id=2, execution=workspace)),
        checkpoint=checkpoint, release_task_runtime=release,
    )
    monkeypatch.setattr("agent.modules.projects.get_project_workspace_service", lambda: projects)
    monkeypatch.setattr(workspaces, "get_workspace_lifecycle_manager", AsyncMock(return_value=SimpleNamespace(delete_workspace=delete)))
    manager = FakeTaskManager()
    if submission_fails:
        manager.submit = AsyncMock(side_effect=RuntimeError("submit failed"))
    monkeypatch.setattr("agent.modules.github.service.get_background_task_manager", lambda: manager)
    service = make_service(tmp_path, FakeStore(binding()))
    delivery = dict(event="issues", delivery_id="sandbox-task", payload=issue_payload())

    if submission_fails:
        with pytest.raises(RuntimeError, match="submit failed"):
            await service.handle_webhook(**delivery)
        assert events == ["delete"]
    else:
        await service.handle_webhook(**delivery)
        await manager.submissions[0]["cleanup_hook"](BackgroundTask(workspace=workspace, status=TaskStatus.FAILED))
        assert events == ["checkpoint", "delete", "release"]
    assert service.store.released_claims == [("octo/example", 7)]


@pytest.mark.asyncio
async def test_pr_publication_failure_reports_pushed_branch(tmp_path):
    client = FakeClient()
    client.create_pull_request = AsyncMock(side_effect=RuntimeError("GitHub unavailable"))
    workspace = FakeWorkspace(tmp_path)
    service = GitHubAutomationService(client=client, workspace_manager=workspace)
    context = GitHubTaskContext(
        installation_id=10, repository_full_name="octo/example", issue_number=7, issue_title="Validate input",
        issue_url="https://github.com/octo/example/issues/7", branch="topic", base_branch="main", workspace_path=tmp_path,
        close_issue_on_merge=False,
    )
    task = BackgroundTask(result="Fixes #7\n\nValidated inputs.")

    with pytest.raises(BackgroundTaskCompletionError, match="Changes were pushed to topic"):
        await service.publish_task_result(task, context)

    assert len(workspace.pushes) == 1
    assert client.create_pull_request.call_args.kwargs["body"].startswith(f"Automated changes for {context.issue_url}")
    assert "Fixes #7" not in client.create_pull_request.call_args.kwargs["body"]


@pytest.mark.asyncio
async def test_publish_task_result_updates_existing_pr_for_review_comment(tmp_path: Path) -> None:
    client = FakeClient()
    workspace = FakeWorkspace(tmp_path, has_changes=True)
    service = GitHubAutomationService(client=client, workspace_manager=workspace)
    context = GitHubTaskContext(
        installation_id=10,
        repository_full_name="octo/example",
        issue_number=2,
        issue_title="Fix failing test",
        issue_url="https://github.com/octo/example/pull/2",
        branch="k41/default/issue-7-delivery",
        base_branch="main",
        workspace_path=tmp_path,
        completion_mode="update_pull_request",
        review_comment_id=123,
        initial_commit=INITIAL_COMMIT,
        pull_request_number=2,
        pull_request_url="https://github.com/octo/example/pull/2",
    )
    task = BackgroundTask(request="work", agent_name="default", result="Done")

    await service.publish_task_result(task, context)

    assert workspace.commits[0]["message"] == "Address review feedback on PR #2"
    assert workspace.pushes[0]["branch"] == "k41/default/issue-7-delivery"
    assert not client.pull_requests
    assert client.review_comment_replies[0]["comment_id"] == 123
    assert "Pull request updated:" in task.result


@pytest.mark.asyncio
async def test_publish_task_result_comments_when_no_diff(tmp_path: Path) -> None:
    client = FakeClient()
    workspace = FakeWorkspace(tmp_path, has_changes=False)
    service = GitHubAutomationService(client=client, workspace_manager=workspace)
    context = GitHubTaskContext(
        installation_id=10,
        repository_full_name="octo/example",
        issue_number=7,
        issue_title="Fix failing test",
        issue_url="https://github.com/octo/example/issues/7",
        branch="k41/default/issue-7-delivery",
        base_branch="main",
        workspace_path=tmp_path,
    )
    task = BackgroundTask(request="work", agent_name="default", result="Done")

    await service.publish_task_result(task, context)

    assert not workspace.commits
    assert client.comments
    assert "No repository changes" in task.result


@pytest.mark.asyncio
async def test_publish_task_result_uses_recovered_workspace(tmp_path: Path, monkeypatch) -> None:
    from unittest.mock import AsyncMock
    import agent.modules.projects as projects
    from agent.modules.github.service import GitHubTaskContext
    from agent.modules.workspaces import WorkspaceRef, bind_workspace_ref
    current_path = tmp_path / "recovered"
    current = bind_workspace_ref(WorkspaceRef(locator=str(current_path)), project_id=1, project_workspace_id=2,
                                 runtime_generation=3)
    coordinator = SimpleNamespace(find_binding=AsyncMock(return_value=current), ensure=AsyncMock(return_value=current))
    monkeypatch.setattr(projects, "get_project_workspace_service", lambda: coordinator)
    workspace = FakeWorkspace(tmp_path)
    service = GitHubAutomationService(client=FakeClient(), workspace_manager=workspace)
    context = GitHubTaskContext(installation_id=10, repository_full_name="octo/example", issue_number=7,
        issue_title="Fix a test", issue_url="https://github.com/octo/example/issues/7", branch="task", base_branch="main",
        workspace_path=tmp_path / "expired")
    task = BackgroundTask(request="work", agent_name="default", result="Done")
    await service.publish_task_result(task, context)
    assert workspace.commits[0]["path"] == current_path
    assert workspace.pushes[0]["path"] == current_path
    assert "Pull request:" in task.result


@pytest.mark.asyncio
async def test_issue_claim_released_when_task_submission_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    store = FakeStore(binding())
    service = make_service(tmp_path, store)

    async def failing_prepare(**kwargs):
        raise RuntimeError("clone failed")

    service.workspace_manager.prepare = failing_prepare

    with pytest.raises(RuntimeError):
        await service.handle_webhook(
            event="issues",
            delivery_id="delivery-1",
            payload=issue_payload(),
        )

    assert store.released_claims == [("octo/example", 7)]
    assert task_manager.submissions == []


@pytest.mark.asyncio
async def test_comment_trigger_failure_releases_its_issue_claim(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_manager = FakeTaskManager()
    import agent.modules.github.service as service_module

    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    store = FakeStore(binding())
    service = make_service(tmp_path, store)

    async def failing_prepare(**kwargs):
        raise RuntimeError("clone failed")

    service.workspace_manager.prepare = failing_prepare
    with pytest.raises(RuntimeError):
        await service.handle_webhook(
            event="issue_comment",
            delivery_id="comment-1",
            payload=issue_comment_payload(),
        )

    assert store.released_claims == [("octo/example", 7)]


@pytest.mark.asyncio
async def test_publish_task_result_preserves_changes_when_push_fails(
    tmp_path: Path,
) -> None:
    client = FakeClient()

    class PushFailsWorkspace(FakeWorkspace):
        async def push_branch(self, **kwargs):
            raise RuntimeError("push rejected")

    workspace = PushFailsWorkspace(tmp_path, has_changes=True)
    service = GitHubAutomationService(client=client, workspace_manager=workspace)
    context = GitHubTaskContext(
        installation_id=10,
        repository_full_name="octo/example",
        issue_number=7,
        issue_title="Fix failing test",
        issue_url="https://github.com/octo/example/issues/7",
        branch="k41/default/issue-7-delivery",
        base_branch="main",
        workspace_path=tmp_path,
    )
    task = BackgroundTask(request="work", agent_name="default", result="Done")

    with pytest.raises(BackgroundTaskCompletionError, match=f"backup/kai-{task.task_id}"):
        await service.publish_task_result(task, context)

    assert workspace.preserved == [
        {
            "full_name": "octo/example",
            "path": tmp_path,
            "backup_branch": f"backup/kai-{task.task_id}",
        }
    ]
    assert not client.pull_requests


@pytest.mark.asyncio
async def test_prune_orphaned_worktrees_removes_leftover_worktrees(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = []

    async def fake_run_git(args, *, cwd, token=None, capture=False):
        calls.append({"args": args, "cwd": cwd, "token": token})
        return ""

    import agent.modules.github.workspace as workspace_module

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)
    manager = GitHubWorkspaceManager(root=tmp_path)

    repo_path = tmp_path / "octo" / "example"
    (repo_path / ".git").mkdir(parents=True)
    orphan = tmp_path / "octo" / "example.worktrees" / "k41-task-12345678"
    orphan.mkdir(parents=True)
    (orphan / ".git").write_text(
        f"gitdir: {repo_path / '.git' / 'worktrees' / orphan.name}\n",
        encoding="utf-8",
    )

    pruned = await manager.prune_orphaned_worktrees()

    assert pruned == 1
    assert calls == [
        {
            "args": ["worktree", "remove", "--force", str(orphan)],
            "cwd": repo_path,
            "token": None,
        }
    ]


@pytest.mark.asyncio
async def test_prune_orphaned_worktrees_removes_orphan_without_base_clone(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = []

    async def fake_run_git(args, *, cwd, token=None, capture=False):
        calls.append({"args": args, "cwd": cwd, "token": token})
        return ""

    import agent.modules.github.workspace as workspace_module

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)
    manager = GitHubWorkspaceManager(root=tmp_path)

    orphan = tmp_path / "octo" / "example.worktrees" / "k41-task-12345678"
    orphan.mkdir(parents=True)
    (orphan / ".git").write_text(
        "gitdir: "
        + (tmp_path / "octo" / "example" / ".git" / "worktrees" / orphan.name).as_posix()
        + "\n",
        encoding="utf-8",
    )
    orphan_file = orphan / "worktree-file.txt"
    orphan_file.write_text("leftover", encoding="utf-8")

    pruned = await manager.prune_orphaned_worktrees()

    assert pruned == 1
    assert calls == []
    assert not orphan.exists()


@pytest.mark.asyncio
async def test_prune_orphaned_worktrees_skips_non_worktree_directories(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A repository whose name ends with .worktrees must not lose its files."""
    calls = []

    async def fake_run_git(args, *, cwd, token=None, capture=False):
        calls.append({"args": args, "cwd": cwd, "token": token})
        return ""

    import agent.modules.github.workspace as workspace_module

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)
    manager = GitHubWorkspaceManager(root=tmp_path)

    # A legitimate repository named "example.worktrees" cloned under octo/.
    repo_path = tmp_path / "octo" / "example.worktrees"
    (repo_path / ".git").mkdir(parents=True)
    src_dir = repo_path / "src"
    src_dir.mkdir()
    (src_dir / "main.py").write_text("print('hi')", encoding="utf-8")

    pruned = await manager.prune_orphaned_worktrees()

    assert pruned == 0
    assert calls == []
    assert (src_dir / "main.py").exists()


@pytest.mark.asyncio
async def test_prune_orphaned_worktrees_falls_back_when_git_remove_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = []

    async def fake_run_git(args, *, cwd, token=None, capture=False):
        calls.append({"args": args, "cwd": cwd, "token": token})
        if args[:2] == ["worktree", "remove"]:
            raise RuntimeError("worktree is locked")
        return ""

    import agent.modules.github.workspace as workspace_module

    monkeypatch.setattr(workspace_module, "_run_git", fake_run_git)
    manager = GitHubWorkspaceManager(root=tmp_path)

    repo_path = tmp_path / "octo" / "example"
    (repo_path / ".git").mkdir(parents=True)
    orphan = tmp_path / "octo" / "example.worktrees" / "k41-task-12345678"
    orphan.mkdir(parents=True)
    (orphan / ".git").write_text(
        f"gitdir: {repo_path / '.git' / 'worktrees' / orphan.name}\n",
        encoding="utf-8",
    )
    (orphan / "leftover.txt").write_text("work", encoding="utf-8")

    pruned = await manager.prune_orphaned_worktrees()

    assert pruned == 1
    assert not orphan.exists()
    assert calls == [
        {
            "args": ["worktree", "remove", "--force", str(orphan)],
            "cwd": repo_path,
            "token": None,
        },
        {
            "args": ["worktree", "prune"],
            "cwd": repo_path,
            "token": None,
        },
    ]


@pytest.mark.asyncio
async def test_worktree_discarded_when_task_submission_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import agent.modules.github.service as service_module

    class FailingTaskManager:
        async def submit(self, **kwargs) -> str:
            raise RuntimeError("db unavailable")

    monkeypatch.setattr(
        service_module,
        "get_background_task_manager",
        lambda: FailingTaskManager(),
    )
    store = FakeStore(binding())
    service = make_service(tmp_path, store)

    with pytest.raises(RuntimeError, match="db unavailable"):
        await service.handle_webhook(
            event="issues",
            delivery_id="delivery-1",
            payload=issue_payload(),
        )

    assert service.workspace_manager.discarded_worktrees == [
        {"full_name": "octo/example", "path": Path(str(tmp_path))}
    ]
    assert store.released_claims == [("octo/example", 7)]


@pytest.mark.asyncio
async def test_worktree_discarded_when_review_task_submission_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import agent.modules.github.service as service_module

    class FailingTaskManager:
        async def submit(self, **kwargs) -> str:
            raise RuntimeError("db unavailable")

    monkeypatch.setattr(
        service_module,
        "get_background_task_manager",
        lambda: FailingTaskManager(),
    )
    service = make_service(tmp_path, FakeStore(binding()))

    with pytest.raises(RuntimeError, match="db unavailable"):
        await service.handle_webhook(
            event="pull_request_review_comment",
            delivery_id="delivery-2",
            payload=review_comment_payload(),
        )

    assert service.workspace_manager.discarded_worktrees == [
        {"full_name": "octo/example", "path": Path(str(tmp_path))}
    ]


@pytest.mark.asyncio
async def test_issue_claim_ttl_outlives_max_task_duration() -> None:
    import agent.modules.github.service as service_module

    assert service_module.ISSUE_TASK_CLAIM_TTL_SECONDS >= service_module.DEFAULT_TASK_TIMEOUT


@pytest.mark.asyncio
async def test_worktree_cleanup_keeps_paths_created_after_snapshot(tmp_path):
    manager = GitHubWorkspaceManager(root=tmp_path)
    worktrees = tmp_path / "octo" / "example.worktrees"

    def create_worktree(name):
        path = worktrees / name
        path.mkdir(parents=True)
        (path / ".git").write_text(
            f"gitdir: {tmp_path.as_posix()}/octo/example/.git/worktrees/{name}\n",
            encoding="utf-8",
        )
        return path

    old = create_worktree("old")
    candidates = {old}
    new = create_worktree("new")
    preserved = create_worktree("preserved")
    candidates.add(preserved)

    removed = await manager.prune_orphaned_worktrees(
        candidate_paths=candidates, preserve_paths={preserved.resolve()},
    )

    assert removed == 1
    assert not old.exists()
    assert new.exists()
    assert preserved.exists()


@pytest.mark.asyncio
async def test_github_default_agent_falls_back_to_github_issue_fixer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from agent.modules.github.config import DEFAULT_GITHUB_AGENT, get_github_settings
    import agent.modules.github.service as service_module

    assert DEFAULT_GITHUB_AGENT == "github-issue-fixer"
    assert get_github_settings().default_agent == "github-issue-fixer"

    task_manager = FakeTaskManager()
    monkeypatch.setattr(service_module, "get_background_task_manager", lambda: task_manager)
    service = make_service(tmp_path, FakeStore(binding(agent_name="")))

    result = await service.handle_webhook(
        event="issues",
        delivery_id="abcdef123456",
        payload=issue_payload(),
    )

    assert result == {"status": "submitted", "task_id": "task-1"}
    assert task_manager.submissions[0]["agent_name"] == "github-issue-fixer"
    assert task_manager.submissions[0]["workspace"].metadata["branch"].startswith("k41/github-issue-fixer/")
