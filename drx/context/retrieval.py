"""Retrieval strategies for context selection."""

from collections.abc import Sequence
from typing import Protocol

from drx.context.types import ContextChunk


class RetrievalStrategy(Protocol):
    def rank(self, chunks: Sequence[ContextChunk], query: str) -> list[ContextChunk]: ...


class KeywordRetrieval:
    """Default keyword-matching retrieval."""

    def rank(self, chunks: Sequence[ContextChunk], query: str) -> list[ContextChunk]:
        if not query.strip():
            return list(chunks)
        terms = set(query.lower().split())
        scored = sorted(
            chunks,
            key=lambda c: -len(terms & set(c.content.lower().split())),
        )
        return scored


class EmbeddingRetrieval:
    """Optional embedding-based retrieval (requires vector backend)."""

    def __init__(self) -> None:
        self._available = False

    def rank(self, chunks: Sequence[ContextChunk], query: str) -> list[ContextChunk]:
        if not self._available:
            return KeywordRetrieval().rank(chunks, query)
        return list(chunks)