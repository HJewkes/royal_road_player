"""The --replace manifest: live episodes a re-render swaps for a new object key.

A re-rendered chapter published under a versioned key has a new GUID, so its old
GUID leaves the feed. The manifest names each such swap, which lets the publish
guard tell a deliberate replacement from an episode lost to stale exports.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, fields
from pathlib import Path

from src.delivery.feed import Episode, slugify


class ManifestError(Exception):
    """The manifest can't be used, so none of its swaps may be trusted."""


@dataclass(frozen=True)
class Swap:
    series: str
    book: int
    chapter: int
    old_guid: str
    new_object_key: str


_FIELD_TYPES = {"series": str, "book": int, "chapter": int, "old_guid": str, "new_object_key": str}


def _parse_swap(index: int, entry: object) -> Swap:
    names = [f.name for f in fields(Swap)]
    if not isinstance(entry, dict) or set(entry) != set(names):
        raise ManifestError(f"entry {index} must have exactly these fields: {', '.join(names)}")
    for name, expected in _FIELD_TYPES.items():
        if type(entry[name]) is not expected or entry[name] == "":
            raise ManifestError(f"entry {index}: {name} must be a non-empty {expected.__name__}")
    return Swap(**entry)


def load_manifest(path: Path) -> list[Swap]:
    """Read every swap. Raises ManifestError unless the whole file is usable."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"cannot read {path}: {exc}") from exc
    if not isinstance(entries, list):
        raise ManifestError("the manifest must be a JSON list")
    swaps = [_parse_swap(index, entry) for index, entry in enumerate(entries)]
    for name in ("old_guid", "new_object_key"):
        if len({getattr(swap, name) for swap in swaps}) != len(swaps):
            raise ManifestError(f"two entries share the same {name}")
    return swaps


def missing_swaps(swaps: Iterable[Swap], episodes: Iterable[Episode]) -> list[Swap]:
    """Swaps whose chapter has no exported episode at the promised key."""
    exported = {(ep.series_slug, ep.book, ep.chapter, ep.object_key) for ep in episodes}
    return [
        swap for swap in swaps
        if (slugify(swap.series), swap.book, swap.chapter, swap.new_object_key) not in exported
    ]
