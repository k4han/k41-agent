from __future__ import annotations

from sqlalchemy import inspect, text

from agent.modules.github.config import DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS_JSON
from agent.shared.infrastructure.db.engine import create_sync_engine as create_engine


GITHUB_REPOSITORY_BINDING_COLUMNS: dict[str, str] = {
    "issue_label_enabled": "BOOLEAN NOT NULL DEFAULT TRUE",
    "issue_comment_enabled": "BOOLEAN NOT NULL DEFAULT TRUE",
    "pr_review_comment_enabled": "BOOLEAN NOT NULL DEFAULT TRUE",
    "allowed_author_associations_json": f"TEXT NOT NULL DEFAULT '{DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS_JSON}'",
    "close_issue_on_merge": "BOOLEAN NOT NULL DEFAULT TRUE",
    "repository_instructions": "TEXT NOT NULL DEFAULT ''",
    "provider_name": "VARCHAR(255) NOT NULL DEFAULT ''",
    "model_name": "VARCHAR(255) NOT NULL DEFAULT ''",
    "context_compact_threshold": "INTEGER",
    "tool_policy_mode": "VARCHAR(50) NOT NULL DEFAULT 'inherit'",
    "allowed_tools_json": "TEXT NOT NULL DEFAULT '[]'",
    "allowed_skills_json": "TEXT NOT NULL DEFAULT '[]'",
    "branch_prefix": "VARCHAR(80) NOT NULL DEFAULT 'k41'",
    "workspace_backend": "VARCHAR(50) NOT NULL DEFAULT 'local'",
}

GITHUB_WEBHOOK_DELIVERY_COLUMNS = {
    "payload_json": "TEXT",
    "subject_number": "INTEGER NOT NULL DEFAULT 0",
    "available_at": "TIMESTAMP WITH TIME ZONE",
    "attempts": "INTEGER NOT NULL DEFAULT 0",
    "blocked_repository_full_name": "VARCHAR(255)",
    "blocked_issue_number": "INTEGER",
    "lease_token": "VARCHAR(32)",
    "lease_until": "TIMESTAMP WITH TIME ZONE",
    "task_id": "VARCHAR(64)",
    "failed_at": "TIMESTAMP WITH TIME ZONE",
    "last_error": "TEXT",
    "publishing": "BOOLEAN NOT NULL DEFAULT FALSE",
}


def _has_table(inspector, table_name: str) -> bool:
    return table_name in inspector.get_table_names()


def _column_names(inspector, table_name: str) -> set[str]:
    return {column["name"] for column in inspector.get_columns(table_name)}


def migrate_github_tables(database_url: str) -> None:
    """Add per-repository automation and optimization columns."""
    engine = create_engine(database_url, echo=False)
    try:
        with engine.begin() as conn:
            inspector = inspect(conn)
            for table_name, columns in (
                ("github_repository_bindings", GITHUB_REPOSITORY_BINDING_COLUMNS),
                ("github_webhook_deliveries", GITHUB_WEBHOOK_DELIVERY_COLUMNS),
            ):
                if not _has_table(inspector, table_name):
                    continue
                existing = _column_names(inspector, table_name)
                for column_name, column_type in columns.items():
                    if column_name not in existing:
                        conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}"))
            if _has_table(inspector, "github_webhook_deliveries"):
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_github_webhook_pending_subject "
                    "ON github_webhook_deliveries (repository_full_name, subject_number, id) "
                    "WHERE payload_json IS NOT NULL"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_github_webhook_delivery_lease "
                    "ON github_webhook_deliveries (lease_until) WHERE lease_until IS NOT NULL"
                ))
    finally:
        engine.dispose()


__all__ = ["migrate_github_tables"]
