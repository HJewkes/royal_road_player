from pathlib import Path

from src.config import Settings
from src.tts.voice import ChatterboxVoice

MANIFEST = Path(__file__).resolve().parents[2] / "assets" / "voices" / "ft1600.sha256"


def _entries() -> dict[str, str]:
    pairs = (line.split(maxsplit=1) for line in MANIFEST.read_text().splitlines())
    return {name.strip(): digest for digest, name in pairs}


def test_manifest_lists_every_file_the_voice_needs():
    """Catches a file the voice loads missing from the manifest, so check-voice would pass without it."""
    voice_dir = Path("/voice")
    voice = ChatterboxVoice.from_settings(Settings(_env_file=None, chatterbox_voice_dir=voice_dir))

    assert set(_entries()) == {str(path.relative_to(voice_dir)) for path in voice.files()}


def test_manifest_digests_are_sha256_hex():
    assert all(len(d) == 64 and int(d, 16) >= 0 for d in _entries().values())
