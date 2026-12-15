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
    openrouter: "OpenRouterModelDefaults"
    retrieval: "RetrievalConfig"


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


@lru_cache(maxsize=1)
def get_model_config() -> ModelConfig:
    path = Path(__file__).with_name("models.toml")
    with path.open("rb") as file:
        values = tomllib.load(file)
    return ModelConfig(**{
        **values,
        "openrouter": OpenRouterModelDefaults(**values["openrouter"]),
        "retrieval": RetrievalConfig(**values.get("retrieval", {})),
    })
