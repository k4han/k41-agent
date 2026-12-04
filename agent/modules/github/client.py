from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx
import jwt

from agent.modules.github.config import GitHubSettings, get_github_settings

GITHUB_API_URL = "https://api.github.com"
GITHUB_WEB_URL = "https://github.com"
GITHUB_API_VERSION = "2022-11-28"
TOKEN_REFRESH_SKEW_SECONDS = 60
GITHUB_BODY_LIMIT = 65_536
GITHUB_TITLE_LIMIT = 240
MAX_RETRY_DELAY = 120
RETRYABLE_SERVER_ERRORS = {500, 502, 503, 504}

LINKED_PULL_REQUESTS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      closedByPullRequestsReferences(first: 50, after: $after, includeClosedPrs: true) {
        nodes {
          number
          title
          url
          state
          headRefName
          headRepository { nameWithOwner }
          baseRefName
          repository { nameWithOwner }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""


@dataclass(slots=True)
class InstallationToken:
    token: str
    expires_at: datetime

    def is_valid(self) -> bool:
        return datetime.now(timezone.utc) < self.expires_at - timedelta(
            seconds=TOKEN_REFRESH_SKEW_SECONDS
        )


class GitHubAppClient:
    def __init__(self, settings: GitHubSettings | None = None) -> None:
        self._settings = settings
        self._tokens: dict[int, InstallationToken] = {}
        self._repository_read_tokens: dict[tuple[int, int], InstallationToken] = {}

    @property
    def settings(self) -> GitHubSettings:
        return self._settings or get_github_settings()

    def app_jwt(self) -> str:
        private_key = self.settings.resolve_private_key()
        if not private_key:
            raise ValueError("GitHub App private key is not configured.")
        if not self.settings.app_id:
            raise ValueError("GitHub App ID is not configured.")

        now = int(time.time())
        payload = {
            "iat": now - 60,
            "exp": now + 540,
            "iss": self.settings.app_id,
        }
        return jwt.encode(payload, private_key, algorithm="RS256")

    async def get_installation_token(self, installation_id: int) -> str:
        cached = self._tokens.get(installation_id)
        if cached and cached.is_valid():
            return cached.token

        token = await self._create_installation_token(installation_id)
        self._tokens[installation_id] = token
        return token.token

    async def get_repository_read_token(self, installation_id: int, repository_id: int) -> str:
        if installation_id <= 0 or repository_id <= 0:
            raise ValueError("GitHub installation and repository IDs are required.")
        key = (installation_id, repository_id)
        cached = self._repository_read_tokens.get(key)
        if cached and cached.is_valid():
            return cached.token

        token = await self._create_installation_token(
            installation_id,
            scope={
                "repository_ids": [repository_id],
                "permissions": {"contents": "read", "issues": "read", "pull_requests": "read"},
            },
        )
        self._repository_read_tokens[key] = token
        return token.token

    async def get_repository_publish_token(self, installation_id: int, repository_id: int, *, workflows: bool = False) -> str:
        if installation_id <= 0 or repository_id <= 0:
            raise ValueError("GitHub installation and repository IDs are required.")
        permissions = {"contents": "write", "pull_requests": "write"}
        if workflows:
            permissions["workflows"] = "write"
        token = await self._create_installation_token(installation_id, scope={
            "repository_ids": [repository_id],
            "permissions": permissions,
        })
        return token.token

    async def _create_installation_token(
        self, installation_id: int, *, scope: dict[str, Any] | None = None,
    ) -> InstallationToken:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await self._request(
                client, "POST", f"/app/installations/{installation_id}/access_tokens",
                token=self.app_jwt(),
                json=scope,
            )
            data = response.json()

        expires_at = _parse_github_datetime(data["expires_at"])
        return InstallationToken(token=str(data["token"]), expires_at=expires_at)

    async def list_installations(self) -> list[dict[str, Any]]:
        return await self._get_all_pages(
            "/app/installations",
            token=self.app_jwt(),
        )

    async def get_installation(self, installation_id: int) -> dict[str, Any]:
        return await self._get_json(f"/app/installations/{installation_id}", token=self.app_jwt())

    async def get_repository_installation(self, full_name: str) -> dict[str, Any]:
        return await self._get_json(f"/repos/{full_name}/installation", token=self.app_jwt())

    async def get_installation_repository(self, installation_id: int, full_name: str) -> dict[str, Any]:
        token = await self._create_installation_token(installation_id, scope={
            "repositories": [full_name.split("/", 1)[1]], "permissions": {"metadata": "read"},
        })
        return await self._get_json(f"/repos/{full_name}", token=token.token)

    async def create_repository(self, *, installation_id: int, owner: str, account_type: str, name: str,
                                private: bool, permission: str) -> dict[str, Any]:
        token = await self._create_installation_token(installation_id, scope={"permissions": {permission: "write"}})
        endpoint = f"/orgs/{quote(owner, safe='')}/repos" if account_type == "Organization" else "/user/repos"
        return await self._post_json(endpoint, token=token.token, json={"name": name, "private": private, "auto_init": False})

    async def list_installation_repositories(
        self,
        installation_id: int,
    ) -> list[dict[str, Any]]:
        token = await self.get_installation_token(installation_id)
        return await self._get_all_pages(
            "/installation/repositories",
            token=token,
            envelope_key="repositories",
        )

    async def create_issue_comment(
        self,
        *,
        installation_id: int,
        full_name: str,
        issue_number: int,
        body: str,
    ) -> dict[str, Any]:
        token = await self.get_installation_token(installation_id)
        return await self._post_json(
            f"/repos/{full_name}/issues/{issue_number}/comments",
            token=token,
            json={"body": _limit_body(body)},
        )

    async def create_pull_request(
        self,
        *,
        installation_id: int,
        full_name: str,
        title: str,
        head: str,
        base: str,
        body: str,
        token: str | None = None,
    ) -> dict[str, Any]:
        token = token or await self.get_installation_token(installation_id)
        try:
            return await self._post_json(
                f"/repos/{full_name}/pulls",
                token=token,
                json={
                    "title": title[:GITHUB_TITLE_LIMIT],
                    "head": head,
                    "base": base,
                    "body": _limit_body(body),
                    "maintainer_can_modify": True,
                },
                retry_server_errors=True,
            )
        except (httpx.HTTPStatusError, httpx.TransportError) as exc:
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (RETRYABLE_SERVER_ERRORS | {422}):
                raise
            try:
                existing = await self.find_open_pull_request(full_name=full_name, head=head, base=base, token=token)
            except httpx.HTTPError:
                raise exc from None
            if existing:
                return existing
            raise

    async def find_open_pull_request(self, *, full_name: str, head: str, base: str, token: str) -> dict[str, Any] | None:
        owner = full_name.split("/", 1)[0]
        pull_requests = await self._get_all_pages(
            f"/repos/{full_name}/pulls", token=token,
            params={"state": "open", "head": f"{owner}:{head}", "base": base},
        )
        for pr in pull_requests:
            head_repository = (pr.get("head") or {}).get("repo") or {}
            if str(head_repository.get("full_name") or full_name).casefold() == full_name.casefold():
                return pr
        return None

    async def create_pull_request_review_comment_reply(
        self,
        *,
        installation_id: int,
        full_name: str,
        pull_request_number: int,
        comment_id: int,
        body: str,
    ) -> dict[str, Any]:
        token = await self.get_installation_token(installation_id)
        return await self._post_json(
            f"/repos/{full_name}/pulls/{pull_request_number}/comments/{comment_id}/replies",
            token=token,
            json={"body": _limit_body(body)},
        )

    async def acknowledge_trigger(self, *, installation_id: int, full_name: str, target: str) -> None:
        token = await self.get_installation_token(installation_id)
        await self._post_json(
            f"/repos/{full_name}/{target}/reactions", token=token, json={"content": "eyes"},
            retry_server_errors=True,
        )

    async def get_repository_permission(self, *, installation_id: int, full_name: str, username: str) -> str:
        token = await self.get_installation_token(installation_id)
        response = await self._get_json(
            f"/repos/{full_name}/collaborators/{quote(username, safe='')}/permission", token=token,
        )
        return str(response.get("permission") or "")

    async def get_organization_membership_role(
        self, *, installation_id: int, organization: str, username: str,
    ) -> str:
        token = await self.get_installation_token(installation_id)
        try:
            membership = await self._get_json(
                f"/orgs/{quote(organization, safe='')}/memberships/{quote(username, safe='')}", token=token,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return ""
            raise
        return str(membership.get("role") or "") if membership.get("state") == "active" else ""

    async def list_issue_comments(
        self,
        *,
        installation_id: int,
        full_name: str,
        issue_number: int,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        token = await self.get_installation_token(installation_id)
        path = f"/repos/{full_name}/issues/{issue_number}/comments"
        if limit is None:
            return await self._get_all_pages(path, token=token)
        if not 1 <= limit <= 100:
            raise ValueError("Recent issue comment limit must be between 1 and 100.")
        page_size = limit
        async with httpx.AsyncClient(timeout=30.0) as client:
            async def fetch(page: int) -> httpx.Response:
                return await self._request(client, "GET", path, token=token, params={"per_page": page_size, "page": page})

            first = await fetch(1)
            last_url = first.links.get("last", {}).get("url")
            last_page = int(httpx.URL(last_url).params.get("page", "1")) if last_url else 1
            if last_page > 1:
                recent = (await fetch(last_page)).json()
                if len(recent) < page_size:
                    previous = first if last_page == 2 else await fetch(last_page - 1)
                    recent = previous.json() + recent
                return recent[-page_size:]

            page, response = 1, first
            recent = response.json()
            while "next" in response.links:
                page += 1
                response = await fetch(page)
                recent = (recent + response.json())[-page_size:]
            return recent

    async def list_pull_requests_for_issue(
        self,
        *,
        installation_id: int,
        full_name: str,
        issue_number: int,
    ) -> list[dict[str, Any]]:
        token = await self.get_installation_token(installation_id)
        owner, name = full_name.split("/", 1)
        variables = {"owner": owner, "name": name, "number": issue_number, "after": None}
        pull_requests = []
        async with httpx.AsyncClient(timeout=30.0) as client:
            while True:
                response = await self._request(
                    client, "POST", "/graphql", token=token, retry_server_errors=True,
                    json={"query": LINKED_PULL_REQUESTS_QUERY, "variables": variables},
                )
                data = response.json()
                if data.get("errors"):
                    raise RuntimeError("GitHub could not query the pull requests linked to this issue.")
                repository = data["data"].get("repository") or {}
                issue = repository.get("issue") or {}
                connection = issue.get("closedByPullRequestsReferences") or {}
                for pr in connection.get("nodes") or []:
                    if pr is None:
                        continue
                    pull_requests.append({
                        "number": pr["number"], "title": pr["title"],
                        "html_url": pr["url"], "state": pr["state"].lower(),
                        "head": {
                            "ref": pr["headRefName"],
                            "repo": {"full_name": (pr.get("headRepository") or {}).get("nameWithOwner")},
                        },
                        "base": {
                            "ref": pr["baseRefName"],
                            "repo": {"full_name": pr["repository"]["nameWithOwner"]},
                        },
                    })
                page_info = connection.get("pageInfo") or {}
                if not page_info.get("hasNextPage"):
                    return pull_requests
                variables["after"] = page_info["endCursor"]

    async def list_open_pull_requests(self, *, installation_id: int, full_name: str) -> list[dict[str, Any]]:
        return [
            pr
            async for page in self.iter_open_pull_request_pages(installation_id=installation_id, full_name=full_name)
            for pr in page
        ]

    async def iter_open_pull_request_pages(
        self, *, installation_id: int, full_name: str,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        token = await self.get_installation_token(installation_id)
        async with aclosing(self._iter_pages(f"/repos/{full_name}/pulls", token=token, params={"state": "open"})) as pages:
            async for page in pages:
                yield page

    async def get_pull_request(
        self,
        *,
        installation_id: int,
        full_name: str,
        pull_request_number: int,
    ) -> dict[str, Any]:
        token = await self.get_installation_token(installation_id)
        return await self._get_json(
            f"/repos/{full_name}/pulls/{pull_request_number}",
            token=token,
        )

    async def get_pull_request_diff(
        self,
        *,
        installation_id: int,
        full_name: str,
        pull_request_number: int,
    ) -> str:
        token = await self.get_installation_token(installation_id)
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await self._request(
                client, "GET", f"/repos/{full_name}/pulls/{pull_request_number}",
                token=token, accept="application/vnd.github.diff",
            )
            return response.text

    async def _get_json(
        self,
        path: str,
        *,
        token: str,
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await self._request(client, "GET", path, token=token)
            return response.json()

    async def _get_all_pages(
        self,
        path: str,
        *,
        token: str,
        envelope_key: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        return [
            item
            async for page in self._iter_pages(path, token=token, envelope_key=envelope_key, params=params)
            for item in page
        ]

    async def _iter_pages(
        self,
        path: str,
        *,
        token: str,
        envelope_key: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        page = 1
        async with httpx.AsyncClient(timeout=30.0) as client:
            while True:
                response = await self._request(
                    client, "GET", path, token=token,
                    params={**(params or {}), "per_page": 100, "page": page},
                )
                data = response.json()
                page_items = data.get(envelope_key, []) if envelope_key else data
                if not page_items:
                    break
                yield page_items
                if len(page_items) < 100:
                    break
                page += 1

    async def _post_json(
        self,
        path: str,
        *,
        token: str,
        json: dict[str, Any],
        retry_server_errors: bool = False,
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await self._request(
                client, "POST", path, token=token, json=json, retry_server_errors=retry_server_errors,
            )
            return response.json()

    async def _request(
        self, client: httpx.AsyncClient, method: str, path: str, *, token: str,
        accept: str | None = None, retry_server_errors: bool = False, **kwargs: Any,
    ) -> httpx.Response:
        headers = self._headers(token)
        if accept:
            headers["Accept"] = accept
        request = client.get if method == "GET" else client.post
        retry_server_errors = retry_server_errors or method == "GET"
        for attempt in range(3):
            try:
                response = await request(f"{GITHUB_API_URL}{path}", headers=headers, **kwargs)
            except httpx.TransportError:
                if not retry_server_errors or attempt == 2:
                    raise
                await asyncio.sleep(2 ** attempt)
                continue
            delay = _retry_delay(response, attempt, retry_server_errors, graphql=path == "/graphql")
            if attempt < 2 and delay is not None and delay <= MAX_RETRY_DELAY:
                await asyncio.sleep(delay)
                continue
            response.raise_for_status()
            return response
        raise AssertionError("GitHub request retry loop exhausted.")

    @staticmethod
    def _headers(token: str) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "k41-agent",
        }


def _parse_github_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _limit_body(body: str) -> str:
    if len(body) <= GITHUB_BODY_LIMIT:
        return body
    suffix = "\n\n[Truncated]"
    return body[:GITHUB_BODY_LIMIT - len(suffix)] + suffix


def _retry_delay(
    response: httpx.Response, attempt: int, retry_server_errors: bool, *, graphql: bool,
) -> float | None:
    status = response.status_code
    headers = response.headers
    throttled = status == 429
    if status == 403:
        throttled = (
            "retry-after" in headers
            or headers.get("x-ratelimit-remaining") == "0"
            or "rate limit" in response.text.lower()
        )
    elif graphql and status == 200:
        # GraphQL can report exhausted quotas in a successful HTTP response.
        throttled = any(
            error.get("type") == "RATE_LIMITED" or "rate limit" in str(error.get("message", "")).lower()
            for error in response.json().get("errors") or []
        )
    if not throttled and not (retry_server_errors and status in RETRYABLE_SERVER_ERRORS):
        return None
    delays = []
    try:
        if "retry-after" in headers:
            delays.append(max(0, int(headers["retry-after"])))
    except ValueError:
        pass
    try:
        if throttled and headers.get("x-ratelimit-remaining") == "0":
            delays.append(max(0, int(headers["x-ratelimit-reset"]) - time.time()))
    except (KeyError, ValueError):
        pass
    return max(delays) if delays else (60 if throttled else 1) * (2 ** attempt)


__all__ = [
    "GITHUB_API_URL",
    "GITHUB_WEB_URL",
    "GitHubAppClient",
    "InstallationToken",
]
