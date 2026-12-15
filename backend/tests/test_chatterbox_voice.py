"""The Chatterbox voice: its settings, its files, and how the stock worker loads it (no model)."""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from src.config import Settings
from src.tts import chatterbox_worker
from src.tts.voice import ChatterboxVoice
from tests.voice_files import write_voice


def test_default_voice_matches_the_approved_render(monkeypatch):
    """Catches the tempo going back to 1.05, or any other default drifting from the approved voice."""
    for name in ("VOICE_DIR", "PITCH_RANGE", "VLLM_TEMPO"):
        monkeypatch.delenv(f"AUDIOBOOK_CHATTERBOX_{name}", raising=False)

    settings = Settings(_env_file=None)

    assert (settings.chatterbox_pitch_range, settings.chatterbox_vllm_tempo) == (1.06, 0.96)
    assert settings.chatterbox_voice_dir.parts[-3:] == ("data", "voices", "ft1600")


def test_voice_dir_env_moves_every_voice_file(monkeypatch, tmp_path):
    """Catches one voice path staying hard-coded to the repo."""
    monkeypatch.setenv("AUDIOBOOK_CHATTERBOX_VOICE_DIR", str(tmp_path / "elsewhere"))

    files = ChatterboxVoice.from_settings(Settings(_env_file=None)).files()

    assert len(files) == 7
    assert all(path.is_relative_to((tmp_path / "elsewhere").resolve()) for path in files)


@pytest.mark.parametrize("name", ["t3_reference.wav", "s3gen_reference.wav", "checkpoint/conds.pt"])
def test_missing_voice_file_is_named(tmp_path, name):
    """Catches missing_files() skipping one of the references or a checkpoint file."""
    voice_dir = write_voice(tmp_path / "voice")
    (voice_dir / name).unlink()
    voice = ChatterboxVoice.from_settings(Settings(_env_file=None, chatterbox_voice_dir=voice_dir))

    assert voice.missing_files() == [voice_dir.resolve() / name]


class FakeTake:
    """The slice of a torch tensor the worker touches."""

    def __init__(self, samples):
        self.samples = samples

    def squeeze(self, _dim):
        return self

    def cpu(self):
        return self

    def numpy(self):
        return self.samples


class FakeStockTTS:
    sr = 24000

    def __init__(self, checkpoint_dir):
        self.checkpoint_dir, self.conds = checkpoint_dir, None

    @classmethod
    def from_local(cls, checkpoint_dir, device):
        return cls(checkpoint_dir)

    def prepare_conditionals(self, reference, exaggeration):
        gen = {"prompt": f"prompt of {reference}", "embedding": f"speaker of {reference}"}
        self.conds = SimpleNamespace(t3=f"t3 of {reference}", gen=gen)

    def generate(self, _text, **_kwargs):
        return FakeTake(0.05 * np.sin(2 * np.pi * 220 * np.arange(self.sr) / self.sr))


@pytest.fixture
def stock_renderer(monkeypatch):
    """The stock worker's real renderer over a fake chatterbox-tts."""
    tts = SimpleNamespace(ChatterboxTTS=FakeStockTTS, Conditionals=lambda t3, gen: SimpleNamespace(t3=t3, gen=gen))
    modules = {"chatterbox": SimpleNamespace(tts=tts), "chatterbox.tts": tts, "torch": SimpleNamespace(),
               "soundfile": SimpleNamespace(write=lambda path, *args, **kwargs: Path(path).write_bytes(b"wav"))}
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return chatterbox_worker.ChatterboxRenderer(chatterbox_worker._parse_args(
        ["--checkpoint-dir", "ckpt", "--reference", "s3gen.wav", "--t3-reference", "t3.wav", "--pitch-range", "1.06"]
    ))


def test_stock_worker_loads_the_checkpoint_and_splits_the_references(stock_renderer):
    """Catches loading the stock weights, the references swapped, and S3Gen keeping its own clip's speaker."""
    assert stock_renderer._model.checkpoint_dir == "ckpt"
    assert stock_renderer._model.conds.t3 == "t3 of t3.wav"
    assert stock_renderer._model.conds.gen == {"prompt": "prompt of s3gen.wav", "embedding": "speaker of t3.wav"}


def test_stock_worker_widens_pitch_before_loudness_and_pad(stock_renderer, monkeypatch, tmp_path):
    """Catches a stock take that skips the pitch step, or runs it on the padded, normalised take."""
    widened = []
    monkeypatch.setattr(stock_renderer._audio, "widen_pitch",
                        lambda wav, rate, factor: widened.append((len(wav), rate, factor)) or wav)
    request = {"text": "A calm sea.", "out": str(tmp_path / "a.wav"), "target_lufs": -20.0, "trailing_pad_s": 0.25,
               **dict.fromkeys(chatterbox_worker.GENERATE_KWARGS, 0.5)}

    reply = stock_renderer.render(request)

    assert widened == [(24000, 24000, 1.06)]
    assert reply["audio_s"] == 1.25
