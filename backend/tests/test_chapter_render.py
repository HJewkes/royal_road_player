"""ChapterRenderer staging a queued chapter's takes, with fake vLLM and stock renderers.

The fake batch renderer writes a one-byte-per-label "wav" for every chunk it is
asked for; the early-stop guard is patched to flag the ones labelled short.
"""

import asyncio
from pathlib import Path

import pytest

from src.discovery import ChunkDiscovery
from src.queue.processor import JobQueue, JobStatus
from src.tts.batch import TakeResult
from src.tts.chapter_render import ChapterRenderer
from src.tts.profiles import T1

CHAPTER = ("f1", 8, 16)
TEXTS = [(1, "The lantern swung."), (2, "Nobody spoke."), (3, "The tide turned.")]


class Killed(BaseException):
    """The backend dying: nothing in the pipeline may catch it."""


class FakeVllm:
    profile = T1

    def __init__(self, flagged=(), dies=False):
        self.flagged, self.dies = set(flagged), dies
        self.requested: list[list[int]] = []
        self.leftovers: list[str] = []
        self.closed = False

    def render_chapter(self, chunks, out_dir, seeds=None):
        if not self.requested:
            self.leftovers = [path.name for path in Path(out_dir).iterdir()]
        self.requested.append([index for index, _ in chunks])
        takes = []
        for index, _ in chunks:
            path = Path(out_dir) / f"{index:03d}.wav"
            path.write_text("short" if index in self.flagged else "vllm")
            takes.append(TakeResult(index, path, ok=True))
        if self.dies:
            raise Killed
        return takes

    def close(self):
        self.closed = True


class FakeStock:
    def __init__(self, fails=False):
        self.fails = fails

    def synthesize(self, text, output_path, seed=None):
        if self.fails:
            raise RuntimeError("stock worker died")
        Path(output_path).write_text("stock")
        return output_path, 0.1


@pytest.fixture(autouse=True)
def short_takes_are_flagged(monkeypatch):
    monkeypatch.setattr("src.tts.batch.take_shortfall",
                        lambda text, path, profile: 1.0 if path.read_text() == "short" else None)


@pytest.fixture
def discovery(tmp_path):
    discovery = ChunkDiscovery(books_dir=tmp_path)
    discovery.save_chunks(*CHAPTER, TEXTS)
    return discovery


def _render(discovery, vllm, stock=None):
    renderer = ChapterRenderer(verify=False, renderer=vllm, stock_factory=lambda: stock or FakeStock())
    pending = [(c.index, c.text) for c in discovery.get_pending_chunks(*CHAPTER)]
    return renderer.render(pending, discovery.get_chunks_dir(*CHAPTER))


def _wavs(discovery):
    return {path.name: path.read_text() for path in discovery.get_chunks_dir(*CHAPTER).glob("*.wav")}


def test_interrupted_render_leaves_no_unchecked_takes_in_chunks(discovery):
    """Catches rendering straight into chunks/: the flagged take would look finished and
    ship on resume. Also catches a leftover .render/ not being cleared."""
    with pytest.raises(Killed):
        _render(discovery, FakeVllm(flagged={2}, dies=True))

    assert _wavs(discovery) == {}
    assert [c.index for c in discovery.get_pending_chunks(*CHAPTER)] == [1, 2, 3]

    resumed = FakeVllm()
    assert _render(discovery, resumed) == {}
    assert resumed.leftovers == []
    assert _wavs(discovery) == {"001.wav": "vllm", "002.wav": "vllm", "003.wav": "vllm"}
    assert not (discovery.get_chunks_dir(*CHAPTER).parent / ".render").exists()


def test_flagged_take_is_replaced_by_its_stock_retake(discovery):
    assert _render(discovery, FakeVllm(flagged={2})) == {}

    assert _wavs(discovery) == {"001.wav": "vllm", "002.wav": "stock", "003.wav": "vllm"}


def test_resume_renders_only_pending_chunks(discovery):
    """Catches re-rendering the whole chapter, or touching a chunk that already has audio."""
    (discovery.get_chunks_dir(*CHAPTER) / "001.wav").write_text("finished earlier")
    vllm = FakeVllm()

    _render(discovery, vllm)

    assert vllm.requested == [[2, 3]]
    assert _wavs(discovery) == {"001.wav": "finished earlier", "002.wav": "vllm", "003.wav": "vllm"}


def test_failed_stock_retake_marks_the_chunk_failed_and_leaves_no_wav(discovery):
    """Catches moving the flagged vLLM take into chunks/, through the real queue."""
    renderer = ChapterRenderer(verify=False, renderer=FakeVllm(flagged={2}), stock_factory=lambda: FakeStock(fails=True))
    queue, completions = JobQueue(), []
    queue.chunk_discovery = discovery
    queue.add_chapter(*CHAPTER, TEXTS)

    async def on_chapter_complete(*chapter):
        completions.append(chapter)

    async def run():
        chunks_dir = discovery.get_chunks_dir(*CHAPTER)
        await queue.start_chapter_processing(
            lambda jobs: renderer.render([(j.chunk_index, j.text) for j in jobs], chunks_dir), on_chapter_complete
        )
        while any(j.status in (JobStatus.PENDING, JobStatus.RUNNING) for j in queue._jobs.values()):
            await asyncio.sleep(0.01)
        await queue.stop_processing()

    asyncio.run(run())

    assert _wavs(discovery) == {"001.wav": "vllm", "003.wav": "vllm"}
    assert [(c.index, c.error) for c in discovery.get_failed_chunks(*CHAPTER)] == [(2, "stock worker died")]
    assert completions == []


def test_close_stops_stock_retakes(discovery):
    """Catches a render interrupted by shutdown carrying on through stock, chunk by chunk."""
    vllm = FakeVllm(flagged={1, 2, 3})
    renderer = ChapterRenderer(verify=False, renderer=vllm, stock_factory=FakeStock)
    renderer.close()

    failed = renderer.render(TEXTS, discovery.get_chunks_dir(*CHAPTER))

    assert vllm.closed
    assert set(failed) == {1, 2, 3}
    assert _wavs(discovery) == {}
