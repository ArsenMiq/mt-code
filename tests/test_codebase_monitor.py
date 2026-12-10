"""Phase 5: refresh, ChangeSet, targeted invalidation, watching."""

from __future__ import annotations

import asyncio
import sys

from conftest import FakeCodeModel

AGENT = "src/sample_app/agent.py"


async def test_refresh_reports_changes_and_marks_dependents_stale(
    service_factory, sample_repo, fake_model
):
    service = service_factory(fake_model)
    await service.seed()
    path = sample_repo / AGENT
    path.write_text(path.read_text() + "\n\ndef added_helper():\n    return 1\n")

    changes = await service.refresh(resummarize=False)
    assert changes.modified == [AGENT]
    assert f"{AGENT}::added_helper" in changes.affected_symbols
    assert f"file:{AGENT}" in changes.stale_summaries
    assert {"directory:src", "directory:src/sample_app"} <= set(changes.stale_summaries)
    assert "architecture" in changes.stale_summaries  # agent.py is a top-ranked file
    assert service.events()[-1]["type"] == "refresh"


async def test_resummarize_recomputes_only_what_changed(service_factory, sample_repo, fake_model):
    service = service_factory(fake_model)
    await service.seed()
    before = len(fake_model.calls)
    path = sample_repo / AGENT
    path.write_text(path.read_text() + "\n# touched\n")

    await service.refresh(resummarize=True)
    new_calls = fake_model.calls[before:]
    assert new_calls.count("file_summary") == 1
    assert new_calls.count("docs_digest") == 0
    assert new_calls.count("directory_summary") == 2  # src/sample_app and src
    assert new_calls.count("architecture") == 1


async def test_unrelated_change_keeps_architecture(service_factory, sample_repo, fake_model):
    service = service_factory(fake_model, stale_top_files=3)
    await service.seed()
    (sample_repo / "web" / "widget.js").write_text("// changed\nfunction mount() {}\n")
    changes = await service.refresh(resummarize=False)
    assert "architecture" not in changes.stale_summaries
    assert "directory:web" in changes.stale_summaries


async def test_added_and_deleted_files(service_factory, sample_repo, fake_model):
    service = service_factory(fake_model)
    await service.seed()
    (sample_repo / "src" / "sample_app" / "new_mod.py").write_text("def fresh():\n    pass\n")
    (sample_repo / "src" / "sample_app" / "retriever.py").unlink()
    changes = await service.refresh(resummarize=True)
    assert changes.added == ["src/sample_app/new_mod.py"]
    assert changes.deleted == ["src/sample_app/retriever.py"]
    assert "file:src/sample_app/retriever.py" in changes.stale_summaries
    paths = {f.path for f in service.resource_map().files}
    assert "src/sample_app/new_mod.py" in paths
    assert "src/sample_app/retriever.py" not in paths
    assert service.store.get_summary("file", "src/sample_app/retriever.py") is None


async def test_noop_refresh_is_empty(service_factory):
    service = service_factory(FakeCodeModel())
    await service.seed()
    changes = await service.refresh()
    assert changes.is_empty
    assert changes.from_snapshot == changes.to_snapshot


async def test_watch_falls_back_to_polling(service_factory, sample_repo, monkeypatch):
    monkeypatch.setitem(sys.modules, "watchfiles", None)
    service = service_factory(FakeCodeModel(), poll_interval_s=0.05)
    await service.seed()
    stop = asyncio.Event()
    stream = service.watch(stop_event=stop, resummarize=False)

    async def touch() -> None:
        await asyncio.sleep(0.1)
        (sample_repo / "src" / "sample_app" / "utils.py").write_text(
            "def normalize(t):\n    return t\n"
        )

    toucher = asyncio.create_task(touch())
    changes = await asyncio.wait_for(anext(stream), timeout=5)
    stop.set()
    await toucher
    assert changes.modified == ["src/sample_app/utils.py"]
