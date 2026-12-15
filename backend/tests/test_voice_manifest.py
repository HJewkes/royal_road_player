from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[2] / "assets" / "voices" / "ft1600.sha256"

VOICE_FILES = {
    "checkpoint/t3_cfg.safetensors",
    "checkpoint/s3gen.safetensors",
    "checkpoint/ve.safetensors",
    "checkpoint/tokenizer.json",
    "checkpoint/conds.pt",
    "s3gen_reference.wav",
    "t3_reference.wav",
}


def _entries() -> dict[str, str]:
    pairs = (line.split(maxsplit=1) for line in MANIFEST.read_text().splitlines())
    return {name.strip(): digest for digest, name in pairs}


def test_manifest_lists_every_file_the_voice_needs():
    assert set(_entries()) == VOICE_FILES


def test_manifest_digests_are_sha256_hex():
    assert all(len(d) == 64 and int(d, 16) >= 0 for d in _entries().values())
