"""RAG parameter model: ranges and defaults from the source PRD, section 6."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

DEFAULT_SYSTEM_PROMPT = (
    "Answer only from the provided document context. If the answer is not in the "
    "context, say you don't know. Cite the source tags, for example [S1 p.3]."
)

# Fields whose change requires the document to be re-indexed.
INDEX_FIELDS = ("chunk_size", "chunk_overlap", "embedding_model")


class RagConfig(BaseModel):
    provider: str = "demo"
    model: str = "demo-extractive"
    embedding_model: str = "local:hashing-1024"

    temperature: float = Field(0.2, ge=0.0, le=2.0)
    top_p: float = Field(1.0, ge=0.0, le=1.0)
    top_k: int = Field(4, ge=1, le=20)
    chunk_size: int = Field(800, ge=100, le=2000)
    chunk_overlap: int = Field(100, ge=0, le=500)
    similarity_threshold: float = Field(0.0, ge=0.0, le=1.0)
    search_type: Literal["similarity", "mmr"] = "similarity"
    max_tokens: int = Field(1024, ge=64, le=4096)
    memory_window: int = Field(10, ge=0, le=50)
    system_prompt: str = Field(DEFAULT_SYSTEM_PROMPT, min_length=1, max_length=4000)

    @model_validator(mode="after")
    def _overlap_below_size(self) -> "RagConfig":
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        return self

    def index_signature(self) -> tuple:
        return tuple(getattr(self, f) for f in INDEX_FIELDS)
