"""A synthetic Chatterbox voice directory for tests: every file is there, none holds a model."""

from pathlib import Path

from src.tts.voice import CHECKPOINT_FILES


def write_voice(voice_dir: Path) -> Path:
    (voice_dir / "checkpoint").mkdir(parents=True)
    names = [f"checkpoint/{name}" for name in CHECKPOINT_FILES] + ["s3gen_reference.wav", "t3_reference.wav"]
    for name in names:
        (voice_dir / name).write_bytes(b"synthetic")
    return voice_dir
