"""Context manager: chunking and retrieval beyond v0.1 50000 char limit."""

import subprocess
from pathlib import Path

from drx.audit.logger import AuditLogger
from drx.context.types import ContextBundle, ContextChunk
from drx.evidence.execution import redact_secrets
from drx.git.environment import git_environment


ALLOWED_SUFFIXES = {
    ".c", ".cfg", ".css", ".go", ".h", ".html", ".java", ".js", ".json",
    ".md", ".py", ".rs", ".sh", ".sql", ".toml", ".ts", ".tsx", ".txt",
    ".yaml", ".yml",
}
PROTECTED_NAMES = {"id_rsa", "id_ed25519"}
SKIP_DIRS = {".git", "node_modules", ".venv", "vendor"}


class ContextManager:
    """Collect workspace context with chunking,突破 50000 硬限."""

    def __init__(
        self,
        chunk_size: int = 8000,
        window_budget_ratio: float = 0.7,
        strategy: str = "retrieval",
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.chunk_size = chunk_size
        self.window_budget_ratio = window_budget_ratio
        self.strategy = strategy
        self._audit = audit_logger or AuditLogger()

    def collect(
        self,
        workspace_root: Path,
        *,
        max_tokens: int = 32768,
        query: str = "",
        run_id: str = "",
    ) -> ContextBundle:
        root = workspace_root.resolve()
        files = self._enumerate_files(root)
        chunks: list[ContextChunk] = []
        for rel_path, content in files:
            for offset, piece in self._chunk(content):
                chunks.append(
                    ContextChunk(
                        file_path=rel_path,
                        offset=offset,
                        content=piece,
                        char_count=len(piece),
                    )
                )
        budget_chars = int(max_tokens * self.window_budget_ratio * 4)
        if self.strategy == "full" or sum(c.char_count for c in chunks) <= budget_chars:
            selected = chunks
            truncated = False
        else:
            selected = self._select_by_relevance(chunks, query, budget_chars)
            truncated = len(selected) < len(chunks)
        bundle = ContextBundle(
            chunks=tuple(selected),
            strategy=self.strategy,
            truncated=truncated,
            total_chars=sum(c.char_count for c in selected),
        )
        if run_id:
            self._audit.append(
                run_id,
                "context",
                {
                    "strategy": self.strategy,
                    "total_chunks": len(chunks),
                    "selected_chunks": len(selected),
                    "truncated": truncated,
                    "total_chars": bundle.total_chars,
                },
            )
        return bundle

    def _enumerate_files(self, root: Path) -> list[tuple[str, str]]:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
            env=git_environment(),
        )
        if result.returncode:
            return []
        files: list[tuple[str, str]] = []
        for raw_path in sorted(result.stdout.split("\0")):
            if not raw_path:
                continue
            relative = Path(raw_path)
            if (
                relative.is_absolute()
                or ".." in relative.parts
                or any(part.lower() in SKIP_DIRS for part in relative.parts)
            ):
                continue
            if (
                relative.name.lower().startswith(".env")
                or relative.name.lower() in PROTECTED_NAMES
                or any(t in relative.name.lower() for t in ("secret", "credential", "token"))
                or relative.suffix.lower() in {".pem", ".key", ".p12"}
                or relative.suffix.lower() not in ALLOWED_SUFFIXES
            ):
                continue
            file_path = root / relative
            if file_path.is_symlink() or not file_path.is_file():
                continue
            try:
                content = redact_secrets(
                    file_path.read_text(encoding="utf-8", errors="replace")
                )
            except OSError:
                continue
            files.append((relative.as_posix(), content))
        return files

    def _chunk(self, content: str) -> list[tuple[int, str]]:
        if len(content) <= self.chunk_size:
            return [(0, content)]
        pieces: list[tuple[int, str]] = []
        offset = 0
        while offset < len(content):
            piece = content[offset : offset + self.chunk_size]
            pieces.append((offset, piece))
            offset += self.chunk_size
        return pieces

    def _select_by_relevance(
        self, chunks: list[ContextChunk], query: str, budget: int
    ) -> list[ContextChunk]:
        if query:
            query_terms = set(query.lower().split())
            scored = sorted(
                chunks,
                key=lambda c: -len(query_terms & set(c.content.lower().split())),
            )
        else:
            scored = chunks
        selected: list[ContextChunk] = []
        used = 0
        for chunk in scored:
            if used + chunk.char_count > budget:
                break
            selected.append(chunk)
            used += chunk.char_count
        return selected