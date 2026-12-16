"""Re-rendered chapters publish under a new key and GUID, named by --replace (A-67).

The earlier object stays in the bucket as an archive copy, so nothing here may
overwrite or delete it. R2 is an in-memory fake throughout.
"""
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from src.delivery.feed import build_feed, discover_episodes
from tests.test_publish_guard import (  # noqa: F401 — r2 and publish are fixtures
    _FEED,
    _feed,
    _guid,
    publish,
    r2,
)

_OLD_EXPORT = datetime(2020, 1, 1, tzinfo=timezone.utc)


def _key(chapter: int, revision: int = 2) -> str:
    return f"test-series/book-01/chapter-{chapter:03d}-r{revision}.mp3"


def _entry(number: int, **changes) -> dict:
    return {
        "series": "Test Series", "book": 1, "chapter": number,
        "old_guid": _guid(number), "new_object_key": _key(number), **changes,
    }


@pytest.fixture
def export(tmp_path):
    def _export(*names: str) -> None:
        folder = tmp_path / "exports" / "Test Series - Book 1"
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            mp3 = folder / f"Test Series - Book 1 - Chapter {name}.mp3"
            mp3.write_bytes(f"audio {name}".encode())
            os.utime(mp3, (_OLD_EXPORT.timestamp(),) * 2)
    return _export


@pytest.fixture
def manifest(tmp_path):
    def _manifest(content) -> str:
        path = tmp_path / "manifest.json"
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return str(path)
    return _manifest


@pytest.fixture
def live(r2):  # noqa: F811
    """Chapters 1-3 are live, each stored with the same bytes its unversioned export has."""
    r2.stored[_FEED] = (_feed([1, 2, 3]), _OLD_EXPORT)
    for chapter in (1, 2, 3):
        body = f"audio {chapter}".encode()
        r2.stored[f"pfx/{_guid(chapter)}"] = (body, _OLD_EXPORT + timedelta(days=1))
    return r2


def _episodes(tmp_path):
    return discover_episodes(tmp_path / "exports")["test-series"]


def test_unversioned_exports_keep_their_keys_and_feed_bytes(export, tmp_path):
    export("1")

    xml = build_feed("Test Series", _episodes(tmp_path), "https://example.invalid")

    version = _episodes(tmp_path)[0].version
    assert xml.split("<lastBuildDate>")[1] == (
        "Wed, 01 Jan 2020 00:00:00 +0000</lastBuildDate>\n"
        "    <item>\n"
        "      <title>Book 1, Chapter 1</title>\n"
        '      <guid isPermaLink="false">test-series/book-01/chapter-001.mp3</guid>\n'
        "      <pubDate>Wed, 01 Jan 2020 00:00:00 +0000</pubDate>\n"
        '      <enclosure url="https://example.invalid/test-series/book-01/chapter-001.mp3'
        f'?v={version}" length="7" type="audio/mpeg"/>\n'
        "      <itunes:title>Book 1, Chapter 1</itunes:title>\n"
        "      <itunes:season>1</itunes:season>\n"
        "      <itunes:episode>1</itunes:episode>\n"
        "      <itunes:order>1</itunes:order>\n"
        "    </item>\n"
        "  </channel>\n"
        "</rss>\n"
    )


def test_highest_revision_takes_the_chapters_place_under_a_new_guid(export, tmp_path):
    export("1", "2", "2 r2", "2 r10", "3")

    episodes = _episodes(tmp_path)

    expected = [_guid(1), _key(2, 10), _guid(3)]
    assert [ep.object_key for ep in episodes] == expected
    assert [ep.guid for ep in episodes] == expected
    assert episodes[1].title == "Book 1, Chapter 2"


@pytest.mark.parametrize("name", ["2 r0", "2 r1", "2 r02", "2 draft"])
def test_unrecognised_suffixes_are_not_episodes(export, tmp_path, name):
    export("1", name)

    assert [ep.object_key for ep in _episodes(tmp_path)] == [_guid(1)]


def test_replace_publishes_the_new_key_and_leaves_the_old_object_alone(
    publish, export, live, manifest  # noqa: F811
):
    export("1", "2", "2 r2", "3")

    assert publish("--replace", manifest([_entry(2)])) == 0

    assert live.puts == [f"pfx/{_key(2)}", _FEED]


def test_versioned_export_without_a_manifest_is_refused(publish, export, live, capsys):  # noqa: F811
    export("1", "2", "2 r2", "3")

    assert publish() == 1

    assert live.puts == []
    assert f"drop {_guid(2)} (REFUSED)" in capsys.readouterr().err


@pytest.mark.parametrize("local", [("1", "3"), ("1", "2", "3")])
def test_entry_whose_new_item_is_missing_is_refused(
    publish, export, live, manifest, capsys, local  # noqa: F811
):
    export(*local)

    assert publish("--replace", manifest([_entry(2)])) == 1

    assert live.puts == []
    assert f"REFUSED, --replace names {_guid(2)} -> {_key(2)}" in capsys.readouterr().err


@pytest.mark.parametrize("wrong", [{"series": "Other Series"}, {"book": 2}, {"chapter": 3}])
def test_entry_whose_new_key_belongs_to_another_chapter_is_refused(
    publish, export, live, manifest, wrong  # noqa: F811
):
    export("1", "2 r2", "3")

    assert publish("--replace", manifest([_entry(2, **wrong)])) == 1

    assert live.puts == []


def test_an_already_live_episode_cannot_stand_in_for_a_dropped_one(
    publish, export, live, manifest, capsys  # noqa: F811
):
    export("1", "2")
    entry = _entry(2, old_guid=_guid(3), new_object_key=_guid(2))

    assert publish("--replace", manifest([entry])) == 1

    assert live.puts == []
    assert f"drop {_guid(3)} (REFUSED)" in capsys.readouterr().err


def test_drop_the_manifest_does_not_list_is_still_refused(
    publish, export, live, manifest, capsys  # noqa: F811
):
    export("1", "2 r2")

    assert publish("--replace", manifest([_entry(2)])) == 1

    err = capsys.readouterr().err
    assert live.puts == []
    assert f"drop {_guid(3)} (REFUSED)" in err
    assert f"drop {_guid(2)}" not in err


def test_dry_run_prints_every_pair_and_uploads_nothing(
    publish, export, live, manifest, capsys  # noqa: F811
):
    export("1 r2", "2", "3 r2")

    assert publish("--dry-run", "--replace", manifest([_entry(1), _entry(3)])) == 0

    out = capsys.readouterr().out
    assert live.puts == []
    assert f"swap {_guid(1)} -> {_key(1)}" in out
    assert f"swap {_guid(3)} -> {_key(3)}" in out


@pytest.mark.parametrize("content", [
    "not json",
    {"series": "Test Series"},
    ["not an object"],
    [{"series": "Test Series"}],
    [_entry(2, extra="field")],
    [_entry(2, chapter="2")],
    [_entry(2, old_guid="")],
    [_entry(2), _entry(3, old_guid=_guid(2))],
    [_entry(2), _entry(3, new_object_key=_key(2))],
])
def test_unusable_manifest_stops_before_anything_is_uploaded(
    publish, export, live, manifest, content  # noqa: F811
):
    export("1", "2 r2", "3 r2")

    with pytest.raises(SystemExit) as exc:
        publish("--replace", manifest(content))

    assert exc.value.code == 2
    assert live.puts == []
