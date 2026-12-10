"""Phase 1: walk/eligibility, symbols with spans, import resolution, incremental index."""

from __future__ import annotations

import pytest

from mt_code.codebase.index.indexer import Indexer
from mt_code.codebase.index.python_imports import ModuleIndex, module_parts
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.index.tags import extract, tree_sitter_available
from mt_code.codebase.index.walker import build_ignore_spec, load_source, walk
from mt_code.codebase.sources import LocalDirSource


def _indexer(root, settings):
    store = IndexStore(":memory:")
    return Indexer(LocalDirSource(root), store, settings), store


def test_walk_honours_defaults_gitignore_and_symlinks(sample_repo):
    listed = {c.rel_path for c in walk(sample_repo, build_ignore_spec(sample_repo))}
    assert "src/sample_app/api.py" in listed
    assert "README.md" in listed
    assert ".env" not in listed
    assert "ignored/secret.py" not in listed
    assert "src/sample_app/linked.py" not in listed


def test_eligibility_rejects_binary_oversized_and_unknown(sample_repo, codebase_settings):
    indexer, store = _indexer(sample_repo, codebase_settings)
    indexer.build()
    assert store.get_file("src/sample_app/blob.py").eligible is False
    (sample_repo / "big.py").write_text("x = 1\n" * 100_000)
    indexer.build()
    assert store.get_file("big.py").eligible is False
    assert load_source(sample_repo / "big.py", "python", 1024) is None
    assert load_source(sample_repo / "README.md", None, 10_000) is None


def test_python_symbols_have_full_spans_and_methods(sample_repo, codebase_settings):
    indexer, store = _indexer(sample_repo, codebase_settings)
    indexer.build()
    symbols = {s.qualified_name: s for s in store.symbols_in("src/sample_app/agent.py")}
    answer = symbols["SupportAgent.answer"]
    assert answer.kind == "method"
    assert (answer.ref.start_line, answer.ref.end_line) == (12, 17)
    assert symbols["SupportAgent"].ref.end_line == 17
    assert symbols["build_prompt"].kind == "function"
    chat = next(s for s in store.symbols_in("src/sample_app/api.py") if s.name == "chat")
    assert chat.ref.start_line == 15  # includes the decorator
    assert any(s.kind == "constant" for s in store.symbols_in("src/sample_app/retriever.py"))


def test_python_imports_resolve_to_files(sample_repo, codebase_settings):
    indexer, store = _indexer(sample_repo, codebase_settings)
    indexer.build()
    targets = {e.module: e.target_path for e in store.imports_of("src/sample_app/agent.py")}
    assert targets["sample_app.retriever"] == "src/sample_app/retriever.py"
    assert targets["sample_app.utils"] == "src/sample_app/utils.py"
    third_party = {e.module: e.target_path for e in store.imports_of("src/sample_app/api.py")}
    assert third_party["fastapi"] is None


def test_module_index_is_suffix_based_and_refuses_ambiguity():
    index = ModuleIndex(["src/app/core/db.py", "src/app/__init__.py", "other/db.py"])
    assert module_parts("src/app/__init__.py") == ("src", "app")
    assert index.lookup("app.core.db") == "src/app/core/db.py"
    assert index.lookup("app") == "src/app/__init__.py"
    assert index.lookup("db") is None


def test_rebuild_is_incremental_and_snapshot_stable(sample_repo, codebase_settings):
    indexer, _store = _indexer(sample_repo, codebase_settings)
    first = indexer.build()
    second = indexer.build()
    assert first.parsed > 0
    assert second.parsed == 0
    assert first.snapshot.id == second.snapshot.id
    (sample_repo / "src" / "sample_app" / "utils.py").write_text(
        '"""Text helpers."""\n\n\ndef normalize(text):\n    return text.strip()\n'
    )
    third = indexer.build()
    assert third.modified == ["src/sample_app/utils.py"]
    assert third.parsed == 1
    assert third.snapshot.id != first.snapshot.id
    assert "src/sample_app/utils.py::normalize" in third.affected_symbols


def test_python_extraction_does_not_need_tree_sitter():
    parsed = extract("m.py", "python", "class A:\n    def f(self):\n        g()\n", "sha")
    assert parsed.parser == "python-ast"
    assert [s.qualified_name for s in parsed.symbols] == ["A", "A.f"]
    assert [r.name for r in parsed.refs] == ["g"]


@pytest.mark.skipif(not tree_sitter_available(), reason="mt-code[codebase] extra not installed")
def test_tree_sitter_symbols_for_javascript(sample_repo, codebase_settings):
    indexer, store = _indexer(sample_repo, codebase_settings)
    indexer.build()
    assert store.get_file("web/widget.js").parser == "tree-sitter"
    symbols = {s.qualified_name: s for s in store.symbols_in("web/widget.js")}
    assert "ChatWidget" in symbols
    assert symbols["ChatWidget.render"].kind == "method"
    assert symbols["ChatWidget"].ref.end_line == 12
    assert "mount" in symbols
