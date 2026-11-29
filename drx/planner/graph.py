"""Dependency graph with cycle detection and topological sort."""


class CyclicDependencyError(RuntimeError):
    pass


class DependencyGraph:
    """DAG of subtask dependencies supporting parallel layer scheduling."""

    def __init__(self) -> None:
        self._subtasks: set[str] = set()
        self._edges: dict[str, set[str]] = {}

    def add_subtask(self, subtask_id: str, depends_on: tuple[str, ...] = ()) -> None:
        if not subtask_id or not subtask_id.strip():
            raise ValueError("subtask_id must not be empty")
        self._subtasks.add(subtask_id)
        self._edges.setdefault(subtask_id, set())
        for dependency in depends_on:
            if dependency == subtask_id:
                raise CyclicDependencyError(f"subtask cannot depend on itself: {subtask_id}")
            self._edges[subtask_id].add(dependency)
            self._subtasks.add(dependency)
            self._edges.setdefault(dependency, set())

    def validate_acyclic(self) -> bool:
        WHITE, GRAY, BLACK = 0, 1, 2
        color: dict[str, int] = {node: WHITE for node in self._subtasks}

        def visit(node: str) -> bool:
            color[node] = GRAY
            for neighbor in self._edges.get(node, ()):
                if color.get(neighbor, WHITE) == GRAY:
                    return False
                if color.get(neighbor, WHITE) == WHITE and not visit(neighbor):
                    return False
            color[node] = BLACK
            return True

        for node in self._subtasks:
            if color[node] == WHITE and not visit(node):
                return False
        return True

    def topological_sort(self) -> list[list[str]]:
        if not self.validate_acyclic():
            raise CyclicDependencyError("dependency graph contains a cycle")
        remaining = set(self._subtasks)
        layers: list[list[str]] = []
        completed: set[str] = set()
        while remaining:
            layer = sorted(
                node
                for node in remaining
                if self._edges.get(node, set()) <= completed
            )
            if not layer:
                raise CyclicDependencyError("unable to make progress; cycle detected")
            layers.append(layer)
            completed.update(layer)
            remaining.difference_update(layer)
        return layers

    def subtasks(self) -> tuple[str, ...]:
        return tuple(sorted(self._subtasks))

    def dependencies(self, subtask_id: str) -> tuple[str, ...]:
        return tuple(sorted(self._edges.get(subtask_id, set())))