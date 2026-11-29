"""Context manager types."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ContextChunk:
    file_path: str
    offset: int
    content: str
    char_count: int


@dataclass(frozen=True, slots=True)
class ContextBundle:
    chunks: tuple[ContextChunk, ...]
    strategy: str
    truncated: bool = False
    total_chars: int = 0

    def render(self) -> str:
        sections: list[str] = []
        for chunk in self.chunks:
            sections.append(
                f"### {chunk.file_path} (offset {chunk.offset})\n```text\n{chunk.content}\n```"
            )
        return "\n\n".join(sections)