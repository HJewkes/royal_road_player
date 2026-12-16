"""Tests for batched Whisper transcription, with the model itself faked."""

import sys
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from src.validation import transcriber
from src.validation.transcriber import TAKES_PER_PASS, WhisperTranscriber

RATE = 16000


def _wav(path, seconds, level=0):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(np.full(int(seconds * RATE), level, dtype=np.int16).tobytes())
    return path


@pytest.fixture
def whisper(monkeypatch):
    """A transcriber whose decoder reads back each take's sample level; `passes` records batch sizes."""
    def load(path, start, end):
        with wave.open(str(path)) as source:
            return np.frombuffer(source.readframes(source.getnframes()), dtype=np.int16)

    def decode(batch):
        fake.passes.append(len(batch))
        return [f"take {samples[0]}" for samples in batch]

    monkeypatch.setattr(transcriber, "load_slice", load)
    fake = WhisperTranscriber("example/whisper")
    fake.passes = []
    fake._decode = decode
    return fake


def test_transcripts_come_back_in_input_order_across_passes(whisper, tmp_path):
    count = TAKES_PER_PASS + 3
    paths = [_wav(tmp_path / f"{i}.wav", 0.01 * (1 + i % 4), level=i) for i in range(count)]
    assert whisper.transcribe(paths) == [f"take {i}" for i in range(count)]
    assert whisper.passes == [TAKES_PER_PASS, 3]


def test_take_past_the_whisper_window_is_none_and_the_rest_keep_their_places(whisper, tmp_path, caplog):
    paths = [_wav(tmp_path / "a.wav", 1, level=1), _wav(tmp_path / "b.wav", 31, level=2),
             _wav(tmp_path / "c.wav", 30, level=3)]
    assert whisper.transcribe(paths) == ["take 1", None, "take 3"]
    assert "b.wav" in caplog.text


def test_pass_of_only_overlong_takes_never_reaches_the_decoder(whisper, tmp_path):
    assert whisper.transcribe([_wav(tmp_path / "a.wav", 31)]) == [None]
    assert whisper.passes == []


def test_release_drops_the_model_and_empties_the_cuda_cache(monkeypatch):
    emptied = []
    cuda = SimpleNamespace(is_available=lambda: True, empty_cache=lambda: emptied.append(True))
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    loaded = WhisperTranscriber("example/whisper")
    loaded._model = loaded._processor = object()
    loaded.release()
    assert (loaded._model, loaded._processor, emptied) == (None, None, [True])


def test_release_before_any_transcribe_does_nothing():
    WhisperTranscriber("example/whisper").release()
