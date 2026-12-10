"""SQLite persistence for one source root: index, summaries, snapshots, events."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mt_code.codebase.models import CodeRef, FileRecord, ImportEdge, Reference, Snapshot, Symbol

SCHEMA_VERSION = 2

_DERIVED_TABLES = ("files", "symbols", "refs", "imports")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    language TEXT,
    sha256 TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    lines INTEGER NOT NULL DEFAULT 0,
    eligible INTEGER NOT NULL DEFAULT 0,
    parser TEXT NOT NULL DEFAULT 'none'
);
CREATE TABLE IF NOT EXISTS symbols (
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    qualified_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    parent TEXT,
    PRIMARY KEY (path, qualified_name, start_line)
);
CREATE INDEX IF NOT EXISTS symbols_name ON symbols(name);
CREATE INDEX IF NOT EXISTS symbols_qualified ON symbols(qualified_name);
CREATE TABLE IF NOT EXISTS refs (
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    line INTEGER NOT NULL,
    qualifier TEXT
);
CREATE INDEX IF NOT EXISTS refs_name ON refs(name);
CREATE INDEX IF NOT EXISTS refs_path ON refs(path);
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    module TEXT NOT NULL,
    names TEXT NOT NULL DEFAULT '[]',
    target_path TEXT
);
CREATE INDEX IF NOT EXISTS imports_path ON imports(path);
CREATE INDEX IF NOT EXISTS imports_target ON imports(target_path);
CREATE TABLE IF NOT EXISTS summaries (
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    payload TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    stale INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (kind, path)
);
CREATE TABLE IF NOT EXISTS snapshots (
    id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    file_count INTEGER NOT NULL,
    git_head TEXT,
    root TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    type TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class IndexStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if str(path) != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._migrate()
            self._conn.executescript(_SCHEMA)
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                (json.dumps(SCHEMA_VERSION),),
            )
            self._conn.commit()

    def _migrate(self) -> None:
        """Drop derived index tables from older schemas; the next refresh rebuilds them."""
        has_meta = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        if not has_meta:
            return
        row = self._conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        version = json.loads(row[0]) if row else 0
        if version >= SCHEMA_VERSION:
            return
        for table in _DERIVED_TABLES:
            self._conn.execute(f"DROP TABLE IF EXISTS {table}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _rows(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    # -- meta ---------------------------------------------------------------- #
    def set_meta(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, default=str)),
            )
            self._conn.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        rows = self._rows("SELECT value FROM meta WHERE key = ?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    # -- files --------------------------------------------------------------- #
    @staticmethod
    def _file(row: sqlite3.Row) -> FileRecord:
        return FileRecord(
            path=row["path"],
            language=row["language"],
            sha256=row["sha256"],
            size=row["size"],
            lines=row["lines"],
            eligible=bool(row["eligible"]),
            parser=row["parser"],
        )

    def files(self, *, eligible_only: bool = False) -> list[FileRecord]:
        sql = "SELECT * FROM files"
        if eligible_only:
            sql += " WHERE eligible = 1"
        return [self._file(row) for row in self._rows(sql + " ORDER BY path")]

    def get_file(self, path: str) -> FileRecord | None:
        rows = self._rows("SELECT * FROM files WHERE path = ?", (path,))
        return self._file(rows[0]) if rows else None

    def write_file(
        self,
        record: FileRecord,
        symbols: list[Symbol],
        refs: list[Reference],
        imports: list[ImportEdge],
    ) -> None:
        """Replace everything known about one file in a single transaction."""
        with self._lock, self._conn:
            self._delete_index_rows(record.path)
            self._conn.execute(
                "INSERT OR REPLACE INTO files(path, language, sha256, size, lines, eligible, parser)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    record.path,
                    record.language,
                    record.sha256,
                    record.size,
                    record.lines,
                    int(record.eligible),
                    record.parser,
                ),
            )
            self._conn.executemany(
                "INSERT OR IGNORE INTO symbols"
                "(path, name, qualified_name, kind, start_line, end_line, parent)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        record.path,
                        s.name,
                        s.qualified_name,
                        s.kind,
                        s.ref.start_line,
                        s.ref.end_line,
                        s.parent,
                    )
                    for s in symbols
                ],
            )
            self._conn.executemany(
                "INSERT INTO refs(path, name, line, qualifier) VALUES (?, ?, ?, ?)",
                [(record.path, r.name, r.line, r.qualifier) for r in refs],
            )
            self._conn.executemany(
                "INSERT INTO imports(path, module, names, target_path) VALUES (?, ?, ?, ?)",
                [(record.path, e.module, json.dumps(e.names), e.target_path) for e in imports],
            )

    def delete_file(self, path: str) -> None:
        with self._lock, self._conn:
            self._delete_index_rows(path)
            self._conn.execute("DELETE FROM files WHERE path = ?", (path,))

    def _delete_index_rows(self, path: str) -> None:
        for table in ("symbols", "refs", "imports"):
            self._conn.execute(f"DELETE FROM {table} WHERE path = ?", (path,))

    # -- symbols / refs / imports ------------------------------------------- #
    @staticmethod
    def _symbol(row: sqlite3.Row) -> Symbol:
        return Symbol(
            name=row["name"],
            qualified_name=row["qualified_name"],
            kind=row["kind"],
            parent=row["parent"],
            ref=CodeRef(
                path=row["path"],
                start_line=row["start_line"],
                end_line=row["end_line"],
                sha256=row["sha256"] or "",
                symbol=row["qualified_name"],
            ),
        )

    _SYMBOL_SELECT = (
        "SELECT s.*, f.sha256 AS sha256 FROM symbols s LEFT JOIN files f ON f.path = s.path"
    )

    def symbols_in(self, path: str) -> list[Symbol]:
        rows = self._rows(
            f"{self._SYMBOL_SELECT} WHERE s.path = ? ORDER BY s.start_line, s.end_line DESC",
            (path,),
        )
        return [self._symbol(row) for row in rows]

    def symbols_named(self, name: str) -> list[Symbol]:
        rows = self._rows(
            f"{self._SYMBOL_SELECT} WHERE s.name = ? OR s.qualified_name = ?"
            " ORDER BY s.path, s.start_line",
            (name, name),
        )
        return [self._symbol(row) for row in rows]

    def all_symbols(self) -> list[Symbol]:
        rows = self._rows(f"{self._SYMBOL_SELECT} ORDER BY s.path, s.start_line")
        return [self._symbol(row) for row in rows]

    @staticmethod
    def _to_ref(row: sqlite3.Row) -> Reference:
        return Reference(
            path=row["path"], name=row["name"], line=row["line"], qualifier=row["qualifier"]
        )

    def refs_named(self, name: str) -> list[Reference]:
        rows = self._rows("SELECT * FROM refs WHERE name = ? ORDER BY path, line", (name,))
        return [self._to_ref(r) for r in rows]

    def refs_in(self, path: str) -> list[Reference]:
        rows = self._rows("SELECT * FROM refs WHERE path = ? ORDER BY line", (path,))
        return [self._to_ref(r) for r in rows]

    def all_refs(self) -> list[Reference]:
        rows = self._rows("SELECT * FROM refs ORDER BY path, line")
        return [self._to_ref(r) for r in rows]

    @staticmethod
    def _import(row: sqlite3.Row) -> ImportEdge:
        return ImportEdge(
            path=row["path"],
            module=row["module"],
            names=json.loads(row["names"]),
            target_path=row["target_path"],
        )

    def imports_of(self, path: str) -> list[ImportEdge]:
        rows = self._rows("SELECT * FROM imports WHERE path = ? ORDER BY id", (path,))
        return [self._import(row) for row in rows]

    def importers_of(self, path: str) -> list[ImportEdge]:
        rows = self._rows("SELECT * FROM imports WHERE target_path = ? ORDER BY path", (path,))
        return [self._import(row) for row in rows]

    def all_imports(self) -> list[ImportEdge]:
        return [self._import(row) for row in self._rows("SELECT * FROM imports ORDER BY id")]

    def import_rows(self) -> list[tuple[int, ImportEdge]]:
        return [(row["id"], self._import(row)) for row in self._rows("SELECT * FROM imports")]

    def set_import_targets(self, targets: list[tuple[int, str | None]]) -> None:
        with self._lock, self._conn:
            self._conn.executemany(
                "UPDATE imports SET target_path = ? WHERE id = ?",
                [(target, row_id) for row_id, target in targets],
            )

    def counts(self) -> dict[str, int]:
        return {
            table: self._rows(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
            for table in ("files", "symbols", "refs", "imports", "summaries")
        }

    # -- summaries ----------------------------------------------------------- #
    def get_summary(self, kind: str, path: str) -> dict[str, Any] | None:
        rows = self._rows("SELECT * FROM summaries WHERE kind = ? AND path = ?", (kind, path))
        if not rows:
            return None
        row = dict(rows[0])
        row["payload"] = json.loads(row["payload"])
        row["stale"] = bool(row["stale"])
        return row

    def put_summary(
        self,
        kind: str,
        path: str,
        payload: dict[str, Any],
        *,
        source_hash: str,
        model: str,
        prompt_version: str,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO summaries"
                "(kind, path, payload, source_hash, model, prompt_version, stale, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (
                    kind,
                    path,
                    json.dumps(payload, default=str),
                    source_hash,
                    model,
                    prompt_version,
                    _now(),
                ),
            )

    def summaries(self, kind: str) -> list[dict[str, Any]]:
        rows = self._rows("SELECT * FROM summaries WHERE kind = ? ORDER BY path", (kind,))
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item["payload"])
            item["stale"] = bool(item["stale"])
            result.append(item)
        return result

    def mark_stale(self, kind: str, paths: Iterable[str]) -> list[str]:
        marked: list[str] = []
        with self._lock, self._conn:
            for path in paths:
                cursor = self._conn.execute(
                    "UPDATE summaries SET stale = 1 WHERE kind = ? AND path = ? AND stale = 0",
                    (kind, path),
                )
                if cursor.rowcount:
                    marked.append(path)
        return marked

    def delete_summary(self, kind: str, path: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM summaries WHERE kind = ? AND path = ?", (kind, path))

    def prune_summaries(self, kind: str, keep: set[str]) -> int:
        stale = [
            row["path"]
            for row in self._rows("SELECT path FROM summaries WHERE kind = ?", (kind,))
            if row["path"] not in keep
        ]
        with self._lock, self._conn:
            self._conn.executemany(
                "DELETE FROM summaries WHERE kind = ? AND path = ?", [(kind, p) for p in stale]
            )
        return len(stale)

    # -- snapshots / events -------------------------------------------------- #
    def add_snapshot(self, snapshot: Snapshot) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO snapshots(id, created_at, file_count, git_head, root)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    snapshot.id,
                    snapshot.created_at.isoformat(),
                    snapshot.file_count,
                    snapshot.git_head,
                    snapshot.root,
                ),
            )

    def latest_snapshot(self) -> Snapshot | None:
        rows = self._rows("SELECT * FROM snapshots ORDER BY rowid DESC LIMIT 1")
        if not rows:
            return None
        row = rows[0]
        return Snapshot(
            id=row["id"],
            root=row["root"],
            created_at=datetime.fromisoformat(row["created_at"]),
            file_count=row["file_count"],
            git_head=row["git_head"],
        )

    def add_event(self, type_: str, payload: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO events(created_at, type, payload) VALUES (?, ?, ?)",
                (_now(), type_, json.dumps(payload, default=str)),
            )

    def events(self, since: datetime | None = None, limit: int = 500) -> list[dict[str, Any]]:
        params: list[Any] = []
        sql = "SELECT * FROM events"
        if since is not None:
            sql += " WHERE created_at > ?"
            params.append(since.astimezone(UTC).isoformat())
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = self._rows(sql, params)
        return [
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "type": row["type"],
                "payload": json.loads(row["payload"]),
            }
            for row in reversed(rows)
        ]
