"""Model failures, offline re-runs, citations, masking, key routing, and CLI errors."""

from __future__ import annotations

import json
import re

import pytest
from conftest import FakeCodeModel
from typer.testing import CliRunner

from mt_code.cli import app
from mt_code.codebase.tools import build_codebase_tools
from mt_code.llm import AIMessage, StopAnalysis, build_chat
from mt_code.masking import MASK, mask_secrets

AGENT = "src/sample_app/agent.py"


class RefusingModel(FakeCodeModel):
    """Fails the named tasks with an error that is not a network failure."""

    def __init__(self, *tasks: str) -> None:
        super().__init__()
        self.refused = set(tasks)

    async def ainvoke(self, messages, **kwargs):
        task = re.search(r"Task: (\w+)", messages[0].content)
        if task and task[1] in self.refused:
            raise RuntimeError("the model declined the request")
        return await super().ainvoke(messages, **kwargs)


class ScriptedModel:
    model_id = "scripted"

    def __init__(self, reply: dict) -> None:
        self.reply = reply

    async def ainvoke(self, messages, **kwargs):
        return AIMessage(json.dumps(self.reply))


# -- 1. a failed model call falls back ------------------------------------- #
async def test_refusal_during_seed_falls_back(service_factory):
    service = service_factory(RefusingModel("docs_digest", "file_summary", "architecture"))
    resource_map = await service.seed()
    assert resource_map.architecture.is_fallback
    assert resource_map.coverage.files_failed > 0


async def test_refusal_during_ask_falls_back(service_factory):
    service = service_factory(RefusingModel("segment_analysis"))
    assert (await service.ask("What does the agent do?")).is_fallback


async def test_failed_summary_is_not_cached_as_a_model_reply(service_factory):
    model = RefusingModel("file_summary")
    service = service_factory(model)
    await service.summarize([AGENT])
    model.refused.clear()
    (summary,) = await service.summarize([AGENT])
    assert summary.description == f"Fake summary of {AGENT}."


class BudgetSpent(RuntimeError, StopAnalysis):
    pass


class SpentModel(FakeCodeModel):
    def __init__(self, *tasks: str) -> None:
        super().__init__()
        self.spent = set(tasks)

    async def ainvoke(self, messages, **kwargs):
        task = re.search(r"Task: (\w+)", messages[0].content)
        if task and task[1] in self.spent:
            raise BudgetSpent("out of budget")
        return await super().ainvoke(messages, **kwargs)


@pytest.mark.parametrize("task", ["docs_digest", "segment_analysis"])
async def test_a_hosts_stop_is_not_replaced_by_a_fallback(service_factory, task):
    service = service_factory(SpentModel(task))
    with pytest.raises(BudgetSpent):
        await (service.seed() if task == "docs_digest" else service.ask("What is this?"))


async def test_a_stop_at_the_narrative_keeps_the_report(service_factory):
    resource_map = await service_factory(SpentModel("report")).seed()
    assert resource_map.narrative is None and not resource_map.architecture.is_fallback


# -- 2. offline runs keep what a model wrote -------------------------------- #
@pytest.mark.parametrize("offline_model", [None, FakeCodeModel()])
async def test_offline_seed_keeps_model_output(service_factory, offline_model):
    written = await service_factory(FakeCodeModel()).seed()
    offline = await service_factory(offline_model, seed_llm_enabled=False).seed()
    assert offline.brief.purpose == written.brief.purpose
    assert offline.architecture.overview == "Fake architecture overview."

    def described(entries):
        return [(e.path, e.description) for e in entries]

    assert described(offline.files) == described(written.files)
    assert described(offline.directories) == described(written.directories)
    assert offline.coverage.llm_calls == 0


async def test_offline_seed_describes_changed_files_itself(service_factory, sample_repo):
    await service_factory(FakeCodeModel()).seed()
    with (sample_repo / AGENT).open("a") as handle:
        handle.write("\n\ndef added():\n    return 1\n")
    offline = await service_factory(None).seed()
    summaries = {f.path: f for f in offline.files}
    assert summaries[AGENT].description != f"Fake summary of {AGENT}."
    api = "src/sample_app/api.py"
    assert summaries[api].description == f"Fake summary of {api}."


# -- 3. citations name lines that were shown -------------------------------- #
async def test_path_only_citations_are_dropped(service_factory):
    model = ScriptedModel(
        {"answer": "a", "claims": [{"statement": "vague", "refs": [{"path": AGENT}]}]}
    )
    analysis = await service_factory(model).analyse([f"{AGENT}#L8-L12"], "Q")
    assert analysis.claims == []


async def test_citations_are_cut_to_the_shown_lines(service_factory):
    ref = {"path": AGENT, "start_line": 1, "end_line": 999}
    model = ScriptedModel({"answer": "a", "claims": [{"statement": "wide", "refs": [ref]}]})
    analysis = await service_factory(model).analyse([f"{AGENT}#L8-L12"], "Q")
    assert [r.label() for r in analysis.claims[0].refs] == [f"{AGENT}#L8-L12"]


async def test_diagnosis_drops_findings_without_lines(service_factory):
    path = "src/sample_app/api.py"
    findings = [
        {"title": "vague", "refs": [{"path": path}]},
        {"title": "cited", "refs": [{"path": path, "start_line": 1, "end_line": 999}]},
    ]
    service = service_factory(ScriptedModel({"findings": findings}), seed_llm_enabled=False)
    areas = [a for a in service.diagnosis_areas() if a.path == path]
    report = await service.diagnose(areas)
    assert [f.title for f in report.findings] == ["cited"]
    assert report.uncited_findings == 1
    assert report.findings[0].refs[0].end_line < 999


# -- 4. masking -------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('password = "correct horse battery"', "horse"),
        ("API_KEY=abcd1234efgh5678", "abcd1234"),
        ("export DB_PASSWORD=supersecretpw", "supersecretpw"),
        ("ENV SECRET_KEY=Zx81kQ0pLm3n", "Zx81"),
        ("  3 | API_KEY=abcd1234efgh5678", "abcd1234"),
        ("password=hunter2hunter2", "hunter2"),
        ("password: supersecretpw", "supersecretpw"),
        ('DB_PASSWORD = "Pa$$w0rd123"', "w0rd"),
        ('token = "my.real.secret.value"', "real"),
        ('password: str = "hunter2hunter2"', "hunter2"),
        ('if password == "hunter2hunter2":', "hunter2"),
        ("postgres://admin:p@ssw0rd@db/x", "ssw0rd"),
        ('{"Authorization": "Basic dXNlcjpwYXNzd29yZA=="}', "dXNlcj"),
    ],
)
def test_secrets_are_masked(text, secret):
    masked = mask_secrets(text)
    assert MASK in masked and secret not in masked


@pytest.mark.parametrize(
    "text",
    [
        'token_url = "/oauth/token-endpoint/v2"',
        'TOKEN_ENV = "ACCESS_TOKEN"',
        '"api_key": "x-api-key"',
        'password = "${DB_PASSWORD}"',
        'token = f"Bearer {value}"',
        'password_error = "Password is required"',
        "password = get_password()",
        "token = request.headers",
        "        api_key=api_key,",
        'key = os.environ["SECRET_KEY"]',
        "api_key: SecretStr",
        "max_tokens: int = 16_000_000",
        "postgres://admin:${PASSWORD}@db/x",
        '"tokenizer": "Splits text into words"',
        "Basic functionality and Bearer authentication",
    ],
)
def test_ordinary_code_is_not_masked(text):
    assert mask_secrets(text) == text


def test_masking_keeps_line_numbers():
    text = 'a\nAPI_KEY=abcd1234efgh5678\npassword: supersecretpw\nb = "x"\n'
    assert mask_secrets(text).count("\n") == text.count("\n")


def test_tool_results_are_masked(service_factory, fake_model, sample_repo):
    (sample_repo / "settings.py").write_text('PASSWORD = "hunter2hunter2"\n')
    service = service_factory(fake_model)
    tools = {tool.name: tool for tool in build_codebase_tools(service)}
    read = tools["code_read_lines"].invoke({"path": "settings.py", "start_line": 1, "end_line": 1})
    found = tools["code_search"].invoke({"pattern": "PASSWORD"})
    assert "hunter2" not in json.dumps([read, found])


# -- 5. provider keys stay with their provider ------------------------------ #
@pytest.fixture
def llm_env(monkeypatch):
    for key in ("API_KEY", "BASE_URL", "PROVIDER", "MODEL"):
        for name in (f"MT_CODE_LLM_{key}", f"LLM_{key}", f"MONAT_LLM_{key}"):
            monkeypatch.delenv(name, raising=False)
    for name in ("OPENAI_BASE_URL", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    return monkeypatch


def _key(spec: str) -> str:
    return build_chat(spec).api_key


def test_provider_keys_reach_their_own_server(llm_env):
    assert _key("openai:m") == "openai-key"
    assert _key("anthropic:m") == "anthropic-key"
    llm_env.setenv("LLM_BASE_URL", "https://api.openai.com/v1")
    assert _key("openai:m") == "openai-key"


def test_provider_keys_are_not_sent_elsewhere(llm_env):
    llm_env.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    assert _key("openai:m") == "not-needed"
    with pytest.raises(RuntimeError, match="LLM_API_KEY"):
        build_chat("anthropic:m")
    llm_env.setenv("LLM_API_KEY", "server-key")
    assert _key("openai:m") == "server-key"


def test_paired_anthropic_base_url_keeps_its_key(llm_env):
    llm_env.setenv("ANTHROPIC_BASE_URL", "https://gateway.example.test")
    assert _key("anthropic:m") == "anthropic-key"


# -- 6. CLI errors ----------------------------------------------------------- #
def test_cli_bracket_paths_and_bad_line_numbers(tmp_path, monkeypatch):
    monkeypatch.setenv("MT_CODE_DIR", str(tmp_path / "storage"))
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / "app" / "[id].py").write_text("x = 1\n")
    runner = CliRunner()
    shown = runner.invoke(app, ["read", str(root), "app/[id].py"])
    assert "app/[id].py#L1" in shown.output
    bad = runner.invoke(app, ["read", str(root), "app/[id].py", "--context", "abc"])
    assert bad.exit_code == 2 and not isinstance(bad.exception, ValueError)


# -- 7. provenance ----------------------------------------------------------- #
async def test_offline_map_does_not_name_a_model(service_factory, fake_model):
    resource_map = await service_factory(fake_model, seed_llm_enabled=False).seed()
    assert resource_map.architecture.provenance.model == "offline"
    assert {f.provenance.model for f in resource_map.files} == {"offline"}
    assert fake_model.calls == []
