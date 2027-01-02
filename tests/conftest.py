"""Shared fixtures for codebase-intelligence tests."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from mt_code.codebase import CodebaseService, CodebaseSettings
from mt_code.llm import AIMessage, Chat, ChatMessage

FIXTURE = Path(__file__).parent / "fixtures" / "codebase" / "sample_app"


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    """A copy of the fixture plus files git cannot carry: secrets, binaries, symlinks."""
    root = tmp_path / "sample_app"
    shutil.copytree(FIXTURE, root)
    (root / "ignored").mkdir(exist_ok=True)
    (root / "ignored" / "secret.py").write_text('API_KEY = "must-never-be-read"\n')
    (root / ".env").write_text("OPENAI_API_KEY=sk-should-never-be-read\n")
    (root / "src" / "sample_app" / "blob.py").write_bytes(b"x = 1\n\x00\x01binary")
    (root / "src" / "sample_app" / "linked.py").symlink_to(root / "src" / "sample_app" / "utils.py")
    (root / "outside.py").write_text("print('outside')\n")
    return root


@pytest.fixture
def codebase_settings(tmp_path: Path) -> CodebaseSettings:
    return CodebaseSettings(
        storage_dir=tmp_path / "storage",
        concurrency=2,
        seed_llm_enabled=True,
    )


class FakeCodeModel:
    """Deterministic stand-in for a real model, keyed on the prompt's ``Task:`` line.

    Returns plausible JSON, deliberately including references that must be
    rejected (unknown files, out-of-range lines, claims outside segments).
    """

    model_id = "fake-code"

    def __init__(
        self,
        fail_tasks: frozenset[str] = frozenset(),
        bad_first_reply: bool = False,
    ) -> None:
        self.fail_tasks = fail_tasks
        self.bad_first_reply = bad_first_reply
        self._calls: list[str] = []

    @property
    def calls(self) -> list[str]:
        return self._calls

    def _reply(self, messages: list[ChatMessage]) -> ChatMessage:
        system = messages[0].content
        task = re.search(r"Task: (\w+)", system)
        name = task.group(1) if task else "unknown"
        self._calls.append(name)
        retrying = len(messages) > 2
        if name in self.fail_tasks or (self.bad_first_reply and not retrying):
            text = "not json at all"
        else:
            human = messages[1].content
            context = json.loads(human.split("\n\n")[1])
            text = json.dumps(getattr(self, f"_{name}")(context, human))
        return ChatMessage(role="assistant", content=text)

    def invoke(self, messages: list[ChatMessage], **kwargs: Any) -> ChatMessage:
        del kwargs
        return self._reply(list(messages))

    async def ainvoke(self, messages: list[ChatMessage], **kwargs: Any) -> ChatMessage:
        del kwargs
        return self._reply(list(messages))

    @staticmethod
    def _docs_digest(context: dict, human: str) -> dict:
        del context, human
        return {
            "purpose": "Customer support assistant (fake brief).",
            "claimed_components": ["API", "agent"],
            "run_commands": ["sample-app --port 8000"],
            "frameworks": ["fastapi"],
            "external_services": ["openai"],
        }

    @staticmethod
    def _data_summary(context: dict, human: str) -> dict:
        del human
        path = context["file"]["path"]
        return {
            "description": f"Fake data summary of {path}.",
            "role": "documentation" if path.endswith(".md") else "configuration",
            "entities": [
                {
                    "name": "sample-app",
                    "type": "command",
                    "refs": [{"path": path, "start_line": 1, "end_line": 1}],
                },
                {
                    "name": "ghost",
                    "type": "bogus",
                    "refs": [{"path": "ghost.md", "start_line": 1, "end_line": 1}],
                },
            ],
            "facts": [
                {
                    "statement": "Stated on line 1.",
                    "refs": [{"path": path, "start_line": 1, "end_line": 1}],
                }
            ],
            "relates_to": ["src/sample_app/api.py", "does/not/exist.py"],
            "security_note": None,
        }

    @staticmethod
    def _aspects(context: dict, human: str) -> dict:
        del human
        first = context["files"][0]["path"]
        return {
            "aspects": [
                {
                    "name": "Entry",
                    "definition": "Where requests come in.",
                    "items": [
                        {
                            "text": "Grounded item.",
                            "refs": [{"path": first, "start_line": 1, "end_line": 1}],
                        },
                        {
                            "text": "Ungrounded item.",
                            "refs": [{"path": "ghost.py", "start_line": 1, "end_line": 1}],
                        },
                    ],
                },
                {
                    "name": "Empty",
                    "definition": "Nothing cited.",
                    "items": [{"text": "x", "refs": []}],
                },
            ]
        }

    @staticmethod
    def _file_summary(context: dict, human: str) -> dict:
        del human
        path = context["file"]["path"]
        return {
            "description": f"Fake summary of {path}.",
            "role": "API" if path.endswith("api.py") else "service",
            "key_symbols": context["file"]["symbols"][:2],
            "dependencies": {},
            "developer_note": None,
            "security_note": "chat input reaches the agent" if path.endswith("api.py") else None,
        }

    @staticmethod
    def _directory_summary(context: dict, human: str) -> dict:
        del human
        return {"description": f"Fake directory {context['directory']}."}

    @staticmethod
    def _architecture(context: dict, human: str) -> dict:
        del human
        entry = context["entrypoints"][0]
        steps = []
        for order, step in enumerate(context["call_paths"][0] if context["call_paths"] else []):
            steps.append(
                {
                    "order": order + 1,
                    "description": f"Run {step['symbol']}",
                    "refs": [
                        {
                            "path": step["path"],
                            "start_line": step["start_line"],
                            "end_line": step["end_line"],
                            "symbol": step["symbol"],
                        }
                    ],
                }
            )
        steps.append(
            {
                "order": len(steps) + 1,
                "description": "Bogus step",
                "refs": [{"path": "src/sample_app/api.py", "start_line": 9999, "end_line": 10000}],
            }
        )
        return {
            "overview": "Fake architecture overview.",
            "components": [
                {
                    "name": "API",
                    "responsibility": "HTTP routes",
                    "paths": ["src/sample_app/api.py", "does/not/exist.py", "src/sample_app"],
                }
            ],
            "entrypoints": [
                {
                    "path": entry["path"],
                    "start_line": entry["start_line"],
                    "end_line": entry["end_line"],
                },
                {"path": "ghost.py", "start_line": 1, "end_line": 2},
            ],
            "main_workflow": steps,
            "external_integrations": ["openai"],
            "trust_boundaries": ["POST /chat accepts untrusted text"],
            "open_questions": ["Who may call /chat?"],
        }

    @staticmethod
    def _report(context: dict, human: str) -> dict:
        del human
        return {
            "summary": "Fake report summary.",
            "sections": [{"title": "Start here", "text": "Fake intro.", "items": context["items"]}],
        }

    @staticmethod
    def _segment_analysis(context: dict, human: str) -> dict:
        del human
        segment = context["segments"][0]
        return {
            "answer": "The segment normalizes input before retrieval.",
            "claims": [
                {
                    "statement": "Inside the segment.",
                    "refs": [
                        {
                            "path": segment["path"],
                            "start_line": segment["start_line"],
                            "end_line": segment["start_line"],
                        }
                    ],
                },
                {
                    "statement": "Outside the segment.",
                    "refs": [
                        {"path": "src/sample_app/retriever.py", "start_line": 1, "end_line": 2}
                    ],
                },
            ],
            "follow_up_refs": [{"path": "src/sample_app/utils.py", "symbol": "normalize"}],
            "confidence": 1.7,
        }


@pytest.fixture
def fake_model() -> FakeCodeModel:
    return FakeCodeModel()


@pytest.fixture
def configured_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the CLI at a model whose replies are empty JSON, with no network."""
    from mt_code.llm import LLM

    async def ainvoke(self, messages, **kwargs):
        del self, messages, kwargs
        return AIMessage("{}")

    monkeypatch.setattr(LLM, "ainvoke", ainvoke)
    monkeypatch.setenv("MT_CODE_LLM_PROVIDER", "openai")
    monkeypatch.setenv("MT_CODE_LLM_MODEL", "test-model")
    for key in (
        "MT_CODE_LLM_API_KEY",
        "MT_CODE_LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_BASE_URL",
        "LLM_TIMEOUT_S",
        "MONAT_LLM_API_KEY",
        "MONAT_LLM_BASE_URL",
        "MONAT_LLM_MODEL",
        "MONAT_CODEBASE_LLM_MODEL",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def service_factory(sample_repo: Path, codebase_settings: CodebaseSettings):
    created: list[CodebaseService] = []

    def make(model: Chat, **overrides: Any) -> CodebaseService:
        settings = codebase_settings.with_overrides(overrides)
        service = CodebaseService(sample_repo, model, settings)
        created.append(service)
        return service

    yield make
    for service in created:
        service.close()
