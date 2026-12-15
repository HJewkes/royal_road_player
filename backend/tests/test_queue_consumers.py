"""Tests for the job queue running several consumers at once.

process_fn is a fake that blocks briefly so jobs overlap; chunk bookkeeping on
disk is stubbed out, since the filesystem layout is covered by test_discovery.
"""

import asyncio
import threading
import time
from pathlib import Path

from src.queue.processor import JobQueue, JobStatus


class NullDiscovery:
    def mark_chunk_complete(self, *args):
        pass

    def mark_chunk_failed(self, *args):
        pass


class OverlapTracker:
    def __init__(self, fail_chunks=()):
        self._lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.rendered = []
        self.fail_chunks = set(fail_chunks)

    def __call__(self, job):
        with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(0.05)
        with self._lock:
            self.active -= 1
            self.rendered.append(job.chunk_index)
        if job.chunk_index in self.fail_chunks:
            raise RuntimeError("synthesis failed")
        return Path(f"{job.chunk_index:03d}.wav"), 1.0


def _queue_with_chapter(chunks):
    queue = JobQueue()
    queue.chunk_discovery = NullDiscovery()
    queue.add_chapter("f1", 8, 16, [(i, f"text {i}") for i in range(1, chunks + 1)])
    return queue


async def _drain(queue, tracker, consumers, completions):
    async def on_chapter_complete(fiction_id, book, chapter):
        completions.append((fiction_id, book, chapter))

    async def on_chunk_complete(job):
        await asyncio.sleep(0.03)  # yields, letting the other consumer finish meanwhile

    await queue.start_processing(
        tracker,
        on_chunk_complete=on_chunk_complete,
        on_chapter_complete=on_chapter_complete,
        consumers=consumers,
    )
    while any(j.status in (JobStatus.PENDING, JobStatus.RUNNING) for j in queue._jobs.values()):
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    await queue.stop_processing()


def test_two_consumers_render_chunks_concurrently_and_each_exactly_once():
    queue, tracker, completions = _queue_with_chapter(6), OverlapTracker(), []

    asyncio.run(_drain(queue, tracker, consumers=2, completions=completions))

    assert tracker.peak == 2
    assert sorted(tracker.rendered) == [1, 2, 3, 4, 5, 6]


def test_chapter_completion_fires_once_with_concurrent_consumers():
    queue, tracker, completions = _queue_with_chapter(6), OverlapTracker(), []

    asyncio.run(_drain(queue, tracker, consumers=2, completions=completions))

    assert completions == [("f1", 8, 16)]


def test_single_consumer_never_overlaps_jobs():
    queue, tracker, completions = _queue_with_chapter(4), OverlapTracker(), []

    asyncio.run(_drain(queue, tracker, consumers=1, completions=completions))

    assert tracker.peak == 1
    assert completions == [("f1", 8, 16)]


def test_a_failed_chunk_does_not_stop_the_other_consumer():
    queue, tracker, completions = _queue_with_chapter(5), OverlapTracker(fail_chunks={2}), []

    asyncio.run(_drain(queue, tracker, consumers=2, completions=completions))

    statuses = {j.chunk_index: j.status for j in queue._jobs.values()}
    assert statuses[2] == JobStatus.FAILED
    assert all(statuses[i] == JobStatus.COMPLETED for i in (1, 3, 4, 5))


def _queue_with_two_chapters():
    queue = _queue_with_chapter(3)
    queue.add_chapter("f1", 8, 17, [(1, "next chapter"), (2, "next chapter")])
    return queue


def test_claim_takes_every_pending_chunk_of_one_chapter():
    """Catches claiming only the first chunk, jobs of the next chapter, or chunks already done."""
    queue = _queue_with_two_chapters()
    queue._jobs["f1_8_16_2"].status = JobStatus.COMPLETED

    claimed = queue.claim_chapter()

    assert [(j.chapter_number, j.chunk_index) for j in claimed] == [(16, 1), (16, 3)]
    assert all(j.status == JobStatus.RUNNING for j in claimed)
    assert [j.chapter_number for j in queue.claim_chapter()] == [17, 17]
    assert queue.claim_chapter() == []


async def _drain_chapters(queue, process_chapter, completions):
    async def on_chapter_complete(fiction_id, book, chapter):
        completions.append((fiction_id, book, chapter))

    await queue.start_chapter_processing(process_chapter, on_chapter_complete)
    while any(j.status in (JobStatus.PENDING, JobStatus.RUNNING) for j in queue._jobs.values()):
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    await queue.stop_processing()


def test_chapter_completion_fires_once_for_a_batch():
    """Catches firing per chunk, which would export the chapter hundreds of times."""
    queue, batches, completions = _queue_with_two_chapters(), [], []

    def process_chapter(jobs):
        batches.append([(j.chapter_number, j.chunk_index) for j in jobs])
        return {}

    asyncio.run(_drain_chapters(queue, process_chapter, completions))

    assert batches == [[(16, 1), (16, 2), (16, 3)], [(17, 1), (17, 2)]]
    assert completions == [("f1", 8, 16), ("f1", 8, 17)]


def test_chapter_with_a_failed_chunk_does_not_complete():
    """Catches exporting around the hole: export drops missing chunks and marks the chapter done."""
    queue, completions = _queue_with_two_chapters(), []

    asyncio.run(_drain_chapters(queue, lambda jobs: {2: "no take"} if jobs[0].chapter_number == 16 else {}, completions))

    statuses = {i: queue._jobs[f"f1_8_16_{i}"].status for i in (1, 2, 3)}
    assert statuses == {1: JobStatus.COMPLETED, 2: JobStatus.FAILED, 3: JobStatus.COMPLETED}
    assert completions == [("f1", 8, 17)]


def test_chapter_render_error_fails_its_chunks_and_moves_on():
    """Catches jobs left RUNNING after an error: autopull would poll for them forever."""
    queue, completions = _queue_with_two_chapters(), []

    def process_chapter(jobs):
        if jobs[0].chapter_number == 16:
            raise RuntimeError("out of disk")
        return {}

    asyncio.run(_drain_chapters(queue, process_chapter, completions))

    assert {j.error for j in queue._jobs.values() if j.chapter_number == 16} == {"out of disk"}
    assert queue.get_status().running == 0
    assert completions == [("f1", 8, 17)]


def test_status_reports_the_earliest_running_chunk_while_busy():
    queue, tracker, seen = _queue_with_chapter(4), OverlapTracker(), []

    async def run():
        await queue.start_processing(tracker, consumers=2)
        await asyncio.sleep(0.02)
        seen.append(queue.get_status().current_job_info.chunk_index)
        await queue.stop_processing()

    asyncio.run(run())

    assert seen == [1]
