"""Summarizer for context chunks not directly injected."""

from collections.abc import Sequence

from drx.context.types import ContextChunk


class Summarizer:
    """Generate summaries with references for omitted chunks."""

    def __init__(self, max_summary_chars: int = 500) -> None:
        self.max_summary_chars = max_summary_chars

    def summarize_omitted(
        self,
        all_chunks: Sequence[ContextChunk],
        injected: Sequence[ContextChunk],
    ) -> list[str]:
        injected_ids = {id(c) for c in injected}
        summaries: list[str] = []
        for chunk in all_chunks:
            if id(chunk) in injected_ids:
                continue
            preview = chunk.content[: self.max_summary_chars]
            summaries.append(
                f"[summary] {chunk.file_path} (offset {chunk.offset}, "
                f"{chunk.char_count} chars): {preview}..."
            )
        return summaries