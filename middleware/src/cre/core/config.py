"""
Settings loaded from environment variables / .env file.
All fields have sensible defaults so the engine works locally without any config.

Every CRE tunable lives here; docs/modules/cre.md "Configuration" lists each
key with its default and effect, and the root .env.example mirrors them.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Anthropic — required for query parsing (Phase 2) and explanations (Phase 5)
    anthropic_api_key: Optional[str] = Field(default=None, validation_alias="ANTHROPIC_API_KEY")

    # SQLite storage path (use ":memory:" for tests)
    sqlite_path: str = Field(default="data/rec_engine.db", validation_alias="SQLITE_PATH")

    # Embedding (Phase 1)
    embed_model: str = Field(default="BAAI/bge-m3", validation_alias="EMBED_MODEL")
    embed_max_length: int = Field(default=512, validation_alias="EMBED_MAX_LENGTH", ge=1)
    sparse_max_length: int = Field(default=256, validation_alias="SPARSE_MAX_LENGTH", ge=1)
    default_top_k: int = Field(default=10, validation_alias="DEFAULT_TOP_K", ge=1)
    batch_size: int = Field(default=32, validation_alias="BATCH_SIZE", ge=1)
    upsert_batch_size: int = Field(default=64, validation_alias="UPSERT_BATCH_SIZE", ge=1)

    # Scoring decay (Phase 4)
    lambda_recency: float = Field(default=0.05, validation_alias="LAMBDA_RECENCY", ge=0.0, le=1.0)
    length_origin: int = Field(default=12, validation_alias="LENGTH_ORIGIN", ge=1)
    length_scale: int = Field(default=24, validation_alias="LENGTH_SCALE", ge=1)

    # Fusion (Phase 3)
    fusion_method: Literal["rrf", "dbsf"] = Field(default="rrf", validation_alias="FUSION_METHOD")
    rrf_k: int = Field(default=60, validation_alias="RRF_K", ge=1)
    dense_weight: float = Field(default=1.0, validation_alias="DENSE_WEIGHT", ge=0.0)
    sparse_weight: float = Field(default=1.0, validation_alias="SPARSE_WEIGHT", ge=0.0)

    # Candidate pool sizing (Phase 6): retrieve top_k x fetch multiplier
    # (capped), then rerank/score the first top_k x pool_multiplier.
    candidate_cap: int = Field(default=200, validation_alias="CANDIDATE_CAP", ge=1)
    fetch_multiplier: int = Field(default=2, validation_alias="FETCH_MULTIPLIER", ge=1)
    rerank_fetch_multiplier: int = Field(default=4, validation_alias="RERANK_FETCH_MULTIPLIER", ge=1)
    pool_multiplier: int = Field(default=2, validation_alias="POOL_MULTIPLIER", ge=1)

    # Reranker (Phase 8)
    rerank_model: str = Field(default="BAAI/bge-reranker-v2-m3", validation_alias="RERANK_MODEL")
    rerank_max_chars: int = Field(default=512, validation_alias="RERANK_MAX_CHARS", ge=1)

    # Claude model for query parser & explainer (Phases 2, 5)
    claude_model: str = Field(default="claude-sonnet-4-6", validation_alias="CLAUDE_MODEL")
    llm_max_tokens: int = Field(default=512, validation_alias="LLM_MAX_TOKENS", ge=1)
    query_cache_size: int = Field(default=256, validation_alias="QUERY_CACHE_SIZE", ge=1)
    explain_snippet_chars: int = Field(default=300, validation_alias="EXPLAIN_SNIPPET_CHARS", ge=0)

    # Watch-history implicit feedback (Phase 9)
    history_min_rating: float = Field(default=7.0, validation_alias="HISTORY_MIN_RATING", ge=0.0, le=10.0)
    history_boost_weight: float = Field(default=0.15, validation_alias="HISTORY_BOOST_WEIGHT", ge=0.0, le=1.0)
    history_limit: int = Field(default=500, validation_alias="HISTORY_LIMIT", ge=1)

    @field_validator("fusion_method", mode="before")
    @classmethod
    def _lower_fusion(cls, v: object) -> object:
        return v.lower() if isinstance(v, str) else v

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
