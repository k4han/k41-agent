"""GitHub task input assembly; automation policy is owned by an agent card."""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING, Any

from agent.modules.agents import get_agent_prompt_template

if TYPE_CHECKING:
    from agent.modules.github.service import GitHubTaskContext


def _automation_policy() -> str:
    return "<automation_policy>\n" + get_agent_prompt_template("github-automation-policy") + "\n</automation_policy>"


def optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and not isinstance(value, bool) else None
    except (ValueError, TypeError):
        return None


def _github_data(lines: list[str]) -> str:
    return "<github_data>\n" + escape("\n".join(lines), quote=False) + "\n</github_data>"


def build_agent_prompt(
    *,
    event: str,
    payload: dict[str, Any],
    context: GitHubTaskContext,
    issue_context: dict[str, Any] | None = None,
) -> str:
    if event == "pull_request_review_comment":
        return build_review_comment_prompt(payload=payload, context=context)

    issue = payload["issue"]
    comment = payload.get("comment") or {}
    comment_body = str(comment.get("body") or "").strip()
    if issue.get("pull_request"):
        return _automation_prompt(context, [
            f"Pull request: #{context.issue_number} {context.issue_title}",
            f"Pull request URL: {context.issue_url}",
            "",
            "Trigger comment:",
            comment_body,
        ])
    issue_body = str(issue.get("body") or "").strip()

    data = [
        f"Issue: #{context.issue_number} {context.issue_title}",
        f"Issue URL: {context.issue_url}",
        "",
        "Issue body:",
        issue_body or "(empty)",
    ]

    if issue_context:
        linked_prs = issue_context.get("linked_pull_requests") or []
        if linked_prs:
            data.extend(["", "Existing pull requests linked to this issue:"])
            for pr in linked_prs:
                pr_state = pr.get("state", "unknown")
                pr_number = pr.get("number", "?")
                pr_title = pr.get("title", "")
                pr_url = pr.get("html_url", "")
                pr_branch = (pr.get("head") or {}).get("ref", "")
                data.append(
                    f"- PR #{pr_number} [{pr_state}]: {pr_title} "
                    f"(branch: {pr_branch}) {pr_url}"
                )

        comments = issue_context.get("comments") or []
        if comments:
            recent_comments = comments[-10:]
            data.extend(["", "Recent issue comments:"])
            for c in recent_comments:
                author = c.get("author", "unknown")
                body = c.get("body", "")
                if body:
                    data.append(f"- @{author}: {body[:500]}")

    if event == "issue_comment" and comment_body:
        data.extend(["", "Trigger comment:", comment_body])
    return _automation_prompt(context, data)


def _automation_prompt(context: GitHubTaskContext, data: list[str]) -> str:
    lines = [
        f"You are working on GitHub repository {context.repository_full_name}.",
        f"The backend will publish changes from this checkout to branch {escape(context.branch)}.",
        _automation_policy(),
        "",
        _github_data(data),
    ]
    if context.repository_instructions:
        lines.extend(
            [
                "",
                "Repository instructions:",
                context.repository_instructions,
            ]
        )
    return "\n".join(lines)


def build_review_comment_prompt(
    *,
    payload: dict[str, Any],
    context: GitHubTaskContext,
) -> str:
    comment = payload.get("comment") or {}
    comment_body = str(comment.get("body") or "").strip()
    comment_path = str(comment.get("path") or "").strip()
    comment_line = optional_int(comment.get("line")) or optional_int(
        comment.get("original_line")
    )
    diff_hunk = str(comment.get("diff_hunk") or "").strip()

    data = [
        f"Pull request: #{context.issue_number} {context.issue_title}",
        f"Pull request URL: {context.issue_url}",
        "",
        "Review comment:",
        comment_body or "(empty)",
        "",
        "Comment location:",
        f"File: {comment_path or '(unknown)'}",
        f"Line: {comment_line if comment_line is not None else '(unknown)'}",
    ]
    if diff_hunk:
        data.extend(["", "Diff hunk:", diff_hunk])
    return _automation_prompt(context, data)


def build_manual_task_prompt(
    *,
    request: str,
    repository_full_name: str,
    repository_instructions: str,
) -> str:
    lines = [
        f"You are working on GitHub repository {repository_full_name}.",
        "Use the shell's read-only GH_TOKEN for GitHub CLI or REST API requests to this repository.",
        "Keep the token out of command arguments, output, and files.",
        "",
        "Request:",
        request,
    ]
    if repository_instructions:
        lines.extend(["", "Repository instructions:", repository_instructions])
    return "\n".join(lines)


