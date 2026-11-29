"""Task signature for memory retrieval."""

import hashlib
import json
import re
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class TaskSignature:
    keywords: frozenset[str] = field(default_factory=frozenset)
    objective_hash: str = ""
    criteria_count: int = 0

    def to_json(self) -> str:
        return json.dumps(
            {
                "keywords": sorted(self.keywords),
                "objective_hash": self.objective_hash,
                "criteria_count": self.criteria_count,
            },
            ensure_ascii=True,
        )

    @property
    def is_empty(self) -> bool:
        return not self.keywords and not self.objective_hash


_STOPWORDS = frozenset({
    "the", "a", "an", "is", "are", "to", "of", "and", "or", "in", "for",
    "on", "with", "as", "by", "this", "that", "it", "be", "will", "shall",
    "must", "may", "can", "should", "would", "could", "from", "at", "if",
    "then", "else", "when", "not", "no", "yes", "all", "any", "each",
})


def build_signature(
    objective: str,
    acceptance_criteria: tuple[str, ...] = (),
) -> TaskSignature:
    text = objective + " " + " ".join(acceptance_criteria)
    tokens = re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{2,}", text.lower())
    keywords = frozenset(t for t in tokens if t not in _STOPWORDS)
    objective_hash = hashlib.sha256(objective.encode("utf-8")).hexdigest()[:32]
    return TaskSignature(
        keywords=keywords,
        objective_hash=objective_hash,
        criteria_count=len(acceptance_criteria),
    )


def similarity(a: TaskSignature, b: TaskSignature) -> float:
    if a.is_empty or b.is_empty:
        return 0.0
    intersection = len(a.keywords & b.keywords)
    union = len(a.keywords | b.keywords)
    if union == 0:
        return 0.0
    return intersection / union