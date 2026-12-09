"""Public facade for the admin_auth module."""

from __future__ import annotations

from agent.modules.admin_auth.auth import (
    AdminSession,
    create_access_token,
    get_current_admin,
    get_current_admin_session,
    get_secret_key,
)
from agent.modules.admin_auth.service import (
    AdminAuthService,
    DEFAULT_ADMIN_PASSWORD,
    LoginThrottled,
    get_admin_auth_service,
)
from agent.modules.admin_auth.models import AdminCredential, AdminKeyboardShortcuts
from agent.modules.admin_auth.keyboard_shortcuts import (
    DEFAULT_SHORTCUTS,
    ShortcutMap,
    read_keyboard_shortcuts,
    save_keyboard_shortcuts,
    validate_overrides,
)
from agent.modules.admin_auth.migrations import migrate_admin_auth_tables


__all__ = [
    "AdminAuthService",
    "AdminCredential",
    "AdminKeyboardShortcuts",
    "AdminSession",
    "DEFAULT_ADMIN_PASSWORD",
    "DEFAULT_SHORTCUTS",
    "LoginThrottled",
    "ShortcutMap",
    "migrate_admin_auth_tables",
    "create_access_token",
    "get_admin_auth_service",
    "get_current_admin",
    "get_current_admin_session",
    "get_secret_key",
    "read_keyboard_shortcuts",
    "save_keyboard_shortcuts",
    "validate_overrides",
]
