"""The Chatterbox voice: a fine-tuned checkpoint, two reference clips and a pitch range.

T3 and S3Gen are prompted from different clips. T3 takes its prosody and speaker
from `t3_reference`; S3Gen takes its acoustic prompt from `s3gen_reference` but the
speaker embedding of `t3_reference`. Both workers import nothing from `src`, so
these values reach them as arguments or request fields.
"""

from dataclasses import dataclass
from pathlib import Path

CHECKPOINT_FILES = ("t3_cfg.safetensors", "s3gen.safetensors", "ve.safetensors", "tokenizer.json", "conds.pt")


@dataclass(frozen=True)
class ChatterboxVoice:
    checkpoint_dir: Path
    s3gen_reference: Path
    t3_reference: Path
    pitch_range: float

    @classmethod
    def from_settings(cls, settings) -> "ChatterboxVoice":
        # Absolute, because the vLLM worker runs with cwd at its clone.
        voice_dir = Path(settings.chatterbox_voice_dir).resolve()
        return cls(
            checkpoint_dir=voice_dir / "checkpoint",
            s3gen_reference=voice_dir / "s3gen_reference.wav",
            t3_reference=voice_dir / "t3_reference.wav",
            pitch_range=settings.chatterbox_pitch_range,
        )

    def files(self) -> list[Path]:
        """Every file the voice needs on disk."""
        return [*(self.checkpoint_dir / name for name in CHECKPOINT_FILES), self.s3gen_reference, self.t3_reference]

    def missing_files(self) -> list[Path]:
        return [path for path in self.files() if not path.is_file()]
