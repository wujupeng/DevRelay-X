import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from drx.evidence.execution import redact_secrets
from drx.git.environment import git_environment


@dataclass(frozen=True, slots=True)
class GitEvidence:
    initial_head: str
    final_head: str
    branch: str
    status: str
    changed_files: tuple[str, ...]
    diff_summary: str
    diff: str
    commit_created: bool


class GitEvidenceCollector:
    def __init__(self, repository: str | Path) -> None:
        self.repository = Path(repository).resolve()

    def collect(self, initial_head: str) -> GitEvidence:
        self._run("add", "--intent-to-add", "--", ".")
        final_head = self._run("rev-parse", "HEAD")
        changed = self._run("diff", "--name-only", initial_head).splitlines()
        untracked = self._run("ls-files", "--others", "--exclude-standard").splitlines()
        changed_files = tuple(sorted(set(changed + untracked)))
        return GitEvidence(
            initial_head=initial_head,
            final_head=final_head,
            branch=self._run("branch", "--show-current"),
            status=self._run("status", "--short"),
            changed_files=changed_files,
            diff_summary=self._run(
                "diff", "--no-ext-diff", "--no-textconv", "--stat", initial_head
            ),
            diff=self._run(
                "diff", "--no-ext-diff", "--no-textconv", "--binary", initial_head
            ),
            commit_created=initial_head != final_head,
        )

    def reset_to(self, commit: str) -> None:
        self._run("reset", "--hard", commit)
        self._run("clean", "-fd")

    def write_files(self, output: str) -> list[str]:
        """Parse file blocks, accepting implicit boundaries and outer code fences."""
        self._run("config", "core.autocrlf", "false")
        output = output.replace("\r\n", "\n").replace("\r", "\n")
        lines = output.splitlines()
        files: list[tuple[str, str]] = []
        inserts: list[tuple[str, str, str]] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            if line.startswith("===FILE:") and line.rstrip().endswith("==="):
                file_marker_path = line[len("===FILE:"):].rstrip()[:-3].strip()
                i += 1
                content_lines: list[str] = []
                while i < len(lines):
                    if lines[i].strip() == "===ENDFILE===" or lines[i].startswith(
                        ("===FILE:", "===INSERT:")
                    ):
                        break
                    content_lines.append(lines[i])
                    i += 1
                content_start = 0
                content_end = len(content_lines)
                while (
                    content_start < content_end
                    and not content_lines[content_start].strip()
                ):
                    content_start += 1
                while (
                    content_end > content_start
                    and not content_lines[content_end - 1].strip()
                ):
                    content_end -= 1
                if (
                    content_end - content_start >= 2
                    and content_lines[content_start].strip().startswith("```")
                    and content_lines[content_end - 1].strip() == "```"
                ):
                    content_lines = content_lines[content_start + 1:content_end - 1]
                files.append((file_marker_path, "\n".join(content_lines) + "\n"))
                if i < len(lines) and lines[i].strip() == "===ENDFILE===":
                    i += 1
            elif line.startswith("===INSERT:") and line.rstrip().endswith("==="):
                insert_marker_path = line[len("===INSERT:"):].rstrip()[:-3].strip()
                i += 1
                after_marker = ""
                insert_lines: list[str] = []
                if i < len(lines) and lines[i].startswith("AFTER:"):
                    after_marker = lines[i][len("AFTER:"):].strip()
                    i += 1
                while i < len(lines) and lines[i].strip() != "===ENDINSERT===":
                    insert_lines.append(lines[i])
                    i += 1
                inserts.append(
                    (insert_marker_path, after_marker, "\n".join(insert_lines) + "\n")
                )
                i += 1
            else:
                i += 1
        if not files and not inserts:
            raise ValueError("no ===FILE:...=== or ===INSERT:...=== blocks found in runtime output")
        written: list[str] = []
        for raw_path, content in files:
            self._validate_path(raw_path)
            file_path = self.repository / raw_path
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_bytes(content.encode("utf-8"))
            written.append(raw_path)
        for raw_path, after_marker, content in inserts:
            self._validate_path(raw_path)
            insert_path = self.repository / raw_path
            if not insert_path.is_file():
                raise ValueError(f"cannot insert into non-existent file: {raw_path}")
            existing = insert_path.read_text(encoding="utf-8")
            existing_lines = existing.splitlines(keepends=True)
            insert_idx = len(existing_lines)
            if after_marker:
                for idx, el in enumerate(existing_lines):
                    if after_marker in el:
                        insert_idx = idx + 1
                        break
            new_content = (
                "".join(existing_lines[:insert_idx])
                + content
                + "".join(existing_lines[insert_idx:])
            )
            insert_path.write_bytes(new_content.encode("utf-8"))
            written.append(raw_path)
        return written

    def apply_patch(self, patch: str) -> None:
        patch = patch.replace("\r\n", "\n").replace("\r", "\n")
        lines = patch.strip().splitlines()
        while lines and lines[0].strip().startswith("```"):
            if lines[-1].strip() == "```":
                lines = lines[1:-1]
                break
            lines = lines[1:]
        patch = "\n".join(lines).strip() + "\n"
        if not patch.startswith(("diff --git ", "--- ")):
            for i, line in enumerate(lines):
                if line.startswith(("diff --git ", "--- ")):
                    patch = "\n".join(lines[i:]).strip() + "\n"
                    break
            else:
                raise ValueError("runtime output is not a unified Git diff")
        patch = "\n".join(
            line for line in patch.splitlines()
            if not line.strip().startswith("```")
        ) + "\n"
        patch = patch.replace("--- dev/null", "--- /dev/null").replace("+++ dev/null", "+++ /dev/null")
        patch = patch.replace("--- a/dev/null", "--- /dev/null").replace("+++ a/dev/null", "+++ /dev/null")
        patch = patch.replace("--- b/dev/null", "--- /dev/null").replace("+++ b/dev/null", "+++ /dev/null")
        if "new file mode" not in patch:
            patch = patch.replace("--- /dev/null\n", "new file mode 100644\n--- /dev/null\n")
        patch = self._fix_hunk_counts(patch)
        for line in patch.splitlines():
            if line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
                raise PermissionError("file renames and copies are not permitted in model diffs")
            if line == "GIT binary patch":
                raise PermissionError("binary patches are not permitted")
            if line.startswith(("new file mode 120000", "old mode 120000")):
                raise PermissionError("symbolic links are not permitted in model diffs")
            if line.startswith("diff --git "):
                paths = shlex.split(line[len("diff --git ") :])
                if len(paths) != 2:
                    raise PermissionError("diff header contains an ambiguous file path")
                for raw_path in paths:
                    self._validate_path(raw_path)
            if not line.startswith(("--- ", "+++ ")):
                continue
            raw_path = line[4:].split("\t", 1)[0].strip()
            if raw_path == "/dev/null":
                continue
            self._validate_path(raw_path)

        self._run_input(
            ["apply", "--recount", "--ignore-whitespace", "--check", "--"], patch
        )
        self._run_input(["apply", "--recount", "--ignore-whitespace", "--"], patch)

    @staticmethod
    def _fix_hunk_counts(patch: str) -> str:
        import re as _re
        lines = patch.splitlines(keepends=True)
        result: list[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            if line.startswith("@@"):
                old_count = 0
                new_count = 0
                j = i + 1
                while j < len(lines) and not lines[j].startswith(
                    ("@@", "diff --git ", "--- ", "+++ ")
                ):
                    body = lines[j]
                    if body.startswith("+"):
                        new_count += 1
                    elif body.startswith("-"):
                        old_count += 1
                    else:
                        old_count += 1
                        new_count += 1
                    j += 1
                fixed = _re.sub(
                    r"@@ -(\d+),\d+ \+(\d+),\d+ @@",
                    lambda m: f"@@ -{m.group(1)},{old_count} +{m.group(2)},{new_count} @@",
                    line.rstrip("\r\n"),
                )
                result.append(fixed + "\n")
                i += 1
            else:
                result.append(line)
                i += 1
        return "".join(result)

    def _validate_path(self, raw_path: str) -> None:
        if raw_path.startswith('"'):
            parsed_paths = shlex.split(raw_path)
            if len(parsed_paths) != 1:
                raise PermissionError("diff contains an ambiguous quoted path")
            raw_path = parsed_paths[0]
        if raw_path.startswith(("a/", "b/")):
            raw_path = raw_path[2:]
        path = Path(raw_path)
        if (
            path.is_absolute()
            or ".." in path.parts
            or any(part.lower() == ".git" for part in path.parts)
            or ":" in raw_path
        ):
            raise PermissionError("diff contains a path outside the allowed workspace")
        candidate = self.repository
        for part in path.parts:
            candidate = candidate / part
            if candidate.is_symlink():
                raise PermissionError("diff traverses a symbolic link")
        lowered = path.name.lower()
        if (
            lowered.startswith(".env")
            or lowered.endswith((".pem", ".key", ".p12", ".pfx"))
            or lowered in {"id_rsa", "id_ed25519"}
        ):
            raise PermissionError("diff attempts to modify a protected secret file")

    def _run(self, *args: str) -> str:
        return self._run_input(list(args))

    def _run_input(self, args: list[str], input_text: str | None = None) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.repository,
            input=input_text.encode("utf-8") if input_text is not None else None,
            check=False,
            capture_output=True,
            timeout=60,
            env=git_environment(),
        )
        if result.returncode:
            stderr = result.stderr.decode("utf-8", errors="replace").strip()
            details = redact_secrets(stderr)[:500]
            raise RuntimeError(f"Git evidence operation failed: {details}")
        return result.stdout.decode("utf-8", errors="replace").strip()
