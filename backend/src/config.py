"""Configuration settings for the audiobook system."""

from pathlib import Path
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel
from pydantic_settings import BaseSettings


class PatreonSeries(BaseModel):
    """A renamed continuation of an ongoing story on the same Patreon feed."""

    offset: int
    title: str


class EqBand(BaseModel):
    """One parametric ffmpeg `equalizer` band, its width given in octaves."""

    frequency_hz: float
    width_octaves: float
    gain_db: float


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Paths
    data_dir: Path = Path(__file__).parent.parent.parent / "data"
    books_dir: Path = Path(__file__).parent.parent.parent / "data" / "books"
    exports_dir: Path = Path(__file__).parent.parent.parent / "exports"
    cache_dir: Path = Path(__file__).parent.parent.parent / "data" / "cache"
    events_log: Path = Path(__file__).parent.parent.parent / "logs" / "events.jsonl"

    # TTS settings
    tts_engine: Literal["xtts", "chatterbox"] = "chatterbox"
    tts_model: str = "tts_models/multilingual/multi-dataset/xtts_v2"
    voice_sample_path: str = str(Path(__file__).parent.parent.parent / "data" / "voice_samples" / "british_male_p241.wav")
    tts_language: str = "en"

    # Chatterbox renders in a worker under its own venv (make setup-chatterbox). A host
    # without one cannot render with it and must set tts_engine to xtts. Its P4
    # numbers live in tts/profiles.py.
    chatterbox_python: str = str(Path(__file__).parent.parent.parent / "venv-chatterbox" / "bin" / "python")
    # The voice: checkpoint/, s3gen_reference.wav and t3_reference.wav (tts/voice.py).
    # Kept out of git, so a worktree must point this at the main checkout's copy.
    chatterbox_voice_dir: Path = Path(__file__).parent.parent.parent / "data" / "voices" / "ft1600"
    # Widens each take's F0 this many times around its median; 1 leaves it alone.
    chatterbox_pitch_range: float = 1.06
    # Applied when a Chatterbox-stamped chapter is encoded to mp3 or m4b (never wav,
    # never XTTS chapters); an empty list encodes without any filter.
    chatterbox_export_eq: list[EqBand] = [
        EqBand(frequency_hz=1800, width_octaves=1.8, gain_db=-1.0),
        EqBand(frequency_hz=4000, width_octaves=1.0, gain_db=-1.6),
    ]

    # The production path: whole chapters rendered in batches by chatterbox-vllm
    # (make setup-chatterbox-vllm), under its own venv and with cwd at its clone.
    # Flagged takes and failures re-render on stock Chatterbox, as does every
    # chapter when either path is missing. Sampling numbers are profiles.T1.
    chatterbox_vllm_python: str = str(Path(__file__).parent.parent.parent / "venv-chatterbox-vllm" / "bin" / "python")
    chatterbox_vllm_dir: str = str(Path(__file__).parent.parent.parent / "chatterbox-vllm")
    chatterbox_vllm_cfg: float = 0.5
    chatterbox_vllm_diffusion_steps: int = 10
    chatterbox_vllm_max_batch: int = 48
    # Each vLLM take's speed is multiplied by this before loudness and the pad;
    # under 1 slows it, as the fine-tuned voice wants. Stock takes never are.
    chatterbox_vllm_tempo: float = 0.96
    # Stock chatterbox-tts watermarks every take with Perth; the port does not, so
    # the worker re-applies it. Off only by explicit choice.
    chatterbox_vllm_watermark: bool = True
    chatterbox_vllm_timeout_s: float = 7200.0
    # The worker stays loaded between chapters (about 20 s of startup each) and
    # exits after this long without one, freeing the GPU.
    chatterbox_vllm_idle_timeout_s: float = 600.0
    # Flagged vLLM takes go back to the warm worker, freshly seeded, this many
    # times before the ones still flagged re-render on stock.
    chatterbox_vllm_retake_rounds: int = 2
    # Whether the job queue renders whole chapters this way. Only acts when
    # tts_engine is chatterbox; off sends it chunk by chunk to the worker pool.
    chatterbox_batch: bool = True

    # After a batched chapter renders, Whisper transcribes every take. One is
    # misheard when its word error rate reaches the first cut and a misheard word's
    # phone distance reaches the second (validation/take_check.py); misheard takes
    # are retaken for at most this many rounds.
    chatterbox_check: bool = True
    chatterbox_check_model: str = "openai/whisper-large-v3-turbo"
    chatterbox_check_wer: float = 0.10
    chatterbox_check_phone_distance: float = 0.40
    chatterbox_check_rounds: int = 3

    # Self-healing synthesis: after each chunk, a vocab-free phoneme model checks for
    # a hallucinated outburst (phantom audio with no matching text) and re-rolls the
    # stochastic take until clean. Adds a phoneme pass per chunk (+~1s) and re-rolls
    # only the ~5-7% that babble. Disable to fall back to a single take.
    verify_synthesis: bool = True
    verify_max_retries: int = 5

    # STT Validation settings
    whisper_model: str = "base"  # cheap first-pass model for defect pre-filtering
    whisper_confirm_model: str = "small"  # stronger model that confirms flagged chunks
    validation_threshold: float = 0.90

    # espeak-ng voice used to predict how a word *should* sound. It must match the
    # accent of the narrator voice and of the wav2vec2 recognizer that reads the
    # audio back, both rhotic: under en-gb every r-coloured word ("over", "here",
    # "career") scores ~0.5 against correct audio and floods the scan.
    phoneme_g2p_voice: str = "en-us"

    # Pronunciation lexicon: respell hard words so XTTS says them correctly
    pronunciation_lexicon_path: str = str(
        Path(__file__).parent.parent.parent / "data" / "pronunciation_lexicon.json"
    )

    # Server settings
    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = False

    # Processing settings
    enable_background_processor: bool = True
    # Synthesis worker processes, each holding its own XTTS model (~2 GB). On CPU,
    # two workers splitting the cores beat one using all of them (see tts/pool.py).
    max_concurrent_chunks: int = 2
    # Torch threads per worker; 0 splits torch's default evenly across workers.
    tts_threads_per_worker: int = 0

    # Patreon settings
    patreon_session_id: str = ""
    # Chapter post titles look like "7.12 - Compartmental [T3]" and, since the
    # author relaunched the story under a new name, "DoF 1.1 - Celebrity [T3]".
    # Named groups are required: series (optional tag), book, chapter, title.
    patreon_chapter_pattern: str = (
        r"^(?:(?P<series>[A-Za-z]{1,10})\s+)?"
        r"(?P<book>\d+)\.(?P<chapter>\d+)\s*-\s*(?P<title>.+?)(?:\s*\[.*\])?$"
    )
    # Renamed continuations of the same story, keyed by their post-title tag.
    # The author restarts numbering at 1.1 on each rename, so `offset` shifts the
    # book into the local sequence (DoF 1.1 -> book 8) — local book numbers must
    # stay monotonic for the data layout and autopull's discovery floor. `title`
    # is what the reader sees: the book is stored as book 8 but published as
    # "DoF - Book 1". A series owns every local book above its offset.
    patreon_series: dict[str, PatreonSeries] = {
        "DoF": PatreonSeries(offset=7, title="DoF"),
    }

    # Delivery / podcast feed settings
    # Public base URL under which the feed + mp3s are served (include any secret
    # path token here so URLs are unguessable). Empty disables upload — the feed
    # is still built locally. e.g. "https://pub-xxxx.r2.dev/ab-<token>"
    delivery_base_url: str = ""
    delivery_author: str = "Audiobook Pipeline"
    # Collection: several separately-titled series that are really one story,
    # published as a single podcast feed in reading order. Listed oldest-first;
    # a slug with nothing exported yet is skipped, so a series can be listed
    # before it starts. Empty list = one feed per series (the old behaviour).
    delivery_collection_title: str = "Max Best Universe"
    delivery_collection_series: list[str] = [
        "player-manager-a-sports-progression-fantasy",
        "soccer-supremo-a-sports-progression-fantasy",
        "dof",
    ]
    # Extra keys the collection feed is ALSO published at. The phone subscribed
    # to the Soccer Supremo feed before the collection existed; republishing
    # there turns that subscription into the collection with no re-subscribe and
    # no re-download (mp3 keys and guids stay per-series and unchanged).
    delivery_collection_aliases: list[str] = [
        "soccer-supremo-a-sports-progression-fantasy",
    ]
    # Unguessable path segment prefixed to every object key so the (public)
    # bucket's feed + mp3 URLs can't be guessed — the content is the author's
    # paid work, space-shifted for personal use. Empty = no prefix.
    delivery_path_prefix: str = ""
    # R2 bucket for uploads + the S3-compatible endpoint/creds (R2 API token).
    # All four must be set to enable upload; otherwise the feed is local-only.
    r2_bucket: str = ""
    r2_endpoint_url: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""

    class Config:
        env_prefix = "AUDIOBOOK_"
        env_file = str(Path(__file__).parent.parent.parent / ".env")

    @property
    def renders_chapters_in_batches(self) -> bool:
        return self.tts_engine == "chatterbox" and self.chatterbox_batch


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()

