"""Tests for the pooled and batched render paths in scripts/rerender_chapter.py (fake pool, no models)."""
import importlib.util
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.config import Settings
from src.discovery import ChunkDiscovery
from src.tts.batch import BatchReport
from src.tts.engines import chunk_seed

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "rerender_chapter.py"
_spec = importlib.util.spec_from_file_location("rerender_chapter", _SCRIPT)
rerender_chapter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rerender_chapter)


@dataclass
class FakeChunk:
    index: int
    text: str


class FakePool:
    built: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.renders = []
        self.closed = False
        FakePool.built.append(self)

    def render(self, text, output_path, seed=None):
        self.renders.append((text, output_path.name, seed))
        return output_path, 0.0

    def shutdown(self):
        self.closed = True


def test_pooled_render_sends_every_chunk_with_its_seed_on_the_chosen_engine(monkeypatch, tmp_path):
    monkeypatch.setattr(rerender_chapter, "RenderPool", FakePool)
    chunks = [FakeChunk(1, "first line"), FakeChunk(2, "second line")]

    rerender_chapter._synthesize_pooled(chunks, tmp_path, "chatterbox", 2, True, 0.0)

    pool = FakePool.built[-1]
    assert sorted(pool.renders) == [
        ("first line", "001.wav", chunk_seed(1)),
        ("second line", "002.wav", chunk_seed(2)),
    ]
    assert pool.kwargs["engine"] == "chatterbox"
    assert pool.kwargs["workers"] == 2
    assert pool.closed


@pytest.mark.parametrize("stock_failed, exports", [({}, [16]), ({1: "stock worker died"}, [])])
def test_failed_chunks_stop_the_export(monkeypatch, tmp_path, stock_failed, exports):
    """Catches the stock_failed check removed: export would drop the chunk and ship a silent hole."""
    exported = []

    def export_chapter(fid, book, ch, fmt):
        exported.append(ch)
        return tmp_path / "out.mp3"

    chapters = SimpleNamespace(get_raw_text=lambda *a: "A synthetic line.", save_normalized_text=lambda *a: None)
    monkeypatch.setattr(rerender_chapter, "get_chapter_discovery", lambda: chapters)
    monkeypatch.setattr(rerender_chapter, "get_chunk_discovery", lambda: ChunkDiscovery(books_dir=tmp_path))
    monkeypatch.setattr(rerender_chapter, "get_exporter", lambda: SimpleNamespace(export_chapter=export_chapter))
    monkeypatch.setattr(rerender_chapter, "render_chapter_batched",
                        lambda *a, **k: BatchReport(stock_failed=stock_failed))
    args = SimpleNamespace(batch=True, no_verify=True, workers=1, format="mp3")

    try:
        rerender_chapter._rerender("f1", 8, 16, "chatterbox", object(), object(), args)
    except SystemExit as exit_:
        assert "stock worker died" in str(exit_.code)

    assert exported == exports


@pytest.mark.parametrize("argv, configured, batches", [
    ([], True, True),
    ([], False, False),
    (["--engine", "xtts"], True, False),
    (["--workers", "2"], True, False),
    (["--no-batch"], True, False),
    (["--batch"], False, True),
])
def test_batch_is_the_default_for_chatterbox_only(monkeypatch, argv, configured, batches):
    """Catches batch defaulting on for `--engine xtts`, which would exit with an error."""
    rendered = []
    settings = Settings(_env_file=None, tts_engine="chatterbox", chatterbox_batch=configured)
    monkeypatch.setattr(rerender_chapter, "get_settings", lambda: settings)
    monkeypatch.setattr(rerender_chapter, "get_tts_engine", lambda engine: object())
    monkeypatch.setattr(rerender_chapter, "VllmBatchRenderer", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(rerender_chapter, "_rerender",
                        lambda fid, book, ch, engine, tts, renderer, args: rendered.append((renderer, args.batch)))
    monkeypatch.setattr("sys.argv", ["rerender_chapter.py", "f1", "8", "16", *argv])

    rerender_chapter.main()

    [(renderer, stamped_as_batch)] = rendered
    assert (renderer is not None) is batches
    assert stamped_as_batch is batches
