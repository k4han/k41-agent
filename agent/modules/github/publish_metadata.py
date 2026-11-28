from __future__ import annotations

import json
import re
from dataclasses import dataclass

from agent.modules.github.client import GITHUB_TITLE_LIMIT

_METADATA_BLOCK = re.compile(r"<publish_metadata>\s*(.*?)\s*</publish_metadata>", re.DOTALL)
_CLOSING_REFERENCE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)[:\s]+"
    r"((?:[\w.-]+/[\w.-]+)?#\d+|https://github\.com/[\w.-]+/[\w.-]+/issues/\d+)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class PublishMetadata:
    commit_message: str = ""
    pr_title: str = ""
    pr_body: str = ""
    outcome: str = ""


def parse_publish_metadata(result: str) -> tuple[PublishMetadata, str]:
    match = _METADATA_BLOCK.search(result)
    if match is None:
        return PublishMetadata(), result.strip()
    summary = "\n\n".join(part for part in (result[:match.start()].strip(), result[match.end():].strip()) if part)
    try:
        data = json.loads(match[1])
    except (ValueError, RecursionError):
        return PublishMetadata(), summary
    if not isinstance(data, dict):
        return PublishMetadata(), summary

    outcome = _string(data.get("outcome"))
    return PublishMetadata(
        commit_message=" ".join(without_closing_references(_string(data.get("commit_message"))).split())[:240],
        pr_title=" ".join(_string(data.get("pr_title")).split())[:GITHUB_TITLE_LIMIT],
        pr_body=_string(data.get("pr_body"))[:4_000],
        outcome=outcome if outcome in {"ready_for_pr", "no_changes", "already_resolved"} else "",
    ), summary


def without_closing_references(text: str) -> str:
    return _CLOSING_REFERENCE.sub(r"References \1", text)


def _string(value: object) -> str:
    return value.strip() if isinstance(value, str) and "\x00" not in value else ""
