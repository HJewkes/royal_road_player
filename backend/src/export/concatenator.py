"""Audio concatenation and export functionality."""

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from src.config import get_settings
from src.discovery import BookDiscovery, ChapterDiscovery, ChunkDiscovery
from src.models import Chunk
from src.utils import sanitize_filename

logger = logging.getLogger(__name__)

MANIFEST_SUFFIX = ".manifest.json"
TEMP_SUFFIX = ".tmp"

# format -> (ffmpeg muxer, codec args); the muxer is explicit because temp names hide it.
ENCODINGS = {
    # AAC in an M4B container, mono 48 kbps for speech; +faststart is critical for seeking.
    "m4b": ("ipod", ["-ac", "1", "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart"]),
    # Mono 22.05 kHz VBR q6 (~115 kbps avg), the audiobook-standard speech settings.
    "mp3": ("mp3", ["-ac", "1", "-ar", "22050", "-c:a", "libmp3lame", "-q:a", "6"]),
}


def _fsync_path(path: Path) -> None:
    """Flush a file or directory to disk so a later rename survives a crash."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _promote(tmp_path: Path, final_path: Path) -> None:
    """Publish a fully written temp file under its final name in one step."""
    _fsync_path(tmp_path)
    os.replace(tmp_path, final_path)
    _fsync_path(final_path.parent)


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text so readers see either the old file or the whole new one."""
    tmp_path = path.with_name(path.name + TEMP_SUFFIX)
    tmp_path.write_text(text)
    _promote(tmp_path, path)


def _clear_temp_files(directory: Path) -> None:
    """Drop leftovers from a run that died between temp write and rename."""
    for leftover in directory.glob("*" + TEMP_SUFFIX):
        try:
            leftover.unlink()
        except OSError as e:
            logger.warning(f"Could not remove {leftover.name}: {e}")


def _chunk_fingerprints(chunks: list[Chunk]) -> list[dict]:
    """Describe the chunk wavs an audio.wav would be built from, in order."""
    fingerprints = []
    for chunk in sorted(chunks, key=lambda c: c.index):
        if not (chunk.audio_path and chunk.audio_path.exists()):
            continue
        stat = chunk.audio_path.stat()
        fingerprints.append(
            {"index": chunk.index, "size": stat.st_size, "mtime": stat.st_mtime}
        )
    return fingerprints


def _ordered_chunk_audio(chunks: list[Chunk]) -> list[Path]:
    """List the chunk wavs to concatenate, in chunk order."""
    audio_files = []
    for chunk in sorted(chunks, key=lambda c: c.index):
        if chunk.audio_path and chunk.audio_path.exists():
            audio_files.append(chunk.audio_path)
        else:
            logger.warning(f"Missing audio for chunk {chunk.index}")
    return audio_files


def probe_duration_seconds(path: Path) -> Optional[float]:
    """Length of an audio file in seconds, or None if it cannot be probed.

    Never raises: a chapter that exported fine must not be reported as failed
    just because ffprobe is unavailable or the duration is unreadable.
    """
    try:
        from src.export.m4b import probe_duration_ms
        return probe_duration_ms(path) / 1000.0
    except Exception as e:
        logger.warning(f"Could not probe duration of {path.name}: {e}")
        return None


def _write_manifest(wav_path: Path, chunks: list[Chunk]) -> None:
    """Record the inputs of a freshly concatenated audio.wav beside it."""
    manifest_path = wav_path.with_name(wav_path.name + MANIFEST_SUFFIX)
    payload = {"chunks": _chunk_fingerprints(chunks)}
    try:
        _atomic_write_text(manifest_path, json.dumps(payload))
    except OSError as e:
        logger.warning(f"Could not write {manifest_path.name}: {e}")


def _read_manifest(wav_path: Path) -> Optional[list[dict]]:
    """Load the recorded inputs of an audio.wav, or None if unavailable."""
    manifest_path = wav_path.with_name(wav_path.name + MANIFEST_SUFFIX)
    try:
        return json.loads(manifest_path.read_text())["chunks"]
    except (OSError, ValueError, KeyError):
        return None


def _audio_is_stale(wav_path: Path, chunks: list[Chunk]) -> bool:
    """
    Decide whether audio.wav must be rebuilt from its chunk wavs.

    Treats audio.wav as a cache keyed on the chunk wavs it was concatenated
    from. A pruned chapter (no chunk wavs left) is never stale: the existing
    audio.wav is the only remaining copy.
    """
    current = _chunk_fingerprints(chunks)
    if not current:
        return False

    recorded = _read_manifest(wav_path)
    if recorded is None:
        return True

    if [c["index"] for c in current] != [r.get("index") for r in recorded]:
        return True
    if any(c["size"] != r.get("size") for c, r in zip(current, recorded)):
        return True
    if any(c["mtime"] != r.get("mtime") for c, r in zip(current, recorded)):
        return True
    return any(c["mtime"] > wav_path.stat().st_mtime for c in current)


class AudioConcatenator:
    """Concatenate chunk audio files into chapter audio."""

    def __init__(self):
        """Initialize the concatenator."""
        self.settings = get_settings()
        self.chunk_discovery = ChunkDiscovery()
        self.book_discovery = BookDiscovery()

    def concatenate_chapter(
        self,
        fiction_id: str,
        book_number: int,
        chapter_number: int,
    ) -> Optional[Path]:
        """
        Concatenate all chunk audio files for a chapter into a single WAV.

        Args:
            fiction_id: Fiction ID
            book_number: Book number
            chapter_number: Chapter number

        Returns:
            Path to concatenated audio file, or None if failed
        """
        chunks = self.chunk_discovery.list_chunks(fiction_id, book_number, chapter_number)

        if not chunks:
            logger.error(f"No chunks found for chapter {chapter_number}")
            return None

        audio_files = _ordered_chunk_audio(chunks)
        if not audio_files:
            logger.error("No audio files to concatenate")
            return None

        # Output path
        chapter_dir = (
            self.settings.books_dir
            / fiction_id
            / f"book_{book_number}"
            / "chapters"
            / f"chapter_{chapter_number}"
        )
        output_path = chapter_dir / "audio.wav"
        _clear_temp_files(chapter_dir)

        tmp_path = output_path.with_name(output_path.name + TEMP_SUFFIX)
        if not self._write_concatenated(audio_files, tmp_path):
            tmp_path.unlink(missing_ok=True)
            return None

        # Wav first, manifest last: an interrupted run can then only leave a
        # missing or stale manifest, which _audio_is_stale rebuilds from.
        _promote(tmp_path, output_path)
        _write_manifest(output_path, chunks)
        return output_path

    def _write_concatenated(
        self,
        audio_files: list[Path],
        output_path: Path,
    ) -> Optional[Path]:
        """Join the given wavs into output_path."""
        try:
            # Use scipy for WAV concatenation
            from scipy.io import wavfile
            import numpy as np

            # Read all audio files
            sample_rate = None
            audio_data = []

            for audio_file in audio_files:
                rate, data = wavfile.read(audio_file)
                if sample_rate is None:
                    sample_rate = rate
                elif rate != sample_rate:
                    logger.warning(f"Sample rate mismatch: {rate} vs {sample_rate}")
                audio_data.append(data)

            # Concatenate
            combined = np.concatenate(audio_data)

            # Write output
            wavfile.write(output_path, sample_rate, combined)

            logger.info(f"✅ Created chapter audio: {output_path}")
            return output_path

        except ImportError:
            logger.warning("scipy not available, falling back to ffmpeg")
            return self._concatenate_with_ffmpeg(audio_files, output_path)
        except Exception as e:
            logger.error(f"Concatenation failed: {e}")
            return None

    def _concatenate_with_ffmpeg(
        self,
        audio_files: list[Path],
        output_path: Path,
    ) -> Optional[Path]:
        """Concatenate using ffmpeg as fallback."""
        try:
            # Create concat list file
            concat_file = output_path.parent / "concat_list.txt"
            with open(concat_file, "w") as f:
                for audio_file in audio_files:
                    f.write(f"file '{audio_file}'\n")

            # -f wav because output_path is a temp name ffmpeg can't infer from
            cmd = [
                "ffmpeg", "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", str(concat_file),
                "-c", "copy",
                "-f", "wav",
                str(output_path)
            ]

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
            )

            # Clean up
            concat_file.unlink()

            if result.returncode == 0:
                logger.info(f"✅ Created chapter audio: {output_path}")
                return output_path
            else:
                logger.error(f"ffmpeg failed: {result.stderr}")
                return None

        except Exception as e:
            logger.error(f"ffmpeg concatenation failed: {e}")
            return None


class AudioExporter:
    """Export audio files to final format."""

    def __init__(self):
        """Initialize the exporter."""
        self.settings = get_settings()
        self.concatenator = AudioConcatenator()
        self.book_discovery = BookDiscovery()
        self.chapter_discovery = ChapterDiscovery()
        self.chunk_discovery = ChunkDiscovery()

    def export_chapter(
        self,
        fiction_id: str,
        book_number: int,
        chapter_number: int,
        format: str = "mp3",
        force: bool = False,
    ) -> Optional[Path]:
        """
        Export a chapter to final audio format.

        Args:
            fiction_id: Fiction ID
            book_number: Book number
            chapter_number: Chapter number
            format: Output format (wav, m4b, mp3) - defaults to mp3 (audiobook-optimized)
            force: Reconcatenate audio.wav even when it looks up to date

        Returns:
            Path to exported file, or None if failed
        """
        # First concatenate if needed
        chapter_dir = (
            self.settings.books_dir
            / fiction_id
            / f"book_{book_number}"
            / "chapters"
            / f"chapter_{chapter_number}"
        )
        wav_path = chapter_dir / "audio.wav"

        stale = self._needs_concatenation(wav_path, fiction_id, book_number, chapter_number)
        if force or stale:
            wav_path = self.concatenator.concatenate_chapter(
                fiction_id, book_number, chapter_number
            )
            if not wav_path:
                return None

        # Get book info for naming
        book = self.book_discovery.get_book(fiction_id, book_number)
        if book:
            book_title = book.title
        else:
            book_title = f"Book {book_number}"

        # Create output filename
        output_name = f"{book_title} - Chapter {chapter_number}.{format}"
        output_name = self._sanitize_filename(output_name)

        # Ensure exports directory exists
        export_dir = self.settings.exports_dir / self._sanitize_filename(book_title)
        export_dir.mkdir(parents=True, exist_ok=True)
        output_path = export_dir / output_name

        if format == "wav":
            # Just copy the WAV: no encode step, so no export EQ either
            shutil.copy(wav_path, output_path)
            logger.info(f"✅ Exported: {output_path}")
            result_path = output_path
        else:
            # Convert using ffmpeg
            filters = self._export_filters(fiction_id, book_number, chapter_number)
            result_path = self._convert_audio(wav_path, output_path, format, filters)

        if result_path:
            # Durable completion marker so a finished chapter stays recognizable
            # after audio.wav / chunk wavs are pruned.
            self.chapter_discovery.mark_chapter_completed(
                fiction_id, book_number, chapter_number, result_path,
                duration_seconds=probe_duration_seconds(result_path),
            )
        return result_path

    def _needs_concatenation(
        self,
        wav_path: Path,
        fiction_id: str,
        book_number: int,
        chapter_number: int,
    ) -> bool:
        """Whether audio.wav is missing or out of date with its chunk wavs."""
        if not wav_path.exists():
            return True
        chunks = self.chunk_discovery.list_chunks(fiction_id, book_number, chapter_number)
        return _audio_is_stale(wav_path, chunks)

    def _export_filters(self, fiction_id: str, book_number: int, chapter_number: int) -> str:
        """The export EQ chain for a Chatterbox-stamped chapter, else empty.

        A chapter with no stamp predates stamps and is XTTS, so it stays untouched.
        """
        stamp = self.chunk_discovery.read_engine_stamp(fiction_id, book_number, chapter_number)
        if stamp.get("engine") != "chatterbox":
            return ""
        return ",".join(
            f"equalizer=f={band.frequency_hz:g}:t=o:w={band.width_octaves:.1f}:g={band.gain_db:.1f}"
            for band in self.settings.chatterbox_export_eq
        )

    def _convert_audio(
        self,
        input_path: Path,
        output_path: Path,
        format: str,
        filters: str = "",
    ) -> Optional[Path]:
        """Encode to output_path via a temp file, so a crash never truncates it.

        `filters` is an ffmpeg -af chain applied before the codec args; empty adds none.
        """
        if format not in ENCODINGS:
            logger.error(f"Unknown format: {format}")
            return None
        muxer, codec_args = ENCODINGS[format]
        tmp_path = output_path.with_name(output_path.name + TEMP_SUFFIX)
        audio_filter = ["-af", filters] if filters else []
        cmd = ["ffmpeg", "-y", "-i", str(input_path), *audio_filter, *codec_args, "-f", muxer, str(tmp_path)]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                logger.error(f"ffmpeg failed: {result.stderr}")
                return None
            _promote(tmp_path, output_path)
        except Exception as e:
            logger.error(f"Audio conversion failed: {e}")
            return None
        finally:
            tmp_path.unlink(missing_ok=True)
        logger.info(f"✅ Exported: {output_path}")
        return output_path

    def _sanitize_filename(self, name: str) -> str:
        """Make a filename safe for filesystem use."""
        return sanitize_filename(name)

    def get_export_status(
        self,
        fiction_id: str,
        book_number: int,
    ) -> dict:
        """
        Get export status for all chapters in a book.

        Returns:
            Dictionary mapping chapter numbers to export status
        """
        book = self.book_discovery.get_book(fiction_id, book_number)
        if not book:
            return {}

        book_title = book.title
        export_dir = self.settings.exports_dir / self._sanitize_filename(book_title)

        status = {}
        for chapter_num in range(1, book.chapter_count + 1):
            for fmt in ["wav", "m4b", "mp3"]:
                filename = f"{book_title} - Chapter {chapter_num}.{fmt}"
                export_path = export_dir / self._sanitize_filename(filename)
                if export_path.exists():
                    status[chapter_num] = {
                        "exported": True,
                        "format": fmt,
                        "path": str(export_path),
                    }
                    break
            else:
                status[chapter_num] = {"exported": False}

        return status


# Convenience functions
def get_concatenator() -> AudioConcatenator:
    """Get concatenator instance."""
    return AudioConcatenator()


def get_exporter() -> AudioExporter:
    """Get exporter instance."""
    return AudioExporter()

