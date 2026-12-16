"""Checks that stop a stale host from publishing over newer live content.

A host whose exports lag production builds a feed missing live episodes and holds
older renders of others. Publishing from it shortens the live feed and reverts
corrected audio, so every publish is first compared against what R2 serves.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from src.delivery.feed import prefixed
from src.delivery.replace_manifest import Swap

_MISSING_KEY_CODES = {"NoSuchKey", "404"}


class RemoteObject(NamedTuple):
    size: int
    etag: str
    modified: datetime | None = None


class LiveFeedError(Exception):
    """The live feed could not be read, so nothing can be said about drops."""


@dataclass(frozen=True)
class Replacement:
    key: str
    remote_newer: bool
    allowed: bool

    @property
    def refused(self) -> bool:
        return self.remote_newer and not self.allowed


@dataclass(frozen=True)
class FeedCheck:
    key: str
    dropped: list[str]
    refused_drops: list[str]
    replacements: list[Replacement]
    swapped: list[Swap] = field(default_factory=list)
    error: str | None = None

    @property
    def refused(self) -> bool:
        return bool(
            self.error or self.refused_drops or any(r.refused for r in self.replacements)
        )


def feed_guids(xml: bytes) -> list[str]:
    """Every item GUID, in feed order. Raises LiveFeedError if any can't be read."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise LiveFeedError(f"not valid XML: {exc}") from exc
    if root.tag != "rss":
        raise LiveFeedError(f"not an RSS feed (root element <{root.tag}>)")
    guids = [(item.findtext("guid") or "").strip() for item in root.iter("item")]
    if not all(guids):
        raise LiveFeedError("an item has no GUID")
    return guids


def live_feed_guids(client, bucket: str, key: str) -> list[str]:
    """GUIDs in the feed R2 holds at key; empty when there is no feed there yet."""
    try:
        body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:
        code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if code in _MISSING_KEY_CODES:
            return []
        raise LiveFeedError(f"fetch failed: {exc}") from exc
    return feed_guids(body)


def is_remote_newer(local_path: Path, remote: RemoteObject) -> bool:
    """True when the stored object was uploaded after the local file was written.

    Uploads follow exports, so a genuine re-export is always newer than the object
    it replaces. An object without a timestamp counts as newer: unknown age must
    not be overwritten silently.
    """
    return remote.modified is None or remote.modified.timestamp() > local_path.stat().st_mtime


def check_feed(
    client, bucket: str, key: str, xml: str, prefix: str,
    replacements: list[Replacement], allow_drop: Collection[str],
    swaps: Collection[Swap] = (),
) -> FeedCheck:
    """Compare one newly built feed with the live copy at the same key.

    A swap excuses its old GUID only where its new one joins this feed. A new GUID
    that is already live replaces nothing, so that drop would lose an episode.
    """
    new_guids = set(feed_guids(xml.encode("utf-8")))
    keys = {prefixed(guid, prefix) for guid in new_guids}
    own = [r for r in replacements if r.key in keys]
    try:
        live = live_feed_guids(client, bucket, key)
    except LiveFeedError as exc:
        return FeedCheck(key, [], [], own, error=str(exc))
    left = [guid for guid in live if guid not in new_guids]
    joined = new_guids.difference(live)
    swapped = [s for s in swaps if s.old_guid in left and s.new_object_key in joined]
    dropped = [guid for guid in left if guid not in {s.old_guid for s in swapped}]
    return FeedCheck(key, dropped, [g for g in dropped if g not in allow_drop], own, swapped)


def _replace_verdict(replacement: Replacement) -> str:
    if replacement.refused:
        return "REFUSED, remote is newer"
    return "allowed, remote is newer" if replacement.remote_newer else "local is newer"


def describe(check: FeedCheck) -> list[str]:
    """Human-readable drop, swap and replace lists for one feed."""
    if check.error:
        lines = [f"{check.key}: REFUSED, cannot read the live feed: {check.error}"]
    else:
        lines = [f"{check.key}: drops {len(check.dropped)} live item(s), "
                 f"replaces {len(check.replacements)} mp3(s)"]
    for guid in check.dropped:
        verdict = "REFUSED" if guid in check.refused_drops else "allowed"
        lines.append(f"  drop {guid} ({verdict})")
    lines += [f"  swap {s.old_guid} -> {s.new_object_key}" for s in check.swapped]
    lines += [f"  replace {r.key} ({_replace_verdict(r)})" for r in check.replacements]
    return lines
