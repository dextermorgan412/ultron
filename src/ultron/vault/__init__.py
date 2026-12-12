"""Knowledge vault for Ultron — searchable stored documents."""

from __future__ import annotations

from ultron.vault.store import (
    KnowledgeVault,
    VaultError,
    cosine_similarity,
    extractive_summarize,
    hashed_embedding,
)

__all__ = [
    "KnowledgeVault",
    "VaultError",
    "cosine_similarity",
    "extractive_summarize",
    "hashed_embedding",
]
