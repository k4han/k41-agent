from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, call

import httpx
import pytest


@dataclass
class _CapturedRequest:
    method: str
    url: str
    body: dict[str, Any] | None = None


class _FakeAsyncClient:
    """Minimal httpx.AsyncClient stub that captures the request URL."""

    def __init__(self, *, timeout: Any = None) -> None:
        self.requests: list[_CapturedRequest] = []
        self.graphql_pages: list[dict] = []

    async def __aenter__(self) -> "_FakeAsyncClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def get(self, url: str, **kwargs: Any) -> Any:
        self.requests.append(_CapturedRequest(method="GET", url=url))
        return _FakeResponse([], url)

    async def post(self, url: str, **kwargs: Any) -> Any:
        self.requests.append(_CapturedRequest(method="POST", url=url, body=deepcopy(kwargs.get("json"))))
        if url.endswith("/graphql"):
            return _FakeResponse(self.graphql_pages.pop(0), url)
        return _FakeResponse(
            {"token": f"stub-{len(self.requests)}", "expires_at": "2099-01-01T00:00:00Z"}, url
        )


class _FakeResponse:
    def __init__(self, payload: Any, url: str) -> None:
        self._payload = payload
        self.url = url
        self.status_code = 200
        self.headers = {}

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self._payload


@pytest.fixture
def captured_client(monkeypatch: pytest.MonkeyPatch):
    from agent.modules.github import client as client_module
    from agent.modules.github.config import GitHubSettings

    fake = _FakeAsyncClient()
    monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda *args, **kwargs: fake)
    client = client_module.GitHubAppClient.__new__(client_module.GitHubAppClient)
    client._tokens = {}
    client._settings = GitHubSettings(
        enabled=True,
        app_id="123",
        app_slug="test-app",
        private_key="test-key",
        private_key_path="",
        webhook_secret="test-secret",
        default_agent="default",
        trigger_label="k41-agent",
        mention_triggers=("@k41-agent",),
        default_workspace_backend="local",
    )
    # Mock get_installation_token to avoid JWT encoding
    async def _fake_get_installation_token(installation_id: int) -> str:
        return f"fake-token-{installation_id}"
    monkeypatch.setattr(client, "get_installation_token", _fake_get_installation_token)
    return client, fake


@pytest.mark.asyncio
async def test_list_pull_requests_for_issue_uses_linked_pr_connection(
    captured_client: tuple[Any, _FakeAsyncClient],
) -> None:
    client, fake = captured_client

    pr = {
        "number": 10, "title": "Implement validation", "url": "https://github.com/octo/example/pull/10",
        "state": "OPEN", "headRefName": "topic", "headRepository": {"nameWithOwner": "octo/example"},
        "baseRefName": "main", "repository": {"nameWithOwner": "octo/example"},
    }
    for node, page_info in [
        (pr, {"hasNextPage": True, "endCursor": "next"}),
        (dict(pr, number=11, state="MERGED"), {"hasNextPage": False}),
    ]:
        connection = {"nodes": [node], "pageInfo": page_info}
        fake.graphql_pages.append({"data": {"repository": {"issue": {"closedByPullRequestsReferences": connection}}}})

    pull_requests = await client.list_pull_requests_for_issue(
        installation_id=10,
        full_name="octo/example",
        issue_number=7,
    )

    assert all(request.url.endswith("/graphql") for request in fake.requests)
    assert "includeClosedPrs: true" in fake.requests[0].body["query"]
    assert fake.requests[0].body["variables"] == {"owner": "octo", "name": "example", "number": 7, "after": None}
    assert fake.requests[1].body["variables"]["after"] == "next"
    assert [(pr["number"], pr["state"]) for pr in pull_requests] == [(10, "open"), (11, "merged")]
    assert pull_requests[0]["head"] == {"ref": "topic", "repo": {"full_name": "octo/example"}}


@pytest.mark.asyncio
async def test_list_recent_issue_comments_skips_intermediate_pages(captured_client, monkeypatch):
    client, _ = captured_client
    pages = []

    async def request(http_client, method, path, *, token, params):
        page = params["page"]
        pages.append(page)
        comments = [{"id": number} for number in range((page - 1) * 20 + 1, min(page * 20, 203) + 1)]
        headers = {"Link": '<https://api.github.com/comments?per_page=20&page=11>; rel="last"'} if page == 1 else {}
        return httpx.Response(200, json=comments, headers=headers)

    monkeypatch.setattr(client, "_request", request)
    comments = await client.list_issue_comments(installation_id=10, full_name="octo/example", issue_number=7, limit=20)

    assert pages == [1, 11, 10]
    assert [comment["id"] for comment in comments] == list(range(184, 204))


@pytest.mark.asyncio
async def test_github_read_retries_rate_limit_and_server_errors(captured_client, monkeypatch):
    from agent.modules.github import client as client_module

    client, fake = captured_client
    sleep = AsyncMock()
    monkeypatch.setattr(client_module, "asyncio", SimpleNamespace(sleep=sleep))
    request = httpx.Request("GET", "https://api.github.com/repos/octo/example/pulls/10")
    responses = [
        httpx.Response(403, headers={"Retry-After": "7"}, request=request),
        httpx.Response(503, request=request),
        httpx.Response(200, json={"number": 10}, request=request),
    ]
    fake.get = AsyncMock(side_effect=responses)

    assert await client.get_pull_request(installation_id=10, full_name="octo/example", pull_request_number=10) == {"number": 10}
    assert fake.get.await_count == 3
    assert sleep.await_args_list == [call(7), call(2)]


@pytest.mark.parametrize(("account_type", "endpoint", "private"), [
    ("User", "/user/repos", True), ("Organization", "/orgs/example/repos", False),
])
@pytest.mark.asyncio
async def test_create_repository_uses_the_installation_and_an_empty_remote(captured_client, monkeypatch, account_type, endpoint, private):
    client, fake = captured_client
    monkeypatch.setattr(client, "app_jwt", lambda: "test-jwt")
    await client.create_repository(installation_id=14, owner="example", account_type=account_type,
                                   name="new-project", private=private, permission="repository_creation")
    token, create = fake.requests
    assert token.url.endswith("/app/installations/14/access_tokens")
    assert token.body == {"permissions": {"repository_creation": "write"}}
    assert create.url == "https://api.github.com" + endpoint
    assert create.body == {"name": "new-project", "private": private, "auto_init": False}


@pytest.mark.asyncio
async def test_github_comment_body_is_bounded_and_server_error_does_not_duplicate_it(captured_client):
    from agent.modules.github.client import GITHUB_BODY_LIMIT

    client, fake = captured_client
    request = httpx.Request("POST", "https://api.github.com/repos/octo/example/issues/7/comments")
    fake.post = AsyncMock(return_value=httpx.Response(503, request=request))

    with pytest.raises(httpx.HTTPStatusError):
        await client.create_issue_comment(installation_id=10, full_name="octo/example", issue_number=7, body="x" * 70_000)

    assert fake.post.await_count == 1
    assert len(fake.post.call_args.kwargs["json"]["body"]) == GITHUB_BODY_LIMIT


@pytest.mark.asyncio
async def test_graphql_retries_rate_limit_errors_in_http_200(captured_client, monkeypatch):
    from agent.modules.github import client as client_module

    client, fake = captured_client
    sleep = AsyncMock()
    monkeypatch.setattr(client_module, "asyncio", SimpleNamespace(sleep=sleep))
    request = httpx.Request("POST", "https://api.github.com/graphql")
    fake.post = AsyncMock(side_effect=[
        httpx.Response(200, json={"errors": [{"type": "RATE_LIMITED"}]}, headers={"Retry-After": "3"}, request=request),
        httpx.Response(200, json={"data": {"repository": {"issue": {}}}}, request=request),
    ])

    assert await client.list_pull_requests_for_issue(installation_id=10, full_name="octo/example", issue_number=7) == []
    sleep.assert_awaited_once_with(3)


@pytest.mark.asyncio
async def test_repository_read_tokens_are_scoped_and_cached_separately(monkeypatch):
    from agent.modules.github import client as client_module

    fake = _FakeAsyncClient()
    monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda *args, **kwargs: fake)
    client = client_module.GitHubAppClient()
    monkeypatch.setattr(client, "app_jwt", lambda: "app-jwt")

    assert await client.get_installation_token(10) == "stub-1"
    assert await client.get_repository_read_token(10, 100) == "stub-2"
    assert await client.get_repository_read_token(10, 100) == "stub-2"
    assert await client.get_repository_read_token(10, 101) == "stub-3"
    assert await client.get_installation_token(10) == "stub-1"
    assert len(fake.requests) == 3
    assert all(request.url.endswith("/app/installations/10/access_tokens") for request in fake.requests)
    assert fake.requests[0].body is None
    for request, repository_id in zip(fake.requests[1:], (100, 101), strict=True):
        assert request.body == {
            "repository_ids": [repository_id],
            "permissions": {"contents": "read", "issues": "read", "pull_requests": "read"},
        }
