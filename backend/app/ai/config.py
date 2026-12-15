import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True)
class ModelConfig:
    chat: str
    vision: str
    summary: str
    embedding: str
    embedding_dimensions: int
    transcription: str
    speech: str
    web_search: bool
    context_windows: dict[str, int]
    openrouter: "OpenRouterModelDefaults"
    retrieval: "RetrievalConfig"
    history_character_cap: int = 100_000


@dataclass(frozen=True)
class RetrievalConfig:
    chunk_size_chars: int = 1200
    chunk_overlap_chars: int = 200
    top_k: int = 8
    minimum_score: float = 0.015
    context_character_limit: int = 6000


@dataclass(frozen=True)
class OpenRouterModelDefaults:
    chat: str
    vision: str
    summary: str
    embedding: str
    transcription: str
    speech: str


DEFAULT_CONTEXT_WINDOW_TOKENS = 8_192
# Budget at two characters per token (below the typical English ratio) to stay conservative.
HISTORY_CHARS_PER_TOKEN = 2


def get_context_window(model: str | None) -> int:
    """Return the configured model context window or a conservative fallback."""
    config = get_model_config()
    return config.context_windows.get(model or "", DEFAULT_CONTEXT_WINDOW_TOKENS)


def get_history_character_budget(model: str | None) -> int:
    """Estimate history characters conservatively, bounded by the configured cap."""
    config = get_model_config()
    return min(get_context_window(model) * HISTORY_CHARS_PER_TOKEN, config.history_character_cap)


@lru_cache(maxsize=1)
def get_model_config() -> ModelConfig:
    path = Path(__file__).with_name("models.toml")
    with path.open("rb") as file:
        values = tomllib.load(file)
    return ModelConfig(**{
        **values,
        "context_windows": values.get("context_windows", {}),
        "openrouter": OpenRouterModelDefaults(**values["openrouter"]),
        "retrieval": RetrievalConfig(**values.get("retrieval", {})),
    })
