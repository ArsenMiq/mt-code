"""Read exactly the code a step needs: files, ranges, symbols, outlines, scoped views."""

from __future__ import annotations

from collections.abc import Iterable

from mt_code.codebase.access.guard import CodeAccessError, LoadedFile, PathGuard
from mt_code.codebase.access.scoped import render_scoped
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import CodeRef, ReadResult, Symbol, SymbolLookup
from mt_code.codebase.settings import CodebaseSettings


def split_symbol_spec(spec: str, path: str | None = None) -> tuple[str | None, str]:
    """Accept ``Name``, ``Class.method``, or ``path/to/file.py::Class.method``."""
    if "::" in spec:
        file_part, name = spec.split("::", 1)
        return (path or file_part.strip() or None), name.strip()
    return path, spec.strip()


class CodeReader:
    def __init__(self, guard: PathGuard, store: IndexStore, settings: CodebaseSettings) -> None:
        self._guard = guard
        self._store = store
        self._settings = settings

    def load(self, path: str) -> LoadedFile:
        return self._guard.load(path)

    # -- ranges -------------------------------------------------------------- #
    def read_file(self, path: str) -> ReadResult:
        loaded = self._guard.load(path)
        return self._slice(loaded, 1, max(1, len(loaded.lines)))

    def read_lines(self, path: str, start: int, end: int) -> ReadResult:
        return self._slice(self._guard.load(path), start, end)

    def read_until(self, path: str, end_line: int) -> ReadResult:
        return self._slice(self._guard.load(path), 1, end_line)

    def read_from(self, path: str, start_line: int) -> ReadResult:
        loaded = self._guard.load(path)
        return self._slice(loaded, start_line, max(start_line, len(loaded.lines)))

    def read_ref(self, ref: CodeRef) -> ReadResult:
        result = self.read_lines(ref.path, ref.start_line, ref.end_line)
        result.ref.symbol = ref.symbol
        return result

    def _slice(
        self, loaded: LoadedFile, start: int, end: int, symbol: str | None = None
    ) -> ReadResult:
        lines = loaded.lines
        total = len(lines)
        if start < 1:
            raise CodeAccessError(f"Line numbers start at 1 (got {start})")
        if end < start:
            raise CodeAccessError(f"End line {end} is before start line {start}")
        if total == 0:
            return ReadResult(
                text="",
                ref=CodeRef(path=loaded.path, start_line=1, end_line=1, sha256=loaded.sha256),
            )
        if start > total:
            raise CodeAccessError(f"{loaded.path} has {total} lines; start {start} is past the end")
        end = min(end, total)
        truncated = end - start + 1 > self._settings.max_read_lines
        if truncated:
            end = start + self._settings.max_read_lines - 1
        width = len(str(end))
        text = "\n".join(f"{n:>{width}} | {lines[n - 1]}" for n in range(start, end + 1))
        return ReadResult(
            text=text,
            truncated=truncated,
            ref=CodeRef(
                path=loaded.path,
                start_line=start,
                end_line=end,
                sha256=loaded.sha256,
                symbol=symbol,
            ),
        )

    # -- symbols ------------------------------------------------------------- #
    def find_symbols(self, spec: str, path: str | None = None) -> list[Symbol]:
        file_path, name = split_symbol_spec(spec, path)
        if not name:
            raise CodeAccessError("Empty symbol name")
        matches = self._store.symbols_named(name)
        if file_path:
            normalized = self._guard.normalize(file_path)
            matches = [s for s in matches if s.ref.path == normalized]
        exact = [s for s in matches if s.qualified_name == name]
        return exact or matches

    def read_symbol(self, spec: str, path: str | None = None) -> SymbolLookup:
        matches = self.find_symbols(spec, path)
        if len(matches) != 1:
            return SymbolLookup(matches=matches)
        symbol = matches[0]
        loaded = self._guard.load(symbol.ref.path)
        # Spans come from the index; re-resolve if the file moved under us.
        if loaded.sha256 != symbol.ref.sha256:
            refreshed = [
                s
                for s in self._store.symbols_in(loaded.path)
                if s.qualified_name == symbol.qualified_name
            ]
            if not refreshed:
                raise CodeAccessError(f"Symbol {symbol.qualified_name} no longer exists")
            symbol = refreshed[0]
        result = self._slice(
            loaded, symbol.ref.start_line, symbol.ref.end_line, symbol=symbol.qualified_name
        )
        return SymbolLookup(matches=[symbol], result=result)

    def enclosing(self, path: str, line: int) -> Symbol | None:
        best: Symbol | None = None
        for symbol in self._store.symbols_in(path):
            if symbol.ref.start_line <= line <= symbol.ref.end_line and (
                best is None
                or symbol.ref.end_line - symbol.ref.start_line
                <= best.ref.end_line - best.ref.start_line
            ):
                best = symbol
        return best

    # -- folded views -------------------------------------------------------- #
    def outline(self, path: str) -> ReadResult:
        loaded = self._guard.load(path)
        symbols = self._store.symbols_in(loaded.path)
        total = max(1, len(loaded.lines))
        if symbols:
            text = render_scoped(
                loaded.path,
                loaded.text,
                [s.ref.start_line for s in symbols],
                symbols=symbols,
                line_numbers=True,
                mark=False,
            )
        else:
            text = self._slice(loaded, 1, min(total, 40)).text
        return ReadResult(
            text=text,
            ref=CodeRef(path=loaded.path, start_line=1, end_line=total, sha256=loaded.sha256),
        )

    def context_view(self, path: str, lines: Iterable[int], pad: int = 3) -> ReadResult:
        loaded = self._guard.load(path)
        wanted = sorted({int(line) for line in lines})
        total = len(loaded.lines)
        if not wanted:
            raise CodeAccessError("context_view needs at least one line")
        if wanted[0] < 1 or wanted[-1] > max(total, 1):
            raise CodeAccessError(f"{loaded.path} has {total} lines; requested {wanted}")
        text = render_scoped(
            loaded.path,
            loaded.text,
            wanted,
            symbols=self._store.symbols_in(loaded.path),
            line_numbers=True,
            mark=True,
            pad=max(0, pad),
        )
        return ReadResult(
            text=text,
            ref=CodeRef(
                path=loaded.path,
                start_line=wanted[0],
                end_line=wanted[-1],
                sha256=loaded.sha256,
            ),
        )
