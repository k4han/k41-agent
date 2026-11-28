from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import make_url, select
from sqlalchemy.orm import Session, sessionmaker

from agent.shared.config.constants import (
    DEFAULT_GITHUB_WORKSPACE_ROOT,
    DEFAULT_WORKSPACE_ROOT,
    PLATFORM_MANAGED_ENV_VARS,
    is_database_runtime_key,
    is_platform_managed_key,
    is_sensitive_runtime_key,
)
from agent.shared.config.models import SettingsSource, SettingsValue, build_settings_values
from agent.shared.infrastructure.db.runtime_settings import RuntimeSetting
from agent.shared.infrastructure.secret_cipher import (
    default_key_path as _default_key_path,
    SecretCipher,
)

logger = logging.getLogger(__name__)

_MISSING = object()
_LEGACY_WORKSPACE_ROOTS = ("~/k41-agent",)
_LEGACY_GITHUB_WORKSPACE_ROOTS = ("~/k41-agent/github-workspaces",)


def _normalize_path_text(value: str) -> str:
    return os.path.normcase(os.path.normpath(str(Path(value).expanduser())))


def _matches_legacy_path(value: Any, legacy_values: tuple[str, ...]) -> bool:
    if not isinstance(value, str):
        return False

    candidate = value.strip().rstrip("/\\")
    if candidate in legacy_values:
        return True

    normalized_candidate = _normalize_path_text(candidate)
    normalized_legacy_values = {
        _normalize_path_text(legacy_value)
        for legacy_value in legacy_values
    }
    return normalized_candidate in normalized_legacy_values


class DatabaseConfigSource:
    """Read and write database-owned runtime settings."""

    def __init__(
        self,
        database_url: str,
        *,
        key_path: Path | None = None,
    ) -> None:
        from agent.shared.infrastructure.db.engine import (
            _normalize_url_to_sync,
            create_sync_engine,
        )

        self.database_url = database_url
        sync_url = _normalize_url_to_sync(database_url)
        connect_args = {}
        if "sqlite" in make_url(sync_url).drivername:
            connect_args["check_same_thread"] = False
        self._engine = create_sync_engine(sync_url, echo=False, future=True, connect_args=connect_args)
        self._session_maker = sessionmaker(self._engine, class_=Session, expire_on_commit=False)
        self._key_path = key_path or _default_key_path()
        self._fernet: Fernet | None = None
        self._cache: dict[str, Any] | None = None
        self._priority = 200

    def can_update_key(self, key: str) -> bool:
        return is_database_runtime_key(key)

    def get(self, key: str) -> Any | None:
        if not self.can_update_key(key):
            return None
        data = self._load()
        return data.get(key)

    def get_fresh(self, key: str) -> Any | None:
        if not self.can_update_key(key):
            return None
        with self._session_maker() as session:
            row = session.scalar(select(RuntimeSetting).where(RuntimeSetting.key == key))
            if not row:
                return None
            try:
                return self._decode_value(row.value_json, encrypted=bool(row.encrypted))
            except (InvalidToken, json.JSONDecodeError, UnicodeDecodeError):
                logger.warning("Skipping unreadable runtime setting: %s", key)
                return None

    def get_all(self) -> dict[str, Any]:
        return self._load()

    def get_settings_value(self, key: str) -> SettingsValue | None:
        if not self.can_update_key(key):
            return None
        data = self._load()
        val = data.get(key, _MISSING)
        if val is _MISSING:
            return None
        return SettingsValue(key=key, value=val, source=SettingsSource.DATABASE)

    def get_all_settings_values(
        self,
        keys: set[str] | None = None,
    ) -> dict[str, SettingsValue]:
        data = self._load()
        return build_settings_values(data, SettingsSource.DATABASE, keys)

    def update_setting(self, key: str, value: Any) -> None:
        self.update_settings({key: value})

    def update_settings(self, updates: dict[str, Any]) -> None:
        writable_updates = {
            key: value
            for key, value in updates.items()
            if self.can_update_key(key)
        }
        if not writable_updates:
            return

        with self._session_maker.begin() as session:
            existing_rows = session.execute(
                select(RuntimeSetting).where(RuntimeSetting.key.in_(writable_updates))
            )
            by_key = {row.key: row for row in existing_rows.scalars().all()}

            for key, value in writable_updates.items():
                encrypted = is_sensitive_runtime_key(key)
                value_json = self._encode_value(value, encrypted=encrypted)
                row = by_key.get(key)
                if row is None:
                    session.add(
                        RuntimeSetting(
                            key=key,
                            value_json=value_json,
                            encrypted=encrypted,
                        )
                    )
                else:
                    row.value_json = value_json
                    row.encrypted = encrypted
        self.reload()

    def seed_missing_settings(self, updates: dict[str, Any]) -> set[str]:
        writable_updates = {
            key: value
            for key, value in updates.items()
            if self.can_update_key(key)
        }
        if not writable_updates:
            return set()

        with self._session_maker() as session:
            existing_rows = session.execute(
                select(RuntimeSetting.key).where(RuntimeSetting.key.in_(writable_updates))
            )
            existing_keys = set(existing_rows.scalars().all())

        missing_updates = {
            key: value
            for key, value in writable_updates.items()
            if key not in existing_keys
        }
        if not missing_updates:
            return set()

        self.update_settings(missing_updates)
        return set(missing_updates)

    def migrate_legacy_workspace_roots(self) -> set[str]:
        """Rewrite legacy default workspace roots to the current split roots."""
        data = self._load()
        updates: dict[str, str] = {}

        if _matches_legacy_path(data.get("workspace.root"), _LEGACY_WORKSPACE_ROOTS):
            updates["workspace.root"] = DEFAULT_WORKSPACE_ROOT

        if _matches_legacy_path(
            data.get("workspace.github.root"),
            _LEGACY_GITHUB_WORKSPACE_ROOTS,
        ):
            updates["workspace.github.root"] = DEFAULT_GITHUB_WORKSPACE_ROOT

        if not updates:
            return set()

        self.update_settings(updates)
        return set(updates)

    def migrate_decision_providers(self) -> set[str]:
        """Atomically preserve legacy decision settings in a named provider."""
        from agent.shared.config.decision_providers import migration_updates
        with self._session_maker.begin() as session:
            rows = session.execute(select(RuntimeSetting)).scalars().all()
            flat = {row.key: self._decode_value(row.value_json, encrypted=row.encrypted)
                    for row in rows if row.key.startswith("decision.")}
            updates = migration_updates(flat)
            by_key = {row.key: row for row in rows}
            for key, value in updates.items():
                encrypted = is_sensitive_runtime_key(key)
                encoded = self._encode_value(value, encrypted=encrypted)
                if key in by_key:
                    by_key[key].value_json = encoded
                    by_key[key].encrypted = encrypted
                else:
                    session.add(RuntimeSetting(key=key, value_json=encoded, encrypted=encrypted))
        self.reload()
        return set(updates)

    def migrate_web_connections(self) -> set[str]:
        """Commit connections, references, and the version marker atomically."""
        from agent.shared.config.web_connections import is_legacy_web_key, migration_updates

        with self._session_maker.begin() as session:
            rows = session.execute(select(RuntimeSetting)).scalars().all()
            flat = {row.key: self._decode_value(row.value_json, encrypted=row.encrypted) for row in rows
                    if row.key.startswith("web.") or is_legacy_web_key(row.key) or
                    (row.key.startswith("tools.") and row.key.endswith("_connection"))}
            updates = migration_updates(flat)
            by_key = {row.key: row for row in rows}
            for key, value in updates.items():
                encrypted = is_sensitive_runtime_key(key)
                encoded = self._encode_value(value, encrypted=encrypted)
                if key in by_key:
                    by_key[key].value_json = encoded
                    by_key[key].encrypted = encrypted
                else:
                    session.add(RuntimeSetting(key=key, value_json=encoded, encrypted=encrypted))
        self.reload()
        return set(updates)

    def find_ignored_platform_keys(self) -> list[str]:
        """List platform-managed keys still stored in runtime_settings.

        These rows were writable before GitHub/Google identity moved to
        platform-managed env. They are now ignored by get()/get_all()/_load()
        so they linger as orphans. Operators must copy them to server env
        or operator YAML manually, then delete the rows.
        """
        try:
            with self._session_maker() as session:
                rows = session.execute(select(RuntimeSetting.key)).scalars().all()
        except Exception:
            return []
        return sorted(
            {key for key in rows if isinstance(key, str) and is_platform_managed_key(key)}
        )

    def describe_ignored_platform_keys(self) -> dict[str, str]:
        """Map ignored platform keys to their env var names for warnings."""
        return {
            key: PLATFORM_MANAGED_ENV_VARS.get(key, key)
            for key in self.find_ignored_platform_keys()
        }

    def delete_setting_tree(self, key: str) -> bool:
        prefix = f"{key}."
        deleted = False
        with self._session_maker.begin() as session:
            rows = session.execute(
                select(RuntimeSetting).where(RuntimeSetting.key.like(f"{key}%"))
            )
            for row in rows.scalars().all():
                if row.key == key or row.key.startswith(prefix):
                    session.delete(row)
                    deleted = True
        self.reload()
        return deleted

    def reload(self) -> None:
        self._cache = None

    def close(self) -> None:
        self._engine.dispose()

    @property
    def priority(self) -> int:
        return self._priority

    def _load(self) -> dict[str, Any]:
        if self._cache is not None:
            return self._cache

        loaded: dict[str, Any] = {}
        with self._session_maker() as session:
            rows = session.execute(select(RuntimeSetting)).scalars().all()

        for row in rows:
            if not self.can_update_key(row.key):
                continue
            try:
                loaded[row.key] = self._decode_value(
                    row.value_json,
                    encrypted=bool(row.encrypted),
                )
            except (InvalidToken, json.JSONDecodeError, UnicodeDecodeError):
                logger.warning("Skipping unreadable runtime setting: %s", row.key)

        self._cache = loaded
        return loaded

    def _encode_value(self, value: Any, *, encrypted: bool) -> str:
        payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if not encrypted:
            return payload
        return self._get_fernet().encrypt(payload.encode("utf-8")).decode("ascii")

    def _decode_value(self, stored: str, *, encrypted: bool) -> Any:
        payload = stored
        if encrypted:
            payload = self._get_fernet().decrypt(stored.encode("ascii")).decode("utf-8")
        return json.loads(payload)

    def _get_fernet(self) -> Fernet:
        if self._fernet is None:
            self._fernet = SecretCipher(self._key_path).fernet(create=True)
        return self._fernet


__all__ = ["DatabaseConfigSource"]
