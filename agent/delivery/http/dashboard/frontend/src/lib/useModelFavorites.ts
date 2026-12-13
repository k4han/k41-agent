import { STORAGE_KEYS } from "./storage";
import { createPersistentSignal } from "@/lib/persistentSignal";

const favoritesChangedEvent = "k41:model-favorites-changed";
const keySeparator = "\u001f";

type ModelFavorite = { provider: string; model: string };

export function favoriteKey(provider: string, model: string): string {
  return `${provider}${keySeparator}${model}`;
}

export function parseFavoriteKey(key: string): ModelFavorite | null {
  const [provider, model] = key.split(keySeparator);
  return provider && model ? { provider, model } : null;
}

function readFavorites(value: string | null): string[] {
  try {
    const parsed = JSON.parse(value || "[]");
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((item): item is ModelFavorite =>
        item && typeof item.provider === "string" && !!item.provider &&
        typeof item.model === "string" && !!item.model,
      )
      .map((item) => favoriteKey(item.provider, item.model));
  } catch {
    return [];
  }
}

const [favorites, setFavorites] = createPersistentSignal({
  key: STORAGE_KEYS.MODEL_FAVORITES,
  parse: readFavorites,
  serialize: (keys) => JSON.stringify(keys.map(parseFavoriteKey).filter((item) => item !== null)),
  changedEvent: favoritesChangedEvent,
});

export function useModelFavorites() {
  const isFavorite = (choice: ModelFavorite) =>
    !!choice.model && favorites().includes(favoriteKey(choice.provider, choice.model));

  const toggleFavorite = (choice: ModelFavorite) => {
    if (!choice.provider || !choice.model) return;
    const key = favoriteKey(choice.provider, choice.model);
    const current = favorites();
    const next = current.includes(key)
      ? current.filter((item) => item !== key)
      : [...current, key].sort();
    setFavorites(next);
  };

  return { favorites, isFavorite, toggleFavorite };
}
