"""Configuration constants and known keys."""

from __future__ import annotations

import re
from typing import Any

DISPLAY_TIMEZONE_CONFIG_KEY = "display.timezone"
DEFAULT_DISPLAY_TIMEZONE = "UTC"
TERMINAL_TWO_LINE_PROMPT_KEY = "display.terminal_two_line_prompt"
GIT_COMMIT_ATTRIBUTION_KEY = "git.commit_attribution"
GIT_BOT_EMAIL_KEY = "git.bot_email"
DEFAULT_GIT_COMMIT_ATTRIBUTION = "user_only"
GIT_COMMIT_ATTRIBUTION_OPTIONS = (DEFAULT_GIT_COMMIT_ATTRIBUTION, "user_and_bot")
DEFAULT_GIT_BOT_EMAIL = "bot@k41-agent.local"


def _build_display_timezone_options() -> list[str]:
    """Build sorted IANA timezone options for the display.timezone dropdown.

    Uses zoneinfo.available_timezones when available and falls back to a
    curated list of common zones. Filters to canonical continent-based zones
    plus UTC for a cleaner dropdown.
    """
    try:
        from zoneinfo import available_timezones

        zones = sorted(available_timezones())
        continents = {
            "Africa",
            "America",
            "Antarctica",
            "Arctic",
            "Asia",
            "Atlantic",
            "Australia",
            "Europe",
            "Indian",
            "Pacific",
        }
        cleaned = [z for z in zones if z == "UTC" or z.split("/")[0] in continents]
        if not cleaned:
            return ["UTC", *sorted(z for z in zones if "/" in z)]
        # Put UTC first, rest sorted
        rest = sorted(z for z in cleaned if z != "UTC")
        return ["UTC", *rest]
    except Exception:
        return [
            "UTC",
            "Africa/Cairo",
            "Africa/Johannesburg",
            "Africa/Lagos",
            "America/Anchorage",
            "America/Bogota",
            "America/Chicago",
            "America/Denver",
            "America/Halifax",
            "America/Los_Angeles",
            "America/Mexico_City",
            "America/New_York",
            "America/Phoenix",
            "America/Sao_Paulo",
            "America/Toronto",
            "America/Vancouver",
            "Asia/Bangkok",
            "Asia/Colombo",
            "Asia/Dhaka",
            "Asia/Dubai",
            "Asia/Ho_Chi_Minh",
            "Asia/Hong_Kong",
            "Asia/Jakarta",
            "Asia/Karachi",
            "Asia/Kolkata",
            "Asia/Kuala_Lumpur",
            "Asia/Manila",
            "Asia/Seoul",
            "Asia/Shanghai",
            "Asia/Singapore",
            "Asia/Tokyo",
            "Australia/Melbourne",
            "Australia/Sydney",
            "Europe/Berlin",
            "Europe/Istanbul",
            "Europe/London",
            "Europe/Moscow",
            "Europe/Paris",
            "Europe/Rome",
            "Pacific/Auckland",
            "Pacific/Honolulu",
        ]


DISPLAY_TIMEZONE_OPTIONS: list[str] = _build_display_timezone_options()
DEFAULT_WORKSPACE_ROOT = "~/.k41-agent/workspaces"
DEFAULT_GITHUB_WORKSPACE_ROOT = "~/.k41-agent/github-workspaces"
BOOTSTRAP_CONFIG_KEYS = ("host", "port", "enable_web", "enable_api", "enable_dashboard", "tray.enabled", "tray.autostart")
BOOTSTRAP_BOOLEAN_CONFIG_KEYS = ("enable_web", "enable_api", "enable_dashboard", "tray.enabled", "tray.autostart")

LLM_FALLBACK_PROVIDER_KEY = "llm.fallback.provider"
LLM_FALLBACK_MODEL_KEY = "llm.fallback.model"
REPOSITORY_SKILLS_DIR_KEY = "skills.repository_dir"

# Platform-managed keys: App identity owned by the operator (env-first,
# operator YAML fallback, never DB/dashboard). These keys must never be
# written through the dashboard. User only connects personal accounts
# (GitHub App installation, Google OAuth tokens stored in dedicated tables).
# Self-host operators set the env vars below or config.yaml.
PLATFORM_MANAGED_KEYS: frozenset[str] = frozenset({
    "channels.github.app_id",
    "channels.github.app_slug",
    "channels.github.private_key",
    "channels.github.private_key_path",
    "channels.github.webhook_secret",
    "google_calendar.client_id",
    "google_calendar.client_secret",
    "google_calendar.redirect_uri",
})

PLATFORM_MANAGED_ENV_VARS: dict[str, str] = {
    "channels.github.app_id": "GITHUB_APP_ID",
    "channels.github.app_slug": "GITHUB_APP_SLUG",
    "channels.github.private_key": "GITHUB_APP_PRIVATE_KEY",
    "channels.github.private_key_path": "GITHUB_APP_PRIVATE_KEY_PATH",
    "channels.github.webhook_secret": "GITHUB_WEBHOOK_SECRET",
    "google_calendar.client_id": "GOOGLE_CALENDAR_CLIENT_ID",
    "google_calendar.client_secret": "GOOGLE_CALENDAR_CLIENT_SECRET",
    "google_calendar.redirect_uri": "GOOGLE_CALENDAR_REDIRECT_URI",
}


def is_platform_managed_key(key: str) -> bool:
    """Check whether a key is operator-owned (env-first, YAML fallback, never DB/dashboard)."""
    return key in PLATFORM_MANAGED_KEYS

# Runtime configuration key patterns
# These patterns define which keys can be updated at runtime
RUNTIME_KEY_PATTERNS = [
    r"^notifications\.(timeout_minutes|dashboard_notify_delay_seconds|fallback_prompt|dashboard_base_url|recipient_identity_ids|events)$",
    r"^web\.connections\.[A-Za-z0-9_-]+\.(type|api_key|cse_id|base_url)$",
    r"^web\.defaults\.(google|tavily|firecrawl|brave|bing)$",
    r"^tools\.(permission_mode|permissions|shell|storage_root)$",
    r"^(host|port|enable_web|enable_api|enable_dashboard|tray\.enabled|tray\.autostart)$",
    r"^browser\.(executable_path|storage_root|idle_ttl_seconds|handoff_timeout_seconds|max_sessions_per_owner|max_tabs_per_session|operation_timeout_seconds|stream_quality|stream_max_width|stream_max_height)$",
    r"^channels\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$",
    r"^channels\.telegram\.(enabled|bot_token|default_agent|code_agent|research_agent|update_mode|webhook_url|webhook_secret)$",
    r"^channels\.discord\.(enabled|bot_token|default_agent|code_agent|research_agent)$",
    r"^channels\.zalo\.(enabled|bot_token|default_agent|code_agent|research_agent|update_mode|webhook_url|webhook_secret)$",
    r"^channels\.github\.(enabled|default_agent|trigger_label|mention_triggers)$",
    r"^llm\.default_model$",
    r"^llm\.model_pools\.[a-z0-9][a-z0-9_-]{0,63}$",
    rf"^{re.escape(LLM_FALLBACK_PROVIDER_KEY)}$",
    rf"^{re.escape(LLM_FALLBACK_MODEL_KEY)}$",
    r"^llm\.providers\.[A-Za-z0-9_-]+\.(provider|type|catalog_id|api_key|base_url|default_model|models|temperature|enabled|extra_body|model_profiles)$",
    r"^tools\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$",
    r"^mcp\.servers\.[A-Za-z0-9_-]+\.(transport|command|args|url|enabled)$",
    r"^mcp\.servers\.[A-Za-z0-9_-]+\.env\.[A-Za-z0-9_-]+$",
    r"^mcp\.servers\.[A-Za-z0-9_-]+\.headers\.[A-Za-z0-9_-]+$",
    r"^workspace\.root$",
    r"^workspace\.github\.root$",
    r"^workspace\.project_storage_root$",
    r"^git\.(commit_attribution|bot_email)$",
    r"^workspace\.daytona\.(enabled|api_key|default_root|target|image|cpu|memory|disk|language|auto_stop_minutes|auto_archive_days|sweeper_interval_seconds|start_timeout_seconds|stop_timeout_seconds|sandbox_auto_stop_minutes|sandbox_auto_archive_minutes|sandbox_auto_delete_minutes|ephemeral|network_block_all|network_allow_list)$",
    r"^workspace\.modal\.(enabled|token_id|token_secret|app_name|default_root|image|sandbox_timeout_seconds|idle_timeout_seconds)$",
    r"^workspace\.instabox\.(enabled|api_key|api_url|workspace_root|template|snapshot_id|org_id|vcpus|mem_mib|auto_suspend_after_seconds|max_machines_per_thread)$",
    r"^google_calendar\.enabled$",
    r"^skills\.(repository_dir|additional_roots|disabled_ids|max_files|max_bytes|max_file_bytes|local_execution_mode|cache_root)$",
    r"^database\.url$",
    rf"^{re.escape(DISPLAY_TIMEZONE_CONFIG_KEY)}$",
    rf"^{re.escape(TERMINAL_TWO_LINE_PROMPT_KEY)}$",
    r"^recursion_limit$",
    r"^workflow\.(max_repeated_failures|max_tool_calls|max_tokens|timeout_seconds)$",
    r"^decision\.(model|timeout|max_retries|default_provider|migration_version)$",
    r"^decision\.providers\.[A-Za-z0-9_-]+\.[A-Za-z0-9_]+$",
    r"^decision\.cloudflare\.(account_id|api_token|base_url)$",
    r"^decision\.router\.(mode|threshold|log_telemetry|llm_model)$",
]

DATABASE_RUNTIME_KEY_PATTERNS = [
    r"^notifications\.(timeout_minutes|dashboard_notify_delay_seconds|fallback_prompt|dashboard_base_url|recipient_identity_ids|events)$",
    r"^llm\.model_pools\.[a-z0-9][a-z0-9_-]{0,63}$",
    r"^web\.migration_version$",
    r"^web\.connections\.[A-Za-z0-9_-]+\.(type|api_key|cse_id|base_url)$",
    r"^web\.defaults\.(google|tavily|firecrawl|brave|bing)$",
    r"^tools\.(permission_mode|permissions|shell|storage_root)$",
    r"^browser\.(executable_path|storage_root|idle_ttl_seconds|handoff_timeout_seconds|max_sessions_per_owner|max_tabs_per_session|operation_timeout_seconds|stream_quality|stream_max_width|stream_max_height)$",
    r"^channels\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$",
    r"^channels\.telegram\.(enabled|bot_token|default_agent|code_agent|research_agent|update_mode|webhook_url|webhook_secret)$",
    r"^channels\.discord\.(enabled|bot_token|default_agent|code_agent|research_agent)$",
    r"^channels\.zalo\.(enabled|bot_token|default_agent|code_agent|research_agent|update_mode|webhook_url|webhook_secret)$",
    r"^channels\.github\.(enabled|default_agent|trigger_label|mention_triggers)$",
    r"^llm\.default_model$",
    rf"^{re.escape(LLM_FALLBACK_PROVIDER_KEY)}$",
    rf"^{re.escape(LLM_FALLBACK_MODEL_KEY)}$",
    r"^llm\.providers\.[A-Za-z0-9_-]+\.(provider|type|catalog_id|api_key|base_url|default_model|models|temperature|enabled|extra_body|model_profiles)$",
    r"^tools\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$",
    r"^mcp\.servers\.[A-Za-z0-9_-]+\.(transport|command|args|url|enabled)$",
    r"^mcp\.servers\.[A-Za-z0-9_-]+\.env\.[A-Za-z0-9_-]+$",
    r"^mcp\.servers\.[A-Za-z0-9_-]+\.headers\.[A-Za-z0-9_-]+$",
    r"^workspace\.root$",
    r"^workspace\.github\.root$",
    r"^workspace\.project_storage_root$",
    r"^git\.(commit_attribution|bot_email)$",
    r"^workspace\.daytona\.(enabled|api_key|default_root|target|image|cpu|memory|disk|language|auto_stop_minutes|auto_archive_days|sweeper_interval_seconds|start_timeout_seconds|stop_timeout_seconds|sandbox_auto_stop_minutes|sandbox_auto_archive_minutes|sandbox_auto_delete_minutes|ephemeral|network_block_all|network_allow_list)$",
    r"^workspace\.modal\.(enabled|token_id|token_secret|app_name|default_root|image|sandbox_timeout_seconds|idle_timeout_seconds)$",
    r"^workspace\.instabox\.(enabled|api_key|api_url|workspace_root|template|snapshot_id|org_id|vcpus|mem_mib|auto_suspend_after_seconds|max_machines_per_thread)$",
    r"^google_calendar\.enabled$",
    r"^skills\.(repository_dir|additional_roots|disabled_ids|max_files|max_bytes|max_file_bytes|local_execution_mode|cache_root)$",
    rf"^{re.escape(DISPLAY_TIMEZONE_CONFIG_KEY)}$",
    rf"^{re.escape(TERMINAL_TWO_LINE_PROMPT_KEY)}$",
    r"^recursion_limit$",
    r"^workflow\.(max_repeated_failures|max_tool_calls|max_tokens|timeout_seconds)$",
    r"^decision\.(model|timeout|max_retries|default_provider|migration_version)$",
    r"^decision\.providers\.[A-Za-z0-9_-]+\.[A-Za-z0-9_]+$",
    r"^decision\.cloudflare\.(account_id|api_token|base_url)$",
    r"^decision\.router\.(mode|threshold|log_telemetry|llm_model)$",
]

SENSITIVE_RUNTIME_KEY_PATTERNS = [
    r"^web\.connections\.[A-Za-z0-9_-]+\.api_key$",
    r"^channels\.[A-Za-z0-9_-]+\.(bot_token|token|api_token|api_key|secret|client_secret|webhook_secret|private_key)$",
    r"^channels\.telegram\.(bot_token|webhook_secret)$",
    r"^channels\.discord\.bot_token$",
    r"^channels\.zalo\.(bot_token|webhook_secret)$",
    r"^llm\.providers\.[A-Za-z0-9_-]+\.api_key$",
    r"^tools\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*(api_key|token|secret|password)[A-Za-z0-9_-]*$",
    r"^mcp\.servers\.[A-Za-z0-9_-]+\.env\.[A-Za-z0-9_-]+$",
    r"^mcp\.servers\.[A-Za-z0-9_-]+\.headers\.[A-Za-z0-9_-]+$",
    r"^workspace\.daytona\.api_key$",
    r"^workspace\.modal\.(token_id|token_secret)$",
    r"^workspace\.instabox\.api_key$",
    r"^decision\.cloudflare\.api_token$",
    r"^decision\.providers\.[A-Za-z0-9_-]+\.[A-Za-z0-9_]*(api_key|token|secret|password)[A-Za-z0-9_]*$",
]


def is_runtime_key(key: str) -> bool:
    """Check if a key is a valid runtime configuration key."""
    if key in PLATFORM_MANAGED_KEYS:
        return False
    return any(re.match(pattern, key) for pattern in RUNTIME_KEY_PATTERNS)


def is_database_runtime_key(key: str) -> bool:
    """Check whether a runtime key is owned by the database source."""
    if key in PLATFORM_MANAGED_KEYS:
        return False
    return any(re.match(pattern, key) for pattern in DATABASE_RUNTIME_KEY_PATTERNS)


def is_sensitive_runtime_key(key: str) -> bool:
    """Check whether a runtime key should be encrypted at rest."""
    if key.startswith("decision.providers."):
        from agent.shared.config.decision_providers import DECISION_PROVIDERS
        parts = key.split(".")
        if len(parts) == 4 and any(field["name"] == parts[3] and field["input_type"] == "password"
                                 for definition in DECISION_PROVIDERS.values() for field in definition["fields"]):
            return True
    return any(re.match(pattern, key) for pattern in SENSITIVE_RUNTIME_KEY_PATTERNS)


# Expand patterns into valid runtime keys for iteration
def _expand_runtime_keys() -> set[str]:
    """Expand patterns into a set of all valid runtime keys."""
    keys: set[str] = set()
    keys.update(BOOTSTRAP_CONFIG_KEYS)
    for prop in (
        "enabled",
        "bot_token",
        "default_agent",
        "code_agent",
        "research_agent",
        "update_mode",
        "webhook_url",
        "webhook_secret",
    ):
        keys.add(f"channels.telegram.{prop}")
    keys.add("channels.telegram.context_trim_threshold")
    for prop in (
        "enabled",
        "bot_token",
        "default_agent",
        "code_agent",
        "research_agent",
    ):
        keys.add(f"channels.discord.{prop}")
    keys.add("channels.discord.context_trim_threshold")
    for prop in (
        "enabled",
        "bot_token",
        "default_agent",
        "code_agent",
        "research_agent",
        "update_mode",
        "webhook_url",
        "webhook_secret",
    ):
        keys.add(f"channels.zalo.{prop}")
    keys.add("channels.zalo.context_trim_threshold")
    for prop in (
        "enabled",
        "default_agent",
        "trigger_label",
        "mention_triggers",
    ):
        keys.add(f"channels.github.{prop}")
    keys.add("llm.default_model")
    keys.add(LLM_FALLBACK_PROVIDER_KEY)
    keys.add(LLM_FALLBACK_MODEL_KEY)
    keys.add("database.url")
    keys.update({GIT_COMMIT_ATTRIBUTION_KEY, GIT_BOT_EMAIL_KEY})
    keys.add("workspace.root")
    keys.add("workspace.project_storage_root")
    keys.add("workspace.github.root")
    keys.add("workspace.daytona.enabled")
    keys.add("workspace.daytona.api_key")
    keys.add("workspace.daytona.default_root")
    keys.add("workspace.daytona.target")
    keys.add("workspace.daytona.image")
    keys.add("workspace.daytona.cpu")
    keys.add("workspace.daytona.memory")
    keys.add("workspace.daytona.disk")
    keys.add("workspace.daytona.language")
    keys.add("workspace.daytona.auto_stop_minutes")
    keys.add("workspace.daytona.auto_archive_days")
    keys.add("workspace.daytona.sweeper_interval_seconds")
    keys.add("workspace.daytona.start_timeout_seconds")
    keys.add("workspace.daytona.stop_timeout_seconds")
    keys.add("workspace.daytona.sandbox_auto_stop_minutes")
    keys.add("workspace.daytona.sandbox_auto_archive_minutes")
    keys.add("workspace.daytona.sandbox_auto_delete_minutes")
    keys.add("workspace.daytona.ephemeral")
    keys.add("workspace.daytona.network_block_all")
    keys.add("workspace.daytona.network_allow_list")
    keys.add("workspace.modal.enabled")
    keys.add("workspace.modal.token_id")
    keys.add("workspace.modal.token_secret")
    keys.add("workspace.modal.app_name")
    keys.add("workspace.modal.default_root")
    keys.add("workspace.modal.image")
    keys.add("workspace.modal.sandbox_timeout_seconds")
    keys.add("workspace.modal.idle_timeout_seconds")
    keys.add("workspace.instabox.enabled")
    keys.add("workspace.instabox.api_key")
    keys.add("workspace.instabox.api_url")
    keys.add("workspace.instabox.workspace_root")
    keys.add("workspace.instabox.template")
    keys.add("workspace.instabox.snapshot_id")
    keys.add("workspace.instabox.org_id")
    keys.add("workspace.instabox.vcpus")
    keys.add("workspace.instabox.mem_mib")
    keys.add("workspace.instabox.auto_suspend_after_seconds")
    keys.add("workspace.instabox.max_machines_per_thread")
    keys.add(REPOSITORY_SKILLS_DIR_KEY)
    keys.update({"skills.additional_roots", "skills.disabled_ids", "skills.max_files", "skills.max_bytes", "skills.max_file_bytes",
                 "skills.local_execution_mode", "skills.cache_root"})
    keys.add("slash_commands.additional_roots")
    keys.add(DISPLAY_TIMEZONE_CONFIG_KEY)
    keys.add(TERMINAL_TWO_LINE_PROMPT_KEY)
    keys.add("recursion_limit")
    keys.update({"workflow.max_repeated_failures", "workflow.max_tool_calls",
                 "workflow.max_tokens", "workflow.timeout_seconds"})
    keys.update({"tools.permission_mode", "tools.permissions", "tools.shell", "tools.storage_root"})
    keys.update({"browser.executable_path", "browser.storage_root", "browser.idle_ttl_seconds", "browser.operation_timeout_seconds"})
    keys.update({"browser.handoff_timeout_seconds", "browser.max_sessions_per_owner", "browser.max_tabs_per_session"})
    keys.update({"browser.stream_quality", "browser.stream_max_width", "browser.stream_max_height"})
    keys.add("google_calendar.enabled")
    keys.add("decision.router.mode")
    keys.add("decision.router.llm_model")
    keys.add("decision.router.threshold")
    keys.add("decision.router.log_telemetry")
    keys.add("decision.model")
    keys.add("decision.timeout")
    keys.add("decision.max_retries")
    keys.add("decision.cloudflare.account_id")
    keys.add("decision.cloudflare.api_token")
    keys.add("decision.cloudflare.base_url")
    return keys


KNOWN_RUNTIME_KEYS: set[str] = _expand_runtime_keys()

# Default configuration values
DEFAULT_CONFIG: dict[str, Any] = {
    GIT_COMMIT_ATTRIBUTION_KEY: DEFAULT_GIT_COMMIT_ATTRIBUTION,
    GIT_BOT_EMAIL_KEY: DEFAULT_GIT_BOT_EMAIL,
    "browser.executable_path": "",
    "browser.storage_root": "",
    "browser.idle_ttl_seconds": 600,
    "browser.handoff_timeout_seconds": 1800,
    "browser.max_sessions_per_owner": 16,
    "browser.max_tabs_per_session": 16,
    "browser.operation_timeout_seconds": 75,
    "browser.stream_quality": 50,
    "browser.stream_max_width": 1280,
    "browser.stream_max_height": 720,
    "tools.permission_mode": "auto",
    "tools.permissions": [],
    "tools.shell": None,
    "tools.storage_root": None,
    # Server configuration
    "host": "127.0.0.1",
    "port": 4141,
    "enable_web": True,
    "enable_api": True,
    "enable_dashboard": True,
    # Database: Empty by default, will use SQLite if not set
    "database.url": "",
    # LLM provider configuration
    "llm.default_model": "",
    # Channel integrations
    "channels.telegram.context_trim_threshold": 50_000,
    "channels.telegram.enabled": True,
    "channels.telegram.bot_token": "",
    "channels.telegram.default_agent": "",
    "channels.telegram.code_agent": "",
    "channels.telegram.research_agent": "",
    "channels.telegram.update_mode": "polling",
    "channels.telegram.webhook_url": "",
    "channels.telegram.webhook_secret": "",
    "channels.discord.context_trim_threshold": 50_000,
    "channels.discord.enabled": True,
    "channels.discord.bot_token": "",
    "channels.discord.default_agent": "",
    "channels.discord.code_agent": "",
    "channels.discord.research_agent": "",
    "channels.zalo.context_trim_threshold": 50_000,
    "channels.zalo.enabled": True,
    "channels.zalo.bot_token": "",
    "channels.zalo.default_agent": "",
    "channels.zalo.code_agent": "",
    "channels.zalo.research_agent": "",
    "channels.zalo.update_mode": "polling",
    "channels.zalo.webhook_url": "",
    "channels.zalo.webhook_secret": "",
    "channels.github.enabled": False,
    "channels.github.default_agent": "",
    "channels.github.trigger_label": "k41-agent",
    "channels.github.mention_triggers": "@k41-agent,/k41",
    # Security
    "persistence.allow_any_path": False,
    "workspace.root": DEFAULT_WORKSPACE_ROOT,
    "workspace.project_storage_root": None,
    "workspace.github.root": DEFAULT_GITHUB_WORKSPACE_ROOT,
    "workspace.daytona.enabled": False,
    "workspace.daytona.api_key": "",
    "workspace.daytona.default_root": "workspace",
    "workspace.daytona.target": "",
    "workspace.daytona.image": "",
    "workspace.daytona.cpu": 0,
    "workspace.daytona.memory": 0,
    "workspace.daytona.disk": 0,
    "workspace.daytona.language": "python",
    "workspace.daytona.auto_stop_minutes": 30,
    "workspace.daytona.auto_archive_days": 7,
    "workspace.daytona.sweeper_interval_seconds": 60,
    "workspace.daytona.start_timeout_seconds": 120,
    "workspace.daytona.stop_timeout_seconds": 60,
    "workspace.daytona.sandbox_auto_stop_minutes": 15,
    "workspace.daytona.sandbox_auto_archive_minutes": 10080,
    "workspace.daytona.sandbox_auto_delete_minutes": -1,
    "workspace.daytona.ephemeral": False,
    "workspace.daytona.network_block_all": False,
    "workspace.daytona.network_allow_list": "",
    "workspace.modal.enabled": False,
    "workspace.modal.token_id": "",
    "workspace.modal.token_secret": "",
    "workspace.modal.app_name": "k41-agent-sandboxes",
    "workspace.modal.default_root": "/workspace",
    "workspace.modal.image": "python:3.13-slim",
    "workspace.modal.sandbox_timeout_seconds": 3600,
    "workspace.modal.idle_timeout_seconds": 900,
    "workspace.instabox.enabled": False,
    "workspace.instabox.api_key": "",
    "workspace.instabox.api_url": "https://api.instabox.sh",
    "workspace.instabox.workspace_root": "/data/home/workspace",
    "workspace.instabox.template": "agent-browser",
    "workspace.instabox.snapshot_id": "",
    "workspace.instabox.org_id": "",
    "workspace.instabox.vcpus": 0,
    "workspace.instabox.mem_mib": 0,
    "workspace.instabox.auto_suspend_after_seconds": 0,
    "workspace.instabox.max_machines_per_thread": 2,
    REPOSITORY_SKILLS_DIR_KEY: ".agent/skills",
    "skills.additional_roots": [],
    "slash_commands.additional_roots": [],
    "skills.disabled_ids": [],
    "skills.max_files": 10_000,
    "skills.max_bytes": 128 * 1024 * 1024,
    "skills.max_file_bytes": 64 * 1024 * 1024,
    "skills.local_execution_mode": "snapshot",
    "skills.cache_root": "",
    DISPLAY_TIMEZONE_CONFIG_KEY: DEFAULT_DISPLAY_TIMEZONE,
    TERMINAL_TWO_LINE_PROMPT_KEY: False,
    "google_calendar.enabled": True,
    "security.jwt_secret": "",
    "recursion_limit": 1000,
    "workflow.max_repeated_failures": 3,
    "workflow.max_tool_calls": 0,
    "workflow.max_tokens": 0,
    "workflow.timeout_seconds": 0,
    "subagents.max_concurrency": 8,
    "subagents.max_concurrency_per_thread": 4,
    "subagents.run_timeout_seconds": 0,
    "tray.enabled": True,
    "tray.autostart": False,
    # Decision model configuration
    "decision.router.mode": "cascade",
    "decision.router.llm_model": "",
    "decision.router.threshold": 0.75,
    "decision.router.log_telemetry": True,
    "decision.default_provider": "",
    "decision.model": "@cf/cloudflare/clef-flash",
    "decision.timeout": 5.0,
    "decision.max_retries": 2,
    "decision.cloudflare.account_id": "",
    "decision.cloudflare.api_token": "",
    "decision.cloudflare.base_url": "https://api.cloudflare.com/client/v4",
}


# Metadata for settings - used by dashboard to render appropriate input types
SETTING_METADATA: dict[str, dict[str, Any]] = {
    "browser.stream_quality": {
        "type": "number", "category": "browser", "label": "Live image quality",
        "description": "JPEG quality for the live viewer. Slow connections reduce the frame rate, not image quality.",
        "min": 1, "max": 100, "step": 1,
    },
    "browser.stream_max_width": {
        "type": "number", "category": "browser", "label": "Maximum live image width",
        "description": "Maximum captured width in pixels. Smaller viewer areas request smaller images.",
        "min": 1, "max": 8192, "step": 1,
    },
    "browser.stream_max_height": {
        "type": "number", "category": "browser", "label": "Maximum live image height",
        "description": "Maximum captured height in pixels. Larger viewer areas scale the image locally.",
        "min": 1, "max": 8192, "step": 1,
    },
    "browser.executable_path": {
        "type": "text", "category": "browser", "label": "Chrome executable",
        "description": "Optional Chrome or Chromium executable. Empty uses automatic discovery; applies to new sessions.",
    },
    "browser.storage_root": {
        "type": "text", "category": "browser", "label": "Browser storage root",
        "description": "Private browser profiles and images, outside project workspaces. Empty uses ~/.k41-agent/browser.",
        "restart_required": True,
    },
    "browser.idle_ttl_seconds": {
        "type": "number", "category": "browser", "label": "Browser idle timeout (seconds)",
        "description": "Close inactive browsers while preserving login profiles. Viewing frames does not reset the timer.",
        "min": 1, "step": 1,
    },
    "browser.operation_timeout_seconds": {
        "type": "number", "category": "browser", "label": "Browser operation timeout (seconds)",
        "description": "Close a browser if an operation exceeds this limit. Lower values are raised to 75, because a single run already stops at 60 seconds without closing the browser. Inspect the page before retrying an interrupted action.",
        "min": 75, "max": 300, "step": 1,
    },
    "browser.handoff_timeout_seconds": {
        "type": "number", "category": "browser", "label": "Human handoff timeout (seconds)",
        "description": "Fallback deadline for handoffs outside the server notification runtime. "
                       "Server handoffs use the response timeout in Notifications.",
        "min": 1, "step": 1,
    },
    "browser.max_sessions_per_owner": {
        "type": "number", "category": "browser", "label": "Maximum browser sessions per account",
        "description": "Evict the oldest idle session when full. Active tasks and pending human handoffs are protected.",
        "min": 1, "step": 1,
    },
    "browser.max_tabs_per_session": {
        "type": "number", "category": "browser", "label": "Maximum tabs per browser session",
        "description": "Applies to new sessions. Extra popups are closed; opening additional tabs reports a capacity error.",
        "min": 1, "step": 1,
    },
    "channels.zalo.context_trim_threshold": {
        "type": "number", "category": "channels", "label": "Context Trim Threshold (tokens)",
        "description": "Channel history token budget applied once per turn, after compaction.",
        "min": 1, "step": 1,
    },
    "channels.discord.context_trim_threshold": {
        "type": "number", "category": "channels", "label": "Context Trim Threshold (tokens)",
        "description": "Channel history token budget applied once per turn, after compaction.",
        "min": 1, "step": 1,
    },
    "channels.telegram.context_trim_threshold": {
        "type": "number", "category": "channels", "label": "Context Trim Threshold (tokens)",
        "description": "Channel history token budget applied once per turn, after compaction.",
        "min": 1, "step": 1,
    },
    "tools.permission_mode": {
        "type": "select", "category": "tools", "label": "Permission mode",
        "description": "Default tool approval policy. Agent cards and conversations can override it.",
        "options": ["ask", "auto", "full_access"], "default": "auto",
    },
    "tools.permissions": {
        "type": "json", "category": "tools", "label": "Global tool permissions",
        "description": "Ordered JSON rules with action, resource and effect (allow/ask/deny). Deny always wins; otherwise the last match wins. Agents may replace this list.",
        "default": [],
    },
    "tools.shell": {
        "type": "text", "category": "tools", "label": "Local shell",
        "description": "Shell executable or path. Empty uses the platform default.",
        "restart_required": True,
    },
    "tools.storage_root": {
        "type": "text", "category": "tools", "label": "Tool output storage root",
        "description": "Directory for database-scoped coding artifacts. Empty uses ~/.k41-agent/coding-v2.",
        "restart_required": True,
    },
    # Bootstrap settings
    "host": {
        "type": "text",
        "description": "Server bind host. Restart required to apply changes.",
        "category": "bootstrap",
        "label": "Host",
        "restart_required": True,
    },
    "port": {
        "type": "number",
        "description": "Server bind port. Restart required to apply changes.",
        "category": "bootstrap",
        "label": "Port",
        "min": 1,
        "max": 65535,
        "step": 1,
        "restart_required": True,
    },
    "enable_web": {
        "type": "boolean",
        "description": "Enable HTTP web delivery. Restart required to apply changes.",
        "category": "bootstrap",
        "label": "Enable Web",
        "restart_required": True,
    },
    "enable_api": {
        "type": "boolean",
        "description": "Enable API delivery. Restart required to apply changes.",
        "category": "bootstrap",
        "label": "Enable API",
        "restart_required": True,
    },
    "enable_dashboard": {
        "type": "boolean",
        "description": "Enable the dashboard UI. Restart required to apply changes.",
        "category": "bootstrap",
        "label": "Enable Dashboard",
        "restart_required": True,
    },
    "tray.enabled": {
        "type": "boolean",
        "description": "Enable system tray icon. Restart required to apply changes.",
        "category": "bootstrap",
        "label": "System Tray Enabled",
        "restart_required": True,
    },
    "tray.autostart": {
        "type": "boolean",
        "description": "Automatically start tray on system login. Restart required to apply changes.",
        "category": "bootstrap",
        "label": "Autostart on Login",
        "restart_required": True,
    },
    # Workspace settings
    GIT_COMMIT_ATTRIBUTION_KEY: {
        "type": "select",
        "category": "git",
        "label": "Commit attribution",
        "description": "Default attribution for Chat workspace commits. The Git author comes from the workspace.",
        "options": [
            {"value": "user_only", "label": "User only"},
            {"value": "user_and_bot", "label": "User + bot"},
        ],
    },
    GIT_BOT_EMAIL_KEY: {
        "type": "text",
        "category": "git",
        "label": "Bot co-author email",
        "description": "Email recorded for Kai Agent. Use the bot account's GitHub email to link its profile on GitHub.",
    },
    "workspace.project_storage_root": {
        "type": "text", "category": "workspace", "label": "Project Storage Root",
        "description": "Durable project file storage outside repositories (defaults to ~/.k41-agent/project-storage)",
        "restart_required": True,
    },
    "workspace.root": {
        "type": "text",
        "description": "Root directory for local workspaces (supports ~)",
        "category": "workspace",
        "label": "Workspace Root",
    },
    "workspace.github.root": {
        "type": "text",
        "description": "Root directory for GitHub repository checkouts managed by the agent (supports ~)",
        "category": "workspace",
        "label": "GitHub Workspace Root",
    },
    "workspace.daytona.enabled": {
        "type": "boolean",
        "description": "Enable Daytona sandbox workspaces.",
        "category": "workspace",
        "label": "Daytona Enabled",
    },
    "workspace.daytona.api_key": {
        "type": "password",
        "description": "Daytona API key used to create and attach sandbox workspaces.",
        "category": "workspace",
        "label": "Daytona API Key",
    },
    "workspace.daytona.default_root": {
        "type": "text",
        "description": "Default root directory inside Daytona sandboxes.",
        "category": "workspace",
        "label": "Daytona Default Root",
    },
    "workspace.daytona.auto_stop_minutes": {
        "type": "number",
        "description": "Stop idle Daytona sandboxes after this many minutes. Use 0 to disable.",
        "category": "workspace",
        "label": "Daytona Auto Stop Minutes",
        "min": 0,
        "step": 1,
    },
    "workspace.daytona.auto_archive_days": {
        "type": "number",
        "description": "Archive stopped Daytona sandboxes after this many idle days. Use 0 to disable.",
        "category": "workspace",
        "label": "Daytona Auto Archive Days",
        "min": 0,
        "step": 1,
    },
    "workspace.daytona.sweeper_interval_seconds": {
        "type": "number",
        "description": "Interval in seconds for the Daytona lifecycle sweeper.",
        "category": "workspace",
        "label": "Daytona Sweeper Interval Seconds",
        "min": 30,
        "step": 1,
    },
    "workspace.daytona.start_timeout_seconds": {
        "type": "number",
        "description": "Maximum seconds to wait when starting a Daytona sandbox.",
        "category": "workspace",
        "label": "Daytona Start Timeout Seconds",
        "min": 1,
        "step": 1,
    },
    "workspace.daytona.stop_timeout_seconds": {
        "type": "number",
        "description": "Maximum seconds to wait when stopping a Daytona sandbox.",
        "category": "workspace",
        "label": "Daytona Stop Timeout Seconds",
        "min": 1,
        "step": 1,
    },
    "workspace.daytona.target": {
        "type": "text",
        "description": "Target runner region for new sandboxes (e.g. us-east-1). Leave empty for default.",
        "category": "workspace",
        "label": "Daytona Target Region",
    },
    "workspace.daytona.image": {
        "type": "text",
        "description": "Docker image for new sandboxes (e.g. python:3.12-slim). Leave empty for Daytona default.",
        "category": "workspace",
        "label": "Daytona Image",
    },
    "workspace.daytona.cpu": {
        "type": "number",
        "description": "CPU cores for new sandboxes (1-4). Use 0 for Daytona default (1).",
        "category": "workspace",
        "label": "Daytona CPU Cores",
        "min": 0,
        "max": 4,
        "step": 1,
    },
    "workspace.daytona.memory": {
        "type": "number",
        "description": "Memory in GiB for new sandboxes (1-8). Use 0 for Daytona default (1).",
        "category": "workspace",
        "label": "Daytona Memory GiB",
        "min": 0,
        "max": 8,
        "step": 1,
    },
    "workspace.daytona.disk": {
        "type": "number",
        "description": "Disk space in GiB for new sandboxes (1-10). Use 0 for Daytona default (3).",
        "category": "workspace",
        "label": "Daytona Disk GiB",
        "min": 0,
        "max": 10,
        "step": 1,
    },
    "workspace.daytona.language": {
        "type": "text",
        "description": "Runtime language for new sandboxes: python, typescript, or javascript.",
        "category": "workspace",
        "label": "Daytona Language",
    },
    "workspace.daytona.sandbox_auto_stop_minutes": {
        "type": "number",
        "description": "Auto-stop interval on Daytona platform (minutes). Use 0 to disable. Default 15.",
        "category": "workspace",
        "label": "Daytona Platform Auto-Stop",
        "min": 0,
        "step": 1,
    },
    "workspace.daytona.sandbox_auto_archive_minutes": {
        "type": "number",
        "description": "Auto-archive interval on Daytona platform (minutes). Use 0 for max (30 days). Default 7 days.",
        "category": "workspace",
        "label": "Daytona Platform Auto-Archive",
        "min": 0,
        "step": 1,
    },
    "workspace.daytona.sandbox_auto_delete_minutes": {
        "type": "number",
        "description": "Auto-delete interval on Daytona platform (minutes). Use -1 to disable. Default disabled.",
        "category": "workspace",
        "label": "Daytona Platform Auto-Delete",
        "min": -1,
        "step": 1,
    },
    "workspace.daytona.ephemeral": {
        "type": "boolean",
        "description": "Create ephemeral sandboxes that auto-delete when stopped.",
        "category": "workspace",
        "label": "Daytona Ephemeral",
    },
    "workspace.daytona.network_block_all": {
        "type": "boolean",
        "description": "Block all outbound network access for new sandboxes.",
        "category": "workspace",
        "label": "Daytona Block All Network",
    },
    "workspace.daytona.network_allow_list": {
        "type": "text",
        "description": "Comma-separated CIDR list for allowed outbound network (e.g. 10.0.0.0/8,172.16.0.0/12).",
        "category": "workspace",
        "label": "Daytona Network Allow List",
    },
    "workspace.modal.enabled": {
        "type": "boolean",
        "description": "Enable Modal sandbox workspaces.",
        "category": "workspace",
        "label": "Modal Enabled",
    },
    "workspace.modal.token_id": {
        "type": "password",
        "description": "Modal token ID. Leave empty to use the Modal SDK default credentials.",
        "category": "workspace",
        "label": "Modal Token ID",
    },
    "workspace.modal.token_secret": {
        "type": "password",
        "description": "Modal token secret. Leave empty to use the Modal SDK default credentials.",
        "category": "workspace",
        "label": "Modal Token Secret",
    },
    "workspace.modal.app_name": {
        "type": "text",
        "description": "Modal App name used to create sandbox workspaces.",
        "category": "workspace",
        "label": "Modal App Name",
    },
    "workspace.modal.default_root": {
        "type": "text",
        "description": "Default root directory inside Modal sandboxes.",
        "category": "workspace",
        "label": "Modal Default Root",
    },
    "workspace.modal.image": {
        "type": "text",
        "description": "Container image used for new Modal sandboxes.",
        "category": "workspace",
        "label": "Modal Image",
    },
    "workspace.modal.sandbox_timeout_seconds": {
        "type": "number",
        "description": "Maximum lifetime in seconds for new Modal sandboxes.",
        "category": "workspace",
        "label": "Modal Sandbox Timeout Seconds",
        "min": 60,
        "max": 86400,
        "step": 1,
    },
    "workspace.modal.idle_timeout_seconds": {
        "type": "number",
        "description": "Terminate idle Modal sandboxes after this many seconds. Use 0 for Modal default behavior.",
        "category": "workspace",
        "label": "Modal Idle Timeout Seconds",
        "min": 0,
        "max": 86400,
        "step": 1,
    },
    "workspace.instabox.enabled": {
        "type": "boolean",
        "description": "Enable Instabox machine workspaces.",
        "category": "workspace",
        "label": "Instabox Enabled",
    },
    "workspace.instabox.api_key": {
        "type": "password",
        "description": "Instabox API key (ibk_...). Needs machines:read, machines:write, images:read, images:write and images:delete scopes.",
        "category": "workspace",
        "label": "Instabox API Key",
    },
    "workspace.instabox.api_url": {
        "type": "text",
        "description": "Instabox API base URL.",
        "category": "workspace",
        "label": "Instabox API URL",
    },
    "workspace.instabox.workspace_root": {
        "type": "text",
        "description": "Workspace directory inside Instabox machines.",
        "category": "workspace",
        "label": "Instabox Workspace Root",
    },
    "workspace.instabox.template": {
        "type": "text",
        "description": "Template for new machines. agent-browser includes a desktop.",
        "category": "workspace",
        "label": "Instabox Template",
    },
    "workspace.instabox.snapshot_id": {
        "type": "text",
        "description": "Default snapshot for new machines. When set, the template is not sent.",
        "category": "workspace",
        "label": "Instabox Default Snapshot",
    },
    "workspace.instabox.org_id": {
        "type": "text",
        "description": "Organization that owns new machines. Leave empty for the personal organization.",
        "category": "workspace",
        "label": "Instabox Organization ID",
    },
    "workspace.instabox.vcpus": {
        "type": "number",
        "description": "vCPUs for new machines, set together with memory. Use 0 for the Instabox default.",
        "category": "workspace",
        "label": "Instabox vCPUs",
        "min": 0,
        "max": 64,
        "step": 1,
    },
    "workspace.instabox.mem_mib": {
        "type": "number",
        "description": "Memory in MiB for new machines, set together with vCPUs. Use 0 for the Instabox default.",
        "category": "workspace",
        "label": "Instabox Memory MiB",
        "min": 0,
        "max": 262144,
        "step": 256,
    },
    "workspace.instabox.auto_suspend_after_seconds": {
        "type": "number",
        "description": "Pause idle machines after this many seconds. Use 0 for the Instabox default.",
        "category": "workspace",
        "label": "Instabox Auto Pause Seconds",
        "min": 0,
        "max": 604800,
        "step": 60,
    },
    "workspace.instabox.max_machines_per_thread": {
        "type": "number",
        "description": "Auxiliary machines an agent may keep per conversation. Use 0 to forbid agents from creating machines.",
        "category": "workspace",
        "label": "Instabox Machines per Conversation",
        "min": 0,
        "max": 20,
        "step": 1,
    },
    REPOSITORY_SKILLS_DIR_KEY: {
        "type": "text",
        "description": "Repository-relative directory for repo-local skills.",
        "category": "skills",
        "label": "Repository Skills Directory",
    },
    "skills.local_execution_mode": {
        "type": "select", "options": ["snapshot", "source"], "category": "skills",
        "label": "Local Skill Execution", "description": "Use shared pinned snapshots or live local sources without in-package dependency installation.",
    },
    "skills.cache_root": {
        "type": "text", "category": "skills", "label": "Local Skill Cache Directory",
        "description": "Optional short absolute path for shared execution copies; empty uses the managed user directory.",
    },
    # Channel settings
    "channels.telegram.enabled": {
        "type": "boolean",
        "description": "Enable Telegram channel integration",
        "category": "channels",
        "label": "Telegram Enabled",
    },
    "channels.telegram.bot_token": {
        "type": "password",
        "description": "Telegram bot token from @BotFather",
        "category": "channels",
        "label": "Telegram Bot Token",
    },
    "channels.telegram.default_agent": {
        "type": "select",
        "description": "Default agent for Telegram DM",
        "category": "channels",
        "label": "Telegram Default Agent",
    },
    "channels.telegram.code_agent": {
        "type": "select",
        "description": "Agent triggered by /code command",
        "category": "channels",
        "label": "Telegram Code Agent",
    },
    "channels.telegram.research_agent": {
        "type": "select",
        "description": "Agent triggered by /research command",
        "category": "channels",
        "label": "Telegram Research Agent",
    },
    "channels.telegram.update_mode": {
        "type": "select",
        "description": "Telegram update mode: polling or webhook",
        "category": "channels",
        "label": "Telegram Update Mode",
        "options": ["polling", "webhook"],
    },
    "channels.telegram.webhook_url": {
        "type": "url",
        "description": "Public HTTPS endpoint for Telegram webhook mode",
        "category": "channels",
        "label": "Telegram Webhook URL",
    },
    "channels.telegram.webhook_secret": {
        "type": "password",
        "description": "Secret token checked against Telegram webhook requests",
        "category": "channels",
        "label": "Telegram Webhook Secret",
    },
    "channels.discord.enabled": {
        "type": "boolean",
        "description": "Enable Discord channel integration",
        "category": "channels",
        "label": "Discord Enabled",
    },
    "channels.discord.bot_token": {
        "type": "password",
        "description": "Discord bot token from Developer Portal",
        "category": "channels",
        "label": "Discord Bot Token",
    },
    "channels.discord.default_agent": {
        "type": "select",
        "description": "Default agent for Discord DM",
        "category": "channels",
        "label": "Discord Default Agent",
    },
    "channels.discord.code_agent": {
        "type": "select",
        "description": "Agent triggered by /code command",
        "category": "channels",
        "label": "Discord Code Agent",
    },
    "channels.discord.research_agent": {
        "type": "select",
        "description": "Agent triggered by /research command",
        "category": "channels",
        "label": "Discord Research Agent",
    },
    "channels.zalo.enabled": {
        "type": "boolean",
        "description": "Enable Zalo channel integration",
        "category": "channels",
        "label": "Zalo Enabled",
    },
    "channels.zalo.bot_token": {
        "type": "password",
        "description": "Zalo bot token from Bot Platform",
        "category": "channels",
        "label": "Zalo Bot Token",
    },
    "channels.zalo.default_agent": {
        "type": "select",
        "description": "Default agent for Zalo DM",
        "category": "channels",
        "label": "Zalo Default Agent",
    },
    "channels.zalo.code_agent": {
        "type": "select",
        "description": "Agent triggered by /code command",
        "category": "channels",
        "label": "Zalo Code Agent",
    },
    "channels.zalo.research_agent": {
        "type": "select",
        "description": "Agent triggered by /research command",
        "category": "channels",
        "label": "Zalo Research Agent",
    },
    "channels.zalo.update_mode": {
        "type": "select",
        "description": "Zalo update mode: polling or webhook",
        "category": "channels",
        "label": "Zalo Update Mode",
        "options": ["polling", "webhook"],
    },
    "channels.zalo.webhook_url": {
        "type": "url",
        "description": "Public HTTPS endpoint for Zalo webhook mode",
        "category": "channels",
        "label": "Zalo Webhook URL",
    },
    "channels.zalo.webhook_secret": {
        "type": "password",
        "description": "Secret token checked against Zalo webhook requests",
        "category": "channels",
        "label": "Zalo Webhook Secret",
    },
    "channels.github.enabled": {
        "type": "boolean",
        "description": "Enable GitHub App webhook automation",
        "category": "channels",
        "label": "GitHub Enabled",
    },
    "channels.github.default_agent": {
        "type": "select",
        "description": "Default agent for GitHub repository automation",
        "category": "channels",
        "label": "GitHub Default Agent",
    },
    "channels.github.trigger_label": {
        "type": "text",
        "description": "Default issue label that triggers GitHub automation",
        "category": "channels",
        "label": "GitHub Trigger Label",
    },
    "channels.github.mention_triggers": {
        "type": "text",
        "description": "Comma-separated comment triggers for GitHub automation",
        "category": "channels",
        "label": "GitHub Mention Triggers",
    },
    # Google Calendar integration settings (single-account mode)
    "google_calendar.enabled": {
        "type": "boolean",
        "description": "Enable Google Calendar integration",
        "category": "integrations",
        "label": "Google Calendar Enabled",
    },
    # LLM settings
    "llm.default_model": {
        "type": "text",
        "description": "Default provider/model combination used as fallback or default for agentcards (e.g. gemini/gemma-4-31b-it)",
        "category": "llm",
        "label": "LLM Default Model",
    },
    LLM_FALLBACK_PROVIDER_KEY: {
        "type": "text",
        "description": "Provider name used when the agent's provider/model cannot be resolved (e.g. openai-main). Leave empty to disable.",
        "category": "llm",
        "label": "LLM Fallback Provider",
    },
    LLM_FALLBACK_MODEL_KEY: {
        "type": "text",
        "description": "Model name used together with the fallback provider. Leave empty to use the fallback provider's default model.",
        "category": "llm",
        "label": "LLM Fallback Model",
    },
    # Database settings
    "database.url": {
        "type": "url",
        "description": "Database connection URL (e.g., postgresql+asyncpg://user:password@host:5432/dbname)",
        "category": "database",
        "label": "Database URL",
    },
    # Display settings
    DISPLAY_TIMEZONE_CONFIG_KEY: {
        "type": "select",
        "description": "IANA timezone used to display dashboard timestamps (e.g. Asia/Bangkok)",
        "category": "preferences",
        "label": "Display Timezone",
        "options": DISPLAY_TIMEZONE_OPTIONS,
    },
    TERMINAL_TWO_LINE_PROMPT_KEY: {
        "type": "boolean",
        "description": "Show the current directory on its own line in new workspace terminals.",
        "category": "preferences",
        "label": "Two-line terminal prompt",
    },
    # Workflow execution settings
    "workflow.max_repeated_failures": {
        "type": "number", "category": "workflow", "min": 0, "step": 1,
        "label": "Repeated tool failures",
        "description": "Stop after this many identical failed batches in a row. Zero disables this limit.",
    },
    "workflow.max_tool_calls": {
        "type": "number", "category": "workflow", "min": 0, "step": 1,
        "label": "Tool calls per turn",
        "description": "Maximum tool calls across all batches in one agent turn. Zero disables this limit.",
    },
    "workflow.max_tokens": {
        "type": "number", "category": "workflow", "min": 0, "step": 1,
        "label": "Model tokens per turn",
        "description": "Stop starting new calls when cumulative model input and output reach this budget. Zero disables it.",
    },
    "workflow.timeout_seconds": {
        "type": "number", "category": "workflow", "min": 0, "step": 1,
        "label": "Agent timeout (seconds)",
        "description": "Limit active model and tool execution time per turn. Zero disables this limit.",
    },
    "recursion_limit": {
        "type": "number",
        "description": "Max recursion limit for LangGraph workflows",
        "category": "workflow",
        "label": "Recursion Limit",
        "min": 1,
        "max": 1000,
        "step": 1,
    },
    # Decision settings
    "decision.default_provider": {
        "type": "select",
        "description": "Shared Decision connection selected in Providers. Leave empty to use legacy or environment configuration.",
        "category": "decision",
        "label": "Decision Model",
    },
    "decision.router.llm_model": {
        "type": "select",
        "description": "LLM used for routing in llm_only, shadow, and cascade fallback. Leave empty to use the current agent model selection.",
        "category": "decision",
        "label": "Router LLM Model",
    },
    "decision.router.mode": {
        "type": "select",
        "options": ["llm_only", "clef_only", "shadow", "cascade"],
        "description": "Agent routing strategy using the selected decision provider and LLM. clef_only uses the selected decision provider directly.",
        "category": "decision",
        "label": "Router Decision Strategy",
    },
    "decision.router.threshold": {
        "type": "number",
        "min": 0.0,
        "max": 1.0,
        "step": 0.05,
        "description": "Confidence threshold to accept decision model fast-path routing.",
        "category": "decision",
        "label": "Cascade Confidence Threshold",
    },
    "decision.cloudflare.account_id": {
        "type": "text",
        "description": "Cloudflare account ID for Workers AI. Falls back to CLOUDFLARE_ACCOUNT_ID env.",
        "category": "decision",
        "label": "Cloudflare Account ID",
    },
    "decision.cloudflare.api_token": {
        "type": "password",
        "description": "Cloudflare API token for Workers AI. Falls back to CLOUDFLARE_API_TOKEN env.",
        "category": "decision",
        "label": "Cloudflare API Token",
    },
    "decision.cloudflare.base_url": {
        "type": "text",
        "description": "Cloudflare API base URL for Workers AI.",
        "category": "decision",
        "label": "Cloudflare Base URL",
    },
    "decision.model": {
        "type": "text",
        "description": "Decision model name on Cloudflare Workers AI.",
        "category": "decision",
        "label": "Decision Model",
    },
    "decision.timeout": {
        "type": "number",
        "min": 0.5,
        "max": 60.0,
        "step": 0.5,
        "description": "Timeout in seconds for decision model API requests.",
        "category": "decision",
        "label": "Decision Timeout (s)",
    },
    "decision.max_retries": {
        "type": "number",
        "min": 0,
        "max": 10,
        "step": 1,
        "description": "Maximum retry attempts for transient API failures or rate limits.",
        "category": "decision",
        "label": "Decision Max Retries",
    },
    "decision.router.log_telemetry": {
        "type": "boolean",
        "description": "Log detailed decision routing latency, confidence, and agreement telemetry.",
        "category": "decision",
        "label": "Log Routing Telemetry",
    },
}


# Default metadata for unknown keys - defined once to avoid GC pressure
_DEFAULT_META: dict[str, Any] = {
    "type": "text",
    "description": "",
    "category": "general",
    "label": "",
}

# Field order and metadata for provider settings.
# Order is derived from the dict to ensure consistency with _PROVIDER_SETTING_FIELD_META.
_PROVIDER_SETTING_FIELD_META: dict[str, dict[str, Any]] = {
    "provider": {
        "type": "text",
        "description": "Provider backend type (openai_compatible, google, anthropic, or chatgpt)",
        "label": "Provider Type",
    },
    "type": {
        "type": "text",
        "description": "Provider backend type alias",
        "label": "Provider Type",
    },
    "api_key": {
        "type": "password",
        "description": "API key for this provider",
        "label": "API Key",
    },
    "base_url": {
        "type": "url",
        "description": "Base URL for OpenAI-compatible provider",
        "label": "Base URL",
    },
    "default_model": {
        "type": "text",
        "description": "Default model for this provider",
        "label": "Default Model",
    },
    "models": {
        "type": "text",
        "description": "Selectable models for providers without model listing; saved as a list",
        "label": "Models",
    },
    "temperature": {
        "type": "number",
        "description": "Optional sampling temperature for supported models. Leave blank to use the model default.",
        "label": "Temperature",
        "min": 0,
        "max": 2,
        "step": 0.1,
    },
    "enabled": {
        "type": "boolean",
        "description": "Enable or disable this provider",
        "label": "Enabled",
    },
    "extra_body": {
        "type": "text",
        "description": "Extra JSON body parameters sent with every request (e.g. {\"thinking\":{\"type\":\"enabled\"}})",
        "label": "Extra Body (JSON)",
    },
    "model_profiles": {
        "type": "text",
        "description": "Context window and thinking settings for individual models.",
        "label": "Model Settings",
    },
}


def _split_provider_key(key: str) -> tuple[str, str] | None:
    """Parse "llm.providers.{name}.{field}" into (name, field)."""
    prefix = "llm.providers."
    if not key.startswith(prefix):
        return None
    remainder = key[len(prefix) :]
    if "." not in remainder:
        return None
    provider_name, field_name = remainder.split(".", 1)
    if not provider_name:
        return None
    return provider_name, field_name


def _provider_setting_metadata(key: str) -> dict[str, Any] | None:
    parsed = _split_provider_key(key)
    if parsed is None:
        return None
    provider_name, field_name = parsed

    base = _PROVIDER_SETTING_FIELD_META.get(field_name)
    if base is None:
        return {
            **_DEFAULT_META,
            "category": "llm",
            "description": "Provider-specific setting",
            "label": f"{provider_name}: {field_name}",
        }

    metadata: dict[str, Any] = {
        "type": base["type"],
        "description": base["description"],
        "category": "llm",
        "label": f"{provider_name}: {base['label']}",
    }
    for key_name in ("min", "max", "step"):
        if key_name in base:
            metadata[key_name] = base[key_name]
    return metadata


def _channel_setting_metadata(key: str) -> dict[str, Any] | None:
    try:
        from agent.modules.channels import get_channel_setting_field
    except Exception:
        return None

    field = get_channel_setting_field(key)
    if field is None:
        return None
    meta: dict[str, Any] = {
        "type": field.input_type,
        "description": field.description,
        "category": "channels",
        "label": field.label,
    }
    if field.options:
        meta["options"] = list(field.options)
    if field.required:
        meta["required"] = field.required
    if field.default not in ("", None):
        meta["default"] = field.default
    return meta


def _split_tool_key(key: str) -> tuple[str, str] | None:
    prefix = "tools."
    if not key.startswith(prefix):
        return None
    remainder = key[len(prefix) :]
    if "." not in remainder:
        return None
    tool_name, field_name = remainder.split(".", 1)
    if not tool_name or not field_name:
        return None
    return tool_name, field_name


def _tool_setting_metadata(key: str) -> dict[str, Any] | None:
    parsed = _split_tool_key(key)
    if parsed is None:
        return None
    tool_name, field_name = parsed
    try:
        from agent.modules.tools import ToolSource, find_descriptors
    except Exception:
        return None

    for descriptor in find_descriptors(source=ToolSource.BUILTIN):
        if descriptor.name != tool_name or descriptor.config_schema is None:
            continue
        field = descriptor.config_schema.field_map().get(field_name)
        if field is None:
            return None
        metadata: dict[str, Any] = {
            "type": "password" if field.secret else field.input_type,
            "description": field.description,
            "category": "tools",
            "label": f"{tool_name}: {field.label}",
            "default": field.default,
            "required": field.required,
        }
        if field.options:
            metadata["options"] = list(field.options)
        for key_name in ("min", "max", "step"):
            value = getattr(field, key_name)
            if value is not None:
                metadata[key_name] = value
        return metadata
    return None


# Derived ordering - must match keys in _PROVIDER_SETTING_FIELD_META
PROVIDER_SETTING_FIELD_ORDER: list[str] = list(_PROVIDER_SETTING_FIELD_META.keys())


def parse_provider_key(key: str) -> tuple[str, str] | None:
    """Parse a provider config key into (provider_name, field_name).

    Examples:
        "llm.providers.foo.api_key" -> ("foo", "api_key")
        "llm.providers.foo.enabled" -> ("foo", "enabled")

    Returns None if the key doesn't match the provider key pattern.
    """
    return _split_provider_key(key)


def get_setting_metadata(key: str) -> dict[str, Any]:
    """Get metadata for a setting key.

    Args:
        key: Config key

    Returns:
        Metadata dict with type, description, category, label
    """
    meta = SETTING_METADATA.get(key)
    if meta is None:
        channel_meta = _channel_setting_metadata(key)
        if channel_meta is not None:
            return channel_meta
        provider_meta = _provider_setting_metadata(key)
        if provider_meta is not None:
            return provider_meta
        tool_meta = _tool_setting_metadata(key)
        if tool_meta is not None:
            return tool_meta
        return {**_DEFAULT_META, "label": key}
    return meta


def get_channel_enabled_key(channel_name: str) -> str:
    """Build the config key for a channel's enabled setting.

    Args:
        channel_name: Name of the channel (e.g., "telegram", "discord")

    Returns:
        Config key in format "channels.{channel_name}.enabled"
    """
    return f"channels.{channel_name}.enabled"


__all__ = [
    "BOOTSTRAP_BOOLEAN_CONFIG_KEYS",
    "BOOTSTRAP_CONFIG_KEYS",
    "DEFAULT_CONFIG",
    "DEFAULT_DISPLAY_TIMEZONE",
    "DISPLAY_TIMEZONE_OPTIONS",
    "DEFAULT_GITHUB_WORKSPACE_ROOT",
    "DEFAULT_WORKSPACE_ROOT",
    "DISPLAY_TIMEZONE_CONFIG_KEY",
    "TERMINAL_TWO_LINE_PROMPT_KEY",
    "LLM_FALLBACK_MODEL_KEY",
    "LLM_FALLBACK_PROVIDER_KEY",
    "REPOSITORY_SKILLS_DIR_KEY",
    "DATABASE_RUNTIME_KEY_PATTERNS",
    "RUNTIME_KEY_PATTERNS",
    "SENSITIVE_RUNTIME_KEY_PATTERNS",
    "PLATFORM_MANAGED_KEYS",
    "PLATFORM_MANAGED_ENV_VARS",
    "is_platform_managed_key",
    "is_runtime_key",
    "is_database_runtime_key",
    "is_sensitive_runtime_key",
    "KNOWN_RUNTIME_KEYS",
    "get_channel_enabled_key",
    "SETTING_METADATA",
    "get_setting_metadata",
    "parse_provider_key",
    "PROVIDER_SETTING_FIELD_ORDER",
]
