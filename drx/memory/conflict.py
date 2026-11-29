"""Memory conflict resolver and injection helper."""

import json
from dataclasses import dataclass

from drx.memory.signature import TaskSignature
from drx.memory.store import MemoryStore
from drx.models.memory import MemoryRecord


@dataclass(frozen=True, slots=True)
class MemoryInjection:
    text: str
    source_run_ids: tuple[str, ...]
    conflict_detected: bool = False


class MemoryConflictResolver:
    """Detect conflicts between memory and current task facts."""

    def __init__(self, conflict_keywords: tuple[str, ...] = ("deprecated", "removed", "replaced")) -> None:
        self._conflict_keywords = conflict_keywords

    def check_conflict(self, memory_content: str, current_facts: str) -> bool:
        memory_lower = memory_content.lower()
        facts_lower = current_facts.lower()
        for keyword in self._conflict_keywords:
            if keyword in memory_lower and keyword not in facts_lower:
                return True
        return False


def build_memory_injection(
    memories: list[MemoryRecord],
    current_facts: str,
    budget_chars: int = 4000,
) -> MemoryInjection:
    """Build a prompt injection from retrieved memories with conflict annotation."""
    resolver = MemoryConflictResolver()
    sections: list[str] = []
    source_ids: list[str] = []
    used = 0
    any_conflict = False
    for memory in memories:
        try:
            content = json.loads(memory.content_json)
            content_str = json.dumps(content, ensure_ascii=False)
        except (json.JSONDecodeError, TypeError):
            content_str = memory.content_json
        if used + len(content_str) > budget_chars:
            break
        conflict = resolver.check_conflict(content_str, current_facts)
        any_conflict = any_conflict or conflict
        marker = "[CONFLICT-annotated: prefer current task facts]" if conflict else ""
        sections.append(
            f"<memory source_run_id=\"{memory.source_run_id}\" kind=\"{memory.kind}\" {marker}>\n"
            f"{content_str}\n"
            f"</memory>"
        )
        source_ids.append(memory.source_run_id)
        used += len(content_str)
    if not sections:
        return MemoryInjection(text="", source_ids=())
    text = (
        "<historical_memory note=\"历史经验非事实，仅供参考\">\n"
        + "\n".join(sections)
        + "\n</historical_memory>"
    )
    return MemoryInjection(
        text=text,
        source_ids=tuple(source_ids),
        conflict_detected=any_conflict,
    )