"""Python imports → repository files.

Each file is addressable by every dotted suffix of its path
(``src/app/core/db.py`` → ``app.core.db``, ``core.db``, ``db``), so an import
resolves without knowing the package root. Ambiguous matches stay unresolved
rather than guessing.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterable
from pathlib import PurePosixPath

from mt_code.codebase.models import ImportEdge


def module_parts(path: str) -> tuple[str, ...]:
    pure = PurePosixPath(path)
    parts = [*pure.parts[:-1], pure.stem]
    if parts and parts[-1] == "__init__":
        parts.pop()
    return tuple(parts)


def extract_imports(path: str, tree: ast.Module) -> list[ImportEdge]:
    own = module_parts(path)
    is_package = PurePosixPath(path).stem == "__init__"
    package = own if is_package else own[:-1]
    edges: list[ImportEdge] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            edges.extend(ImportEdge(path=path, module=alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = len(package) - (node.level - 1)
                if keep < 0:
                    continue
                base = list(package[:keep])
                if node.module:
                    base.extend(node.module.split("."))
                module = ".".join(base)
            else:
                module = node.module or ""
            if not module:
                continue
            names = [alias.name for alias in node.names if alias.name != "*"]
            edges.append(ImportEdge(path=path, module=module, names=names))
    return edges


class ModuleIndex:
    def __init__(self, python_paths: Iterable[str]) -> None:
        self._by_suffix: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for path in python_paths:
            parts = module_parts(path)
            for start in range(len(parts)):
                self._by_suffix[parts[start:]].add(path)

    def lookup(self, module: str) -> str | None:
        key = tuple(part for part in module.split(".") if part)
        if not key:
            return None
        matches = self._by_suffix.get(key, set())
        if len(matches) == 1:
            return next(iter(matches))
        exact = [path for path in matches if module_parts(path) == key]
        return exact[0] if len(exact) == 1 else None

    def resolve(self, edge: ImportEdge) -> str | None:
        """Prefer ``from pkg import submodule`` as a module, then the package itself."""
        if len(edge.names) == 1:
            submodule = self.lookup(f"{edge.module}.{edge.names[0]}")
            if submodule:
                return submodule
        return self.lookup(edge.module)
