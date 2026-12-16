"""Batched Whisper transcripts of rendered takes, for the take check."""

import logging
from pathlib import Path

from src.validation.phonemes import TARGET_SR, load_slice

logger = logging.getLogger(__name__)

TAKES_PER_PASS = 16
# Whisper's input window. It drops anything past this without saying so.
MAX_TAKE_S = 30.0


class WhisperTranscriber:
    """English transcripts of many takes at once; fp16 on CUDA, fp32 without it."""

    def __init__(self, model_name: str):
        self.model_name = model_name
        self._model = None
        self._processor = None

    def transcribe(self, paths: list[Path]) -> list[str | None]:
        """What Whisper heard in each wav, in input order; None for one too long to hear whole."""
        passes = (paths[i:i + TAKES_PER_PASS] for i in range(0, len(paths), TAKES_PER_PASS))
        return [text for group in passes for text in self._transcribe_pass(group)]

    def _transcribe_pass(self, paths: list[Path]) -> list[str | None]:
        audio = {}
        for position, path in enumerate(paths):
            samples = load_slice(path, None, None)
            if len(samples) > MAX_TAKE_S * TARGET_SR:
                logger.warning(f"{path} runs {len(samples) / TARGET_SR:.1f}s, past Whisper's window; not transcribed")
            else:
                audio[position] = samples
        heard = dict(zip(audio, self._decode(list(audio.values())), strict=True)) if audio else {}
        return [heard.get(position) for position in range(len(paths))]

    def _decode(self, batch: list) -> list[str]:
        import torch
        self._load()
        inputs = self._processor(audio=batch, sampling_rate=TARGET_SR, return_tensors="pt",
                                 return_attention_mask=True)
        with torch.inference_mode():
            ids = self._model.generate(
                inputs.input_features.to(self._model.device, self._model.dtype),
                attention_mask=inputs.attention_mask.to(self._model.device),
                language="en", task="transcribe",
            )
        return [text.strip() for text in self._processor.batch_decode(ids, skip_special_tokens=True)]

    def _load(self) -> None:
        if self._model is not None:
            return
        import torch
        from transformers import WhisperForConditionalGeneration, WhisperProcessor
        logger.info(f"Loading Whisper model: {self.model_name}")
        device, dtype = ("cuda", torch.float16) if torch.cuda.is_available() else ("cpu", torch.float32)
        self._processor = WhisperProcessor.from_pretrained(self.model_name)
        self._model = WhisperForConditionalGeneration.from_pretrained(self.model_name, dtype=dtype).to(device)
        self._model.eval()

    def release(self) -> None:
        """Drop the model and hand its GPU memory back; the next transcribe reloads it."""
        if self._model is None:
            return
        import torch
        self._model = self._processor = None
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
