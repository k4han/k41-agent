"""Commit attribution for Chat workspaces."""

from __future__ import annotations

import re
from typing import Literal

from agent.shared.config.constants import (
    DEFAULT_GIT_BOT_EMAIL,
    DEFAULT_GIT_COMMIT_ATTRIBUTION,
    GIT_BOT_EMAIL_KEY,
    GIT_COMMIT_ATTRIBUTION_KEY,
)
from agent.shared.config.service import get_config_service

GitCommitAttribution = Literal["user_only", "user_and_bot"]
_BOT_EMAIL = re.compile(r"[A-Za-z0-9._+\[\]-]+@[A-Za-z0-9.-]+")


def normalize_git_bot_email(value: object) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return DEFAULT_GIT_BOT_EMAIL
    if isinstance(value, str):
        email = value.strip()
        if len(email) <= 254 and _BOT_EMAIL.fullmatch(email):
            return email
    raise ValueError("Enter a single email address for the bot co-author.")


def get_git_commit_preferences() -> tuple[GitCommitAttribution, str]:
    settings = get_config_service()
    attribution = settings.get_str(GIT_COMMIT_ATTRIBUTION_KEY, DEFAULT_GIT_COMMIT_ATTRIBUTION)
    try:
        email = normalize_git_bot_email(settings.get(GIT_BOT_EMAIL_KEY))
    except ValueError:
        email = DEFAULT_GIT_BOT_EMAIL
    mode = "user_and_bot" if attribution == "user_and_bot" else "user_only"
    return mode, f"Kai Agent <{email}>"
