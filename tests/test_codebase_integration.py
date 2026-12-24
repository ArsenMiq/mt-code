"""Segment analysis, codebase tools, and the CLI."""

from __future__ import annotations

from conftest import FakeCodeModel
from typer.testing import CliRunner

from mt_code.cli import app
from mt_code.codebase import CodeAccessError
from mt_code.codebase.tools import build_codebase_tools


async def test_analyse_keeps_only_claims_inside_segments(service_factory, fake_model):
    service = service_factory(fake_model)
    await service.seed()
    analysis = await service.analyse(
        ["src/sample_app/agent.py::SupportAgent.answer"], "What happens?"
    )
    assert [c.statement for c in analysis.claims] == ["Inside the segment."]
    assert analysis.claims[0].refs[0].path == "src/sample_app/agent.py"
    assert analysis.confidence == 1.0
    assert analysis.follow_up_refs[0].symbol == "normalize"
    event = service.events()[-1]
    assert event["type"] == "analysis" and event["payload"]["dropped_refs"] == 1


async def test_analyse_accepts_ranges_and_model_override(service_factory, fake_model):
    failing = FakeCodeModel(fail_tasks=frozenset({"segment_analysis"}))
    service = service_factory(failing)
    fallen_back = await service.analyse(["src/sample_app/agent.py#L8-L17"], "Structure?")
    assert fallen_back.confidence == 0.1
    assert any("SupportAgent.answer" in c.statement for c in fallen_back.claims)
    online = await service.analyse(["src/sample_app/agent.py:8-17"], "Q", model=fake_model)
    assert online.provenance.model == "fake-code"


async def test_analyse_rejects_unknown_refs(service_factory, fake_model):
    service = service_factory(fake_model)
    try:
        await service.analyse(["../outside.py#L1-L2"], "Q")
    except CodeAccessError:
        pass
    else:
        raise AssertionError("escape was not rejected")


async def test_tools_are_bound_and_return_refs(service_factory, fake_model):
    service = service_factory(fake_model)
    tools = {tool.name: tool for tool in build_codebase_tools(service)}
    assert set(tools) == {
        "code_read_lines",
        "code_read_symbol",
        "code_context_view",
        "code_outline",
        "code_search",
        "code_find_references",
        "code_repo_map",
        "code_relevant",
        "code_analyse",
    }
    read = tools["code_read_symbol"].invoke({"symbol": "build_prompt"})
    assert read["result"]["result"]["ref"]["path"] == "src/sample_app/agent.py"
    refused = tools["code_read_lines"].invoke({"path": ".env", "start_line": 1, "end_line": 1})
    assert "error" in refused
    analysed = await tools["code_analyse"].ainvoke(
        {"refs": ["src/sample_app/agent.py::build_prompt"], "question": "What?"}
    )
    assert analysed["result"]["claims"]


def test_cli_code_commands(sample_repo, tmp_path, monkeypatch, configured_llm):
    monkeypatch.setenv("MT_CODE_DIR", str(tmp_path / "cli-storage"))
    runner = CliRunner()
    root = str(sample_repo)

    seeded = runner.invoke(app, ["code", "seed", root, "-y"])
    assert seeded.exit_code == 0, seeded.output
    assert "Seeded" in seeded.output

    read = runner.invoke(app, ["code", "read", root, "src/sample_app/agent.py", "--lines", "8:9"])
    assert read.exit_code == 0 and "class SupportAgent" in read.output

    symbol = runner.invoke(app, ["code", "read", root, "--symbol", "SupportAgent.answer"])
    assert "def answer" in symbol.output

    refs = runner.invoke(app, ["code", "refs", root, "normalize"])
    assert "SupportAgent.answer" in refs.output

    refused = runner.invoke(app, ["code", "read", root, ".env"])
    assert refused.exit_code == 1

    ask = runner.invoke(
        app,
        ["code", "ask", root, "Structure?", "-r", "src/sample_app/agent.py::build_prompt", "-y"],
    )
    # The stub model replies "{}", so this is the structural fallback, reported as a failure.
    assert ask.exit_code == 1 and "confidence" in ask.output

    features = runner.invoke(app, ["code", "features", root])
    assert '"has_http_routes": true' in features.output
