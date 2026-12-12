"""Provider repository with config service support.

Reads provider configuration from the centralized config service.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from agent.modules.providers.provider import ProviderConfig, ProviderType
from agent.modules.providers.profiles import parse_model_profiles
from agent.shared.config import get_config_service, parse_provider_key
from agent.shared.infrastructure.config_file import coerce_bool
from agent.shared.infrastructure.parsing import parse_string_or_list
from agent.shared.infrastructure.validation import is_placeholder_value

if TYPE_CHECKING:
    from agent.modules.providers.catalog import ProviderCatalogEntry


DEFAULT_MODEL = ""
DEFAULT_BASE_URL = ""
DEFAULT_PROVIDER_NAME = "default"

_PROVIDER_ALIASES: dict[str, ProviderType] = {
    "chatgpt": ProviderType.CHATGPT,
    "anthropic": ProviderType.ANTHROPIC,
    "openai_compatible": ProviderType.OPENAI_COMPATIBLE,
    "google": ProviderType.GOOGLE,
}


def _normalize_provider_name(value: str) -> str:
    return value.strip().lower().replace("-", "_")


def _resolve_provider_type_for_key(value: str, key_name: str) -> ProviderType:
    normalized = _normalize_provider_name(value)
    provider_type = _PROVIDER_ALIASES.get(normalized)
    if provider_type is None:
        supported = ", ".join(sorted(_PROVIDER_ALIASES))
        raise ValueError(
            f"Unsupported {key_name} value: {value!r}. Supported values: {supported}."
        )
    return provider_type


def _extract_provider_entries(flat_config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    providers: dict[str, dict[str, Any]] = {}
    for key, value in flat_config.items():
        parsed = parse_provider_key(key)
        if parsed is None:
            continue

        provider_name_raw, field_name = parsed
        provider_key = _normalize_provider_name(provider_name_raw)
        if not provider_key:
            continue

        canonical_field_name = "type" if field_name == "provider" else field_name

        provider_name = provider_name_raw.strip()
        entry = providers.setdefault(
            provider_key,
            {"_provider_name": provider_name or provider_key},
        )
        if field_name == "provider" and "type" in entry:
            continue
        entry[canonical_field_name] = value

    return providers


def _resolve_default_model(provider_values: dict[str, Any]) -> str:
    value = provider_values.get("default_model")
    if isinstance(value, str) and value.strip():
        return value.strip()

    return DEFAULT_MODEL


def _resolve_model_options(provider_values: dict[str, Any]) -> tuple[str, ...]:
    return tuple(parse_string_or_list(provider_values.get("models", [])))


def _resolve_extra_body(provider_values: dict[str, Any]) -> dict[str, Any] | None:
    """Parse "extra_body" from config, accepting a dict or a JSON string."""
    raw = provider_values.get("extra_body")
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw if raw else None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return None
        if isinstance(parsed, dict) and parsed:
            return parsed
    return None


def _provider_config_fingerprint(
    flat_config: dict[str, Any],
) -> tuple[tuple[str, str], ...]:
    return tuple(
        sorted(
            (key, repr(value))
            for key, value in flat_config.items()
            if key == "llm.default_model" or key.startswith("llm.providers.")
        )
    )


def _resolve_api_key(
    provider_name: str,
    provider_values: dict[str, Any],
    *,
    enabled: bool,
) -> str:
    raw_api_key = provider_values.get("api_key", "")
    api_key = str(raw_api_key).strip() if raw_api_key is not None else ""

    if not enabled:
        return api_key

    if is_placeholder_value(api_key):
        raise RuntimeError(
            "LLM API key not configured. "
            f"Please set 'llm.providers.{provider_name}.api_key' in runtime settings."
        )

    return api_key


def resolve_provider_model_source(
    provider_key: str,
    provider_values: dict[str, Any],
) -> tuple[ProviderType, ProviderCatalogEntry | None]:
    """Resolve the provider type and catalog without reading credentials."""
    from agent.modules.providers.catalog import get_provider_catalog_entry

    catalog_id = str(provider_values.get("catalog_id") or "").strip()
    catalog_entry = get_provider_catalog_entry(catalog_id or provider_key)
    if (catalog_entry and catalog_entry.provider_type == "chatgpt" and not catalog_id
            and provider_values.get("type") not in (None, "", "chatgpt")):
        # Preserve existing API-key providers that happen to be named chatgpt.
        catalog_entry = None
    if catalog_entry:
        return _PROVIDER_ALIASES.get(catalog_entry.provider_type, ProviderType.OPENAI_COMPATIBLE), catalog_entry
    provider_name = str(provider_values.get("_provider_name", provider_key)).strip() or provider_key
    provider_type = _resolve_provider_type_for_key(
        str(provider_values.get("type") or provider_key),
        f"llm.providers.{provider_name}.type",
    )
    return provider_type, None


def _build_provider_config(
    provider_key: str,
    provider_values: dict[str, Any],
) -> ProviderConfig:
    provider_type, catalog_entry = resolve_provider_model_source(provider_key, provider_values)
    catalog_id = str(provider_values.get("catalog_id") or "").strip()
    provider_name = str(provider_values.get("_provider_name", provider_key)).strip() or provider_key
    enabled = coerce_bool(provider_values.get("enabled", True))

    if catalog_entry:
        base_url = str(provider_values.get("base_url", "")).strip() or catalog_entry.base_url
        if provider_type != ProviderType.OPENAI_COMPATIBLE:
            base_url = ""

        default_model = str(provider_values.get("default_model", "")).strip() or catalog_entry.default_model

        configured_models = _resolve_model_options(provider_values)
        if not configured_models:
            models = tuple(m.id for m in catalog_entry.models)
        else:
            models = configured_models
    else:
        base_url = str(provider_values.get("base_url", "")).strip()
        if provider_type == ProviderType.OPENAI_COMPATIBLE:
            base_url = base_url or DEFAULT_BASE_URL
        else:
            base_url = ""

        default_model = _resolve_default_model(provider_values)
        models = _resolve_model_options(provider_values)

    is_github_copilot = (
        catalog_entry is not None
        and catalog_entry.id.strip().lower().replace("-", "_") == "github_copilot"
    )
    if provider_type == ProviderType.CHATGPT:
        resolved_api_key = ""
    elif is_github_copilot:
        # OAuth device-flow sign-in (or COPILOT_GITHUB_TOKEN) supplies the token
        # at factory time, so a stored api_key is optional like ChatGPT.
        raw_key = str(provider_values.get("api_key", "") or "").strip()
        resolved_api_key = "" if is_placeholder_value(raw_key) else raw_key
    else:
        resolved_api_key = _resolve_api_key(
            provider_name,
            provider_values,
            enabled=enabled,
        )

    return ProviderConfig(
        name=provider_name,
        provider_type=provider_type,
        base_url=base_url,
        api_key=resolved_api_key,
        default_model=default_model,
        models=models,
        enabled=enabled,
        extra_body=_resolve_extra_body(provider_values),
        catalog_id=catalog_id,
        model_profiles=parse_model_profiles(provider_values.get("model_profiles")),
    )


class ConfigProviderRepository:
    """Resolve provider configs from config service."""

    def __init__(self) -> None:
        self._cache: tuple[
            dict[str, ProviderConfig],
            str,
            tuple[tuple[str, str], ...],
        ] | None = None

    def reload(self) -> None:
        self._cache = None

    def _resolve_default_provider_name(
        self,
        providers: dict[str, ProviderConfig],
    ) -> str:
        config = get_config_service()
        default_model = config.get_str("llm.default_model", "").strip()
        configured_default = ""
        if default_model:
            if "/" in default_model:
                configured_default = default_model.split("/", 1)[0].strip()
            else:
                old_default_provider = config.get_str("llm.default_provider", "").strip()
                if old_default_provider:
                    configured_default = old_default_provider
                else:
                    configured_default = default_model

        if not configured_default:
            if DEFAULT_PROVIDER_NAME in providers:
                return DEFAULT_PROVIDER_NAME

            for name, provider in providers.items():
                if provider.enabled:
                    return name

            raise RuntimeError(
                "No enabled providers configured. "
                "Please configure at least one provider in llm.providers."
            )

        normalized = _normalize_provider_name(configured_default)
        if configured_default == "@pool":
            # The logical default is resolved by ModelPoolService. Concrete provider
            # lookups and catalogs must remain available independently of its health.
            return next((name for name, provider in providers.items() if provider.enabled), next(iter(providers)))
        if normalized in providers:
            return normalized

        provider_type = _PROVIDER_ALIASES.get(normalized)
        if provider_type is not None:
            matched = [
                name
                for name, provider in providers.items()
                if provider.provider_type == provider_type
            ]
            if len(matched) == 1:
                return matched[0]
            if len(matched) > 1:
                names = ", ".join(sorted(matched))
                raise ValueError(
                    "Ambiguous llm.default_model value: "
                    f"{configured_default!r} matches multiple configured providers: {names}."
                )

        available = ", ".join(sorted(providers))
        raise ValueError(
            f"Unknown provider in llm.default_model: {configured_default!r}. "
            f"Available providers: {available}."
        )

    def _load(self) -> tuple[dict[str, ProviderConfig], str]:
        config = get_config_service()
        flat_config = config.get_all()
        fingerprint = _provider_config_fingerprint(flat_config)
        if self._cache is not None and self._cache[2] == fingerprint:
            return self._cache[0], self._cache[1]

        providers = _extract_provider_entries(flat_config)
        if not providers:
            raise RuntimeError(
                "No providers configured. "
                "Please configure at least one provider in runtime settings."
            )

        loaded: dict[str, ProviderConfig] = {}
        for provider_name, provider_values in providers.items():
            loaded[provider_name] = _build_provider_config(
                provider_name,
                provider_values,
            )

        default_provider_name = self._resolve_default_provider_name(loaded)
        default_provider = loaded[default_provider_name]
        if not default_provider.enabled and not config.get_str("llm.default_model", "").startswith("@pool/"):
            raise RuntimeError(
                f"Default provider {default_provider_name!r} is disabled. "
                "Set llm.default_model to a provider/model with an enabled provider."
            )
        self._cache = (loaded, default_provider_name, fingerprint)
        return loaded, default_provider_name

    def get_provider(self, name: str) -> ProviderConfig:
        providers, default_provider_name = self._load()
        default_provider = providers[default_provider_name]

        normalized_name = _normalize_provider_name(name)
        if normalized_name == "default":
            return default_provider

        direct_match = providers.get(normalized_name)
        if direct_match is not None:
            return direct_match

        requested_provider_type = _PROVIDER_ALIASES.get(normalized_name)
        if requested_provider_type is not None:
            matched = [
                provider
                for provider in providers.values()
                if provider.provider_type == requested_provider_type
            ]
            if len(matched) == 1:
                return matched[0]

        raise KeyError(f"Provider not found: {name!r}")

    def get_default_provider(self) -> ProviderConfig:
        return self.get_provider("default")

    def list_providers(self) -> list[ProviderConfig]:
        providers, _ = self._load()
        return list(providers.values())
