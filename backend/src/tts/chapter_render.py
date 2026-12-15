"""Render a queued chapter's pending chunks through the batch path, safely resumable.

A chunk with a wav in chunks/ counts as finished, but the batch writes every take
before it is checked. So takes land in the chapter's .render/ directory first and
only the accepted ones move into chunks/: a backend killed mid-chapter leaves its
unfinished chunks pending instead of shipping a babbled or truncated take.
"""

import logging
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Optional

from src.tts.batch import BatchRenderer, VllmBatchRenderer, render_chapter_batched
from src.tts.engines import chunk_seed, get_tts_engine
from src.validation.phonemes import get_phoneme_recognizer

logger = logging.getLogger(__name__)

SCRATCH_DIR = ".render"


class ChapterRenderer:
    """Renders chapters one after another on a single warm batch renderer."""

    def __init__(
        self,
        verify: bool,
        renderer: Optional[BatchRenderer] = None,
        stock_factory: Callable[[], object] = lambda: get_tts_engine("chatterbox"),
    ):
        self._verify = verify
        self._renderer = renderer or VllmBatchRenderer()
        self._stock_factory = stock_factory
        self._closed = False

    def render(self, chunks: list[tuple[int, str]], chunks_dir: Path) -> dict[int, str]:
        """Render (index, text) chunks to chunks_dir/NNN.wav; the error of each that failed, by index."""
        scratch = chunks_dir.parent / SCRATCH_DIR
        if scratch.exists():
            shutil.rmtree(scratch)
        report = render_chapter_batched(
            chunks, scratch, self._renderer, stock_factory=self._stock,
            recognizer=get_phoneme_recognizer() if self._verify else None, seed_for=chunk_seed,
        )
        for index, _ in chunks:
            if index not in report.stock_failed:
                name = f"{index:03d}.wav"
                os.replace(scratch / name, chunks_dir / name)
        shutil.rmtree(scratch)
        logger.info(f"Rendered {len(chunks)} chunks in {report.batch_s:.0f}s; flagged per round "
                    f"{report.round_counts}, {report.retake_count} stock retake(s), {len(report.stock_failed)} failed")
        return report.stock_failed

    def close(self) -> None:
        """Free the GPU. A render still running on another thread fails its remaining chunks and returns."""
        self._closed = True
        self._renderer.close()

    def _stock(self):
        if self._closed:
            raise RuntimeError("chapter renderer is closed")
        return self._stock_factory()
