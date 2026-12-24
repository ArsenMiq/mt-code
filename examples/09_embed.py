"""Use mt-code inside your own application, with your model, prompts, and logs.

Nothing here needs a key or a network: HostModel stands in for the model object
your application already has, and returns canned replies. The four things a host
usually supplies are marked 1 to 4.

    python examples/09_embed.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel

from mt_code import (
    DEFAULT_PROMPTS,
    AnalysisError,
    CodebaseService,
    CodebaseSettings,
    PromptTemplate,
    invoke_structured,
)

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/codebase/sample_app"


# 1. A model: any object with `ainvoke` that returns something with `.content`.
@dataclass
class HostReply:
    content: str


class HostModel:
    model_id = "host-model"  # recorded with every result and used in cache keys

    async def ainvoke(self, messages: Sequence[Any], **_kwargs: Any) -> HostReply:
        # A real host would send `message.role` and `message.content` to its provider.
        if "Task: owner" in messages[0].content:
            return HostReply(json.dumps({"team": "support", "reason": "It answers customers."}))
        return HostReply(json.dumps({"answer": "It normalizes the message, then builds a prompt."}))


# 2. Prompts: your own by name, the built-in ones for everything else.
@dataclass(frozen=True)
class HostPrompt:
    text: str
    metadata: dict[str, str]

    def format(self) -> str:
        return self.text


class HostPrompts:
    _own: ClassVar[dict[str, PromptTemplate]] = {
        "host/owner": HostPrompt(
            'Task: owner. Say which team owns this code. Return JSON: {"team": str, "reason": str}',
            {"version": "1"},
        )
    }

    def get(self, name: str, /) -> PromptTemplate:
        return self._own.get(name) or DEFAULT_PROMPTS.get(name)


class Owner(BaseModel):
    team: str
    reason: str


async def run(storage: Path) -> None:
    model, prompts = HostModel(), HostPrompts()
    # 3. Settings: keep the index with your application's own data.
    settings = CodebaseSettings.from_env().with_overrides({"storage_dir": storage})

    with CodebaseService(SAMPLE, model, settings, prompts=prompts) as service:
        # The index works without the model. seed() stays offline by default.
        resource_map = await service.seed()
        print("purpose:", resource_map.brief.purpose)

        ref = "src/sample_app/agent.py::SupportAgent.answer"
        analysis = await service.analyse([ref], "What does this do?")
        print("answer:", analysis.answer)

        # Your own question, validated against your own schema.
        code = service.read_symbol(ref).result
        assert code is not None
        try:
            owner = await invoke_structured(
                model,
                "host/owner",
                {"purpose": resource_map.brief.purpose},
                Owner,
                blocks=[(code.ref.label(), code.text)],
                timeout_s=settings.llm_timeout_s,
                prompts=prompts,
            )
        except AnalysisError as exc:
            raise SystemExit(f"no usable reply: {exc}") from exc
        print("owner:", owner.team, "-", owner.reason)


def main() -> None:
    # 4. Logs: mt-code installs no handler, so its records go wherever yours do.
    logging.basicConfig(level="INFO", format="host log | %(name)s | %(message)s")
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory)))


if __name__ == "__main__":
    main()
