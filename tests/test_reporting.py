"""Formats, diagrams, and model narratives with their static fallback."""

from __future__ import annotations

import json

import pytest
from conftest import FakeCodeModel
from typer.testing import CliRunner

from mt_code.cli import app
from mt_code.llm import AIMessage
from mt_code.reporting import FORMATS, render, render_diagnosis, render_markdown


class ReviewingModel(FakeCodeModel):
    """Two findings in ``api.py``; ``sections`` overrides the narrative's layout."""

    def __init__(self, sections: list[dict] | None = None, summary: str = "Two problems.") -> None:
        super().__init__()
        self.sections = sections
        self.summary = summary

    async def ainvoke(self, messages, **kwargs):
        system = messages[0].content
        if "Task: diagnosis" in system:
            ref = {"path": "src/sample_app/api.py", "start_line": 1, "end_line": 999}
            findings = [
                {"title": "Alpha <b>", "severity": "high", "refs": [ref]},
                {"title": "Beta", "severity": "low", "refs": [ref]},
            ]
            return AIMessage(json.dumps({"findings": findings}))
        if "Task: report" in system and self.sections is not None:
            return AIMessage(json.dumps({"summary": self.summary, "sections": self.sections}))
        return await super().ainvoke(messages, **kwargs)


async def _diagnose(service_factory, model):
    service = service_factory(model)
    areas = [a for a in service.diagnosis_areas() if a.path == "src/sample_app/api.py"]
    return service, await service.diagnose(areas)


async def test_map_uses_the_narrative_and_keeps_the_facts(service_factory):
    service = service_factory(FakeCodeModel())
    resource_map = await service.seed()
    text = render_markdown(resource_map, "sample")
    assert "Fake report summary." in text and "## Start here" in text
    assert "### Components" in text and "### Main workflow" in text and "## Files" in text
    assert service.markdown_path.read_text().count("### Components") == 1


async def test_offline_run_reuses_the_narrative(service_factory):
    await service_factory(FakeCodeModel()).seed()
    offline = await service_factory(None).seed()
    assert offline.narrative is not None
    assert offline.coverage.llm_calls == 0


async def test_map_without_a_model_is_static(service_factory):
    resource_map = await service_factory(None).seed()
    assert resource_map.narrative is None
    assert "## Architecture" in render_markdown(resource_map, "sample")


async def test_diagnosis_findings_follow_the_narrative_order(service_factory):
    sections = [
        {"title": "# Minor", "text": "![x](http://evil.test/a) <img>", "items": ["F2"]},
        {"title": "Major", "items": ["F1"]},
    ]
    _service, report = await _diagnose(service_factory, ReviewingModel(sections))
    text = render_diagnosis(report, "sample")
    assert (
        text.index("## Minor") < text.index("Beta") < text.index("## Major") < text.index("Alpha")
    )
    assert "![" not in text and "<img>" not in text and "](http" not in text
    assert "src/sample_app/api.py#L" in text


@pytest.mark.parametrize(
    "sections",
    [
        [{"title": "Lost one", "items": ["F1"]}],
        [{"title": "Invented", "items": ["F1", "F2", "F3"]}],
        [{"title": "Repeated", "items": ["F1", "F1", "F2"]}],
    ],
)
async def test_incomplete_narrative_falls_back_to_static(service_factory, sections):
    _service, report = await _diagnose(service_factory, ReviewingModel(sections))
    assert report.narrative is None
    text = render_diagnosis(report, "sample")
    assert "## Findings" in text and "Alpha" in text and "Beta" in text


async def test_narrative_model_failure_falls_back_to_static(service_factory):
    _service, report = await _diagnose(service_factory, ReviewingModel(sections=[], summary=""))
    assert report.narrative is None and len(report.findings) == 2


async def test_every_format_and_saved_file(service_factory):
    service, report = await _diagnose(service_factory, ReviewingModel())
    resource_map = service.resource_map()
    for document in (resource_map, report):
        outputs = {fmt: render(document, fmt, "sample") for fmt in FORMATS}
        assert outputs["md"].startswith("# ")
        assert json.loads(outputs["json"])["snapshot"]["id"]
        assert outputs["mermaid"].startswith("flowchart LR")
    assert "<b>" not in render(report, "mermaid", "sample")
    for path in (service.markdown_path, service.diagnosis_path):
        assert path.with_suffix(".mmd").read_text().startswith("flowchart LR")


async def test_diagram_shows_component_imports(service_factory):
    resource_map = await service_factory(None).seed()
    assert resource_map.imports["src/sample_app/api.py"]
    assert " --> " in render(resource_map, "mermaid", "sample")


def test_cli_formats(sample_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("MT_CODE_DIR", str(tmp_path / "storage"))
    runner = CliRunner()
    root = str(sample_repo)
    printed = runner.invoke(app, ["analyze", root, "--offline", "--format", "mermaid"])
    assert printed.exit_code == 0 and printed.stdout.startswith("flowchart LR")
    document = runner.invoke(app, ["analyze", root, "--offline", "--format", "json"])
    assert json.loads(document.stdout)["files"]
    target = tmp_path / "map.mmd"
    written = runner.invoke(
        app, ["analyze", root, "--offline", "--format", "mermaid", "--out", str(target)]
    )
    assert written.exit_code == 0 and target.read_text().startswith("flowchart LR")
    assert runner.invoke(app, ["analyze", root, "--offline", "--format", "pdf"]).exit_code == 2
