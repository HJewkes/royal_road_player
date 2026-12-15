"""Export EQ is applied to Chatterbox-stamped chapters only."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.config import EqBand, Settings
from src.export import concatenator as concat_module
from src.export.concatenator import AudioConcatenator, AudioExporter

FICTION_ID = "12345"
BOOK = 1
CHAPTER = 1
BANDS = "equalizer=f=1800:t=o:w=1.8:g=-1.0,equalizer=f=4000:t=o:w=1.0:g=-1.6"


@pytest.fixture
def exporter(tmp_path, monkeypatch):
    settings = SimpleNamespace(
        books_dir=tmp_path / "books",
        exports_dir=tmp_path / "exports",
        chatterbox_export_eq=Settings().chatterbox_export_eq,
    )
    monkeypatch.setattr(concat_module, "get_settings", lambda: settings)
    monkeypatch.setattr("src.discovery.get_settings", lambda: settings)

    chapter = settings.books_dir / FICTION_ID / f"book_{BOOK}" / "chapters" / f"chapter_{CHAPTER}"
    chunks = chapter / "chunks"
    chunks.mkdir(parents=True)
    (chunks / "001.txt").write_text("synthetic text")
    (chunks / "001.wav").write_bytes(b"synthetic audio")

    def fake_concat(self, audio_files, output_path):
        output_path.write_bytes(b"".join(f.read_bytes() for f in audio_files))
        return output_path

    monkeypatch.setattr(AudioConcatenator, "_write_concatenated", fake_concat)
    return SimpleNamespace(exporter=AudioExporter(), chunks=chunks, settings=settings)


@pytest.fixture
def ffmpeg_cmds(monkeypatch):
    commands = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        if cmd[0] != "ffmpeg":
            return SimpleNamespace(returncode=1, stdout="", stderr="not ffmpeg")
        Path(cmd[-1]).write_bytes(b"encoded")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(concat_module.subprocess, "run", run)
    return commands


def _stamp(chunks: Path, engine: str) -> None:
    (chunks / "engine.json").write_text(json.dumps({"engine": engine, "chunking": "x"}))


def _export(exporter, fmt="mp3"):
    assert exporter.exporter.export_chapter(FICTION_ID, BOOK, CHAPTER, format=fmt) is not None


def test_chatterbox_chapter_is_encoded_with_both_bands(exporter, ffmpeg_cmds):
    _stamp(exporter.chunks, "chatterbox")

    _export(exporter)

    cmd = ffmpeg_cmds[0]
    assert cmd[cmd.index("-af") + 1] == BANDS
    assert cmd.index("-af") < cmd.index("-c:a")


@pytest.mark.parametrize("engine", ["xtts", None])
def test_xtts_chapter_is_encoded_without_eq(exporter, ffmpeg_cmds, engine):
    if engine:
        _stamp(exporter.chunks, engine)

    _export(exporter)

    assert "-af" not in ffmpeg_cmds[0]


def test_empty_band_list_adds_no_filter(exporter, ffmpeg_cmds):
    _stamp(exporter.chunks, "chatterbox")
    exporter.settings.chatterbox_export_eq = []

    _export(exporter)

    assert "-af" not in ffmpeg_cmds[0]


def test_wav_export_is_a_plain_copy(exporter, ffmpeg_cmds):
    _stamp(exporter.chunks, "chatterbox")

    _export(exporter, "wav")

    assert not [cmd for cmd in ffmpeg_cmds if cmd[0] == "ffmpeg"]


def test_default_bands_are_the_approved_pair():
    assert Settings().chatterbox_export_eq == [
        EqBand(frequency_hz=1800, width_octaves=1.8, gain_db=-1.0),
        EqBand(frequency_hz=4000, width_octaves=1.0, gain_db=-1.6),
    ]
