"""Phase 2: guarded reads, navigation, entry points, ranking, repo map."""

from __future__ import annotations

import sys
import warnings

import pytest
from conftest import FakeCodeModel

from mt_code.codebase import CodeAccessError
from mt_code.codebase.graph.entrypoints import detect_entrypoints
from mt_code.codebase.graph.pagerank import pagerank
from mt_code.codebase.graph.repomap import estimate_tokens


@pytest.fixture
def service(service_factory):
    return service_factory(FakeCodeModel())


@pytest.mark.parametrize(
    "path",
    [
        "../outside.py",
        "/etc/passwd",
        "src/sample_app/linked.py",
        "src/sample_app/blob.py",
        "ignored/secret.py",
        ".env",
        "src/../../x.py",
    ],
)
def test_guard_refuses_unsafe_or_ineligible_paths(service, path):
    with pytest.raises(CodeAccessError):
        service.read_file(path)


def test_absolute_path_inside_root_is_allowed(service, sample_repo):
    result = service.read_lines(str(sample_repo / "src/sample_app/utils.py"), 4, 4)
    assert result.ref.path == "src/sample_app/utils.py"
    assert "def normalize" in result.text


def test_line_reads_are_numbered_and_tied_to_hashes(service):
    lines = service.read_lines("src/sample_app/agent.py", 8, 9)
    assert lines.text.splitlines()[0].startswith("8 | class SupportAgent")
    assert lines.ref.sha256 and (lines.ref.start_line, lines.ref.end_line) == (8, 9)
    assert service.read_until("src/sample_app/agent.py", 3).ref.end_line == 3
    tail = service.read_from("src/sample_app/agent.py", 20)
    assert tail.ref.end_line == 22
    with pytest.raises(CodeAccessError):
        service.read_lines("src/sample_app/agent.py", 500, 510)


def test_reads_are_truncated_at_the_cap(service_factory, sample_repo):
    (sample_repo / "long.py").write_text("".join(f"x{i} = {i}\n" for i in range(50)))
    service = service_factory(FakeCodeModel(), max_read_lines=10)
    result = service.read_file("long.py")
    assert result.truncated
    assert result.ref.end_line == 10


def test_read_symbol_exact_ambiguous_and_path_scoped(service, sample_repo):
    lookup = service.read_symbol("SupportAgent.answer")
    assert lookup.result is not None
    assert lookup.result.ref.symbol == "SupportAgent.answer"
    assert "def answer" in lookup.result.text
    (sample_repo / "src" / "sample_app" / "extra.py").write_text(
        "def normalize(x):\n    return x\n"
    )
    service._refresh_index()
    ambiguous = service.read_symbol("normalize")
    assert ambiguous.result is None and len(ambiguous.matches) == 2
    scoped = service.read_symbol("src/sample_app/utils.py::normalize")
    assert scoped.result is not None


def test_outline_and_context_view_fold_bodies(service):
    outline = service.outline("src/sample_app/agent.py")
    assert "class SupportAgent" in outline.text
    assert "def build_prompt" in outline.text
    assert "joined =" not in outline.text
    view = service.context_view("src/sample_app/agent.py", [16], pad=0)
    assert "class SupportAgent" in view.text
    assert "def answer" in view.text
    assert "lookup_order(text)" in view.text


def test_outline_shows_the_signature_of_decorated_definitions(service, sample_repo):
    (sample_repo / "src" / "sample_app" / "decorated.py").write_text(
        "@register(\n"
        '    name="Handler",\n'
        ")\n"
        "class Handler:\n"
        '    @route("/run")\n'
        "    @cached\n"
        "    async def run(self) -> None:\n"
        "        body = 1\n"
    )
    outline = service.outline("src/sample_app/decorated.py").text
    for expected in ("@register(", "class Handler:", '@route("/run")', "async def run(self)"):
        assert expected in outline
    assert "body = 1" not in outline
    view = service.context_view("src/sample_app/decorated.py", [8], pad=0).text
    assert "class Handler:" in view and "async def run(self)" in view
    assert "def lookup_order" in service.outline("src/sample_app/tools.py").text


def test_changed_file_is_reindexed_on_read(service, sample_repo):
    service.ensure_index()
    target = sample_repo / "src" / "sample_app" / "utils.py"
    target.write_text("def normalize(text):\n    return text\n\n\ndef extra():\n    pass\n")
    lookup = service.read_symbol("extra")
    assert lookup.result is not None
    assert lookup.result.ref.start_line == 5


def test_search_text_with_glob(service):
    hits = service.search_text(r"def \w+", glob="src/**/*.py")
    assert hits and all(h.ref.path.startswith("src/") for h in hits)
    assert not service.search_text("must-never-be-read")
    with pytest.raises(CodeAccessError):
        service.search_text("(unclosed")


def test_callers_and_callees_are_import_resolved(service):
    callers = service.callers("normalize")
    by_caller = {c.caller: c for c in callers}
    assert by_caller["SupportAgent.answer"].confidence == "resolved"
    assert by_caller["lookup_order"].confidence == "resolved"
    callees = {c.callee: c for c in service.callees("SupportAgent.answer")}
    assert callees["normalize"].target.path == "src/sample_app/utils.py"
    assert callees["build_prompt"].confidence == "resolved"
    assert "lookup_order" in callees


def test_attribute_calls_on_external_modules_do_not_resolve_locally(service, sample_repo):
    (sample_repo / "src" / "sample_app" / "runner.py").write_text(
        "import asyncio\n\n\n"
        "def run():\n    return 1\n\n\n"
        "def main():\n    asyncio.run(go())\n    return run()\n\n\n"
        "async def go():\n    pass\n"
    )
    service.ensure_index()
    callees = service.callees("main", path="src/sample_app/runner.py")
    run_edges = [c for c in callees if c.callee == "run"]
    assert [c.ref.start_line for c in run_edges] == [10]
    callers = service.callers("run", path="src/sample_app/runner.py")
    in_runner = {
        c.ref.start_line: c.confidence for c in callers if c.ref.path.endswith("runner.py")
    }
    assert in_runner == {10: "resolved"}


def test_target_source_warnings_are_not_emitted(service, sample_repo):
    (sample_repo / "src" / "sample_app" / "escapes.py").write_text(
        '"""Module doc."""\n\nPATTERN = "\\*"\n\n\ndef star():\n    return PATTERN\n'
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        service.ensure_index()
    assert not [w for w in caught if issubclass(w.category, SyntaxWarning)]
    assert service.read_symbol("star").result is not None


def test_entrypoints_cover_scripts_main_routes_and_tools(service):
    service.ensure_index()
    found = detect_entrypoints(service.store, service.load_text)
    kinds = {(e.kind, e.ref.path) for e in found}
    assert ("console_script", "src/sample_app/cli.py") in kinds
    assert ("main_block", "src/sample_app/cli.py") in kinds
    assert ("http_route", "src/sample_app/api.py") in kinds
    assert ("agent_tool", "src/sample_app/tools.py") in kinds
    route = next(e for e in found if e.kind == "http_route")
    assert route.detail == "POST /chat"


def test_works_without_the_codebase_extra(service_factory, monkeypatch):
    for module in ("grep_ast", "grep_ast.tsl", "tree_sitter", "watchfiles"):
        monkeypatch.setitem(sys.modules, module, None)
    service = service_factory(FakeCodeModel())
    assert service.read_symbol("SupportAgent.answer").result is not None
    assert service.store.get_file("web/widget.js").parser == "none"
    view = service.context_view("src/sample_app/agent.py", [16], pad=0)
    assert "class SupportAgent" in view.text and "def answer" in view.text
    assert "█" in view.text and "⋮" in view.text
    assert "def build_prompt" in service.outline("src/sample_app/agent.py").text


def test_pagerank_sums_to_one_and_respects_personalization():
    edges = {("a", "b"): 1.0, ("b", "c"): 1.0, ("c", "a"): 1.0, ("d", "a"): 1.0}
    ranks = pagerank(["a", "b", "c", "d"], edges)
    assert abs(sum(ranks.values()) - 1.0) < 1e-6
    focused = pagerank(["a", "b", "c", "d"], edges, {"d": 1.0})
    assert focused["d"] > ranks["d"]


def test_repo_map_respects_budget_and_focus(service):
    full = service.repo_map(max_tokens=200)
    assert full and estimate_tokens(full) <= 230
    focused = service.repo_map(focus_terms=["retrieval policy"], max_tokens=120)
    assert "retriever.py" in focused
    refs = service.relevant_code("order lookup", k=3)
    assert refs[0].symbol == "lookup_order"
