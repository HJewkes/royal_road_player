"""publish_feed.py must refuse to drop live episodes or revert newer audio.

Regression for A-66: a host with stale exports published a 183-item feed over a
201-item live one and overwrote newer mp3s. R2 is an in-memory fake throughout.
"""
import hashlib
import importlib.util
import io
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from src.config import Settings

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "publish_feed.py"
_FEED = "pfx/test-series/feed.xml"
_EXPORTED_AT = datetime(2020, 1, 1, tzinfo=timezone.utc)


def _guid(chapter: int) -> str:
    return f"test-series/book-01/chapter-{chapter:03d}.mp3"


def _feed(chapters) -> bytes:
    items = "".join(f"<item><guid>{_guid(c)}</guid></item>" for c in chapters)
    return f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code}}, "GetObject")


class FakeR2:
    def __init__(self):
        self.stored: dict[str, tuple[bytes, datetime | None]] = {}
        self.puts: list[str] = []
        self.get_error: Exception | None = None

    def list_objects_v2(self, **_kw):
        return {"Contents": [
            {"Key": key, "Size": len(body), "LastModified": modified,
             "ETag": f'"{hashlib.md5(body).hexdigest()}"'}
            for key, (body, modified) in self.stored.items()
        ]}

    def get_object(self, Bucket, Key):  # noqa: N803 — boto3 casing
        if self.get_error:
            raise self.get_error
        if Key not in self.stored:
            raise _client_error("NoSuchKey")
        return {"Body": io.BytesIO(self.stored[Key][0])}

    def put_object(self, Bucket, Key, Body, ContentType):  # noqa: N803 — boto3 casing
        self.puts.append(Key)


@pytest.fixture
def r2():
    return FakeR2()


@pytest.fixture
def publish(monkeypatch, tmp_path, r2):
    spec = importlib.util.spec_from_file_location("publish_feed_guarded", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    settings = Settings(
        exports_dir=tmp_path / "exports",
        delivery_base_url="https://example.invalid",
        delivery_path_prefix="pfx",
        delivery_collection_series=[],
        delivery_collection_aliases=[],
        r2_bucket="bucket",
        r2_endpoint_url="https://r2.invalid",
        r2_access_key_id="id",
        r2_secret_access_key="secret",
    )
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(module, "_r2_client", lambda _settings: r2)
    return lambda *argv: module.main(list(argv))


@pytest.fixture
def export(tmp_path):
    def _export(chapters, series="Test Series"):
        folder = tmp_path / "exports" / f"{series} - Book 1"
        folder.mkdir(parents=True, exist_ok=True)
        for chapter in chapters:
            mp3 = folder / f"{series} - Book 1 - Chapter {chapter}.mp3"
            mp3.write_bytes(b"local audio")
            os.utime(mp3, (_EXPORTED_AT.timestamp(),) * 2)
    return _export


def _store_mp3(r2, chapter: int, age: timedelta | None) -> str:
    """Store a differing mp3, uploaded `age` after the local export (None: undated)."""
    key = f"pfx/{_guid(chapter)}"
    r2.stored[key] = (b"remote audio", None if age is None else _EXPORTED_AT + age)
    return key


def test_stale_feed_is_refused_and_lists_every_missing_guid(publish, export, r2, capsys):
    export(range(1, 184))
    r2.stored[_FEED] = (_feed(range(1, 202)), _EXPORTED_AT)

    assert publish() == 1

    err = capsys.readouterr().err
    assert r2.puts == []
    assert [g for g in map(_guid, range(1, 202)) if g in err] == list(map(_guid, range(184, 202)))


def test_allow_drop_lets_the_named_guids_through(publish, export, r2):
    export([1])
    r2.stored[_FEED] = (_feed([1, 2, 3, 4]), _EXPORTED_AT)

    assert publish("--allow-drop", f"{_guid(2)},{_guid(3)}", "--allow-drop", _guid(4)) == 0

    assert _FEED in r2.puts


def test_allow_drop_still_refuses_an_unnamed_guid(publish, export, r2, capsys):
    export([1])
    r2.stored[_FEED] = (_feed([1, 2, 3]), _EXPORTED_AT)

    assert publish("--allow-drop", _guid(2)) == 1

    err = capsys.readouterr().err
    assert r2.puts == []
    assert f"drop {_guid(2)} (allowed)" in err
    assert f"drop {_guid(3)} (REFUSED)" in err


def test_feed_absent_from_r2_is_published(publish, export, r2):
    export([1])

    assert publish() == 0

    assert r2.puts == [f"pfx/{_guid(1)}", _FEED]


@pytest.mark.parametrize("error", [
    _client_error("AccessDenied"), _client_error("NoSuchBucket"), TimeoutError("timed out"),
])
def test_live_feed_fetch_error_refuses(publish, export, r2, error):
    export([1])
    r2.get_error = error

    assert publish() == 1

    assert r2.puts == []


@pytest.mark.parametrize("body", [
    b"", b"<rss><channel>", b"<html/>", b"<rss><channel><item/></channel></rss>",
])
def test_unreadable_live_feed_refuses(publish, export, r2, body):
    export([1])
    r2.stored[_FEED] = (body, _EXPORTED_AT)

    assert publish() == 1

    assert r2.puts == []


def test_object_listing_failure_refuses(publish, export, r2, monkeypatch):
    def fail(**_kw):
        raise TimeoutError("timed out")

    export([1])
    monkeypatch.setattr(r2, "list_objects_v2", fail)

    assert publish() == 1

    assert r2.puts == []


def test_one_stale_feed_blocks_the_whole_run(publish, export, r2):
    export([1])
    export([1], series="Other Series")
    r2.stored[_FEED] = (_feed([1, 2]), _EXPORTED_AT)

    assert publish() == 1

    assert r2.puts == []


@pytest.mark.parametrize("age", [timedelta(days=1), None])
def test_replacing_a_newer_or_undated_remote_mp3_is_refused(publish, export, r2, capsys, age):
    export([1])
    key = _store_mp3(r2, 1, age)

    assert publish() == 1

    assert r2.puts == []
    assert f"replace {key} (REFUSED" in capsys.readouterr().err


def test_replacing_an_older_remote_mp3_is_published(publish, export, r2):
    export([1])
    key = _store_mp3(r2, 1, -timedelta(days=1))

    assert publish() == 0

    assert r2.puts == [key, _FEED]


def test_allow_replace_covers_only_the_named_keys(publish, export, r2):
    export([1, 2])
    first, second = (_store_mp3(r2, c, timedelta(days=1)) for c in (1, 2))

    assert publish("--allow-replace", first) == 1
    assert r2.puts == []

    assert publish("--allow-replace", f"{first},{second}") == 0
    assert sorted(r2.puts) == [first, second, _FEED]


def test_dry_run_prints_drops_and_replacements_and_uploads_nothing(publish, export, r2, capsys):
    export([1])
    key = _store_mp3(r2, 1, timedelta(days=1))
    r2.stored[_FEED] = (_feed([1, 2]), _EXPORTED_AT)

    assert publish("--dry-run") == 1

    out = capsys.readouterr().out
    assert r2.puts == []
    assert f"{_FEED}: drops 1 live item(s), replaces 1 mp3(s)" in out
    assert f"drop {_guid(2)} (REFUSED)" in out
    assert f"replace {key} (REFUSED" in out


def test_dry_run_with_every_exception_named_exits_zero_and_uploads_nothing(publish, export, r2):
    export([1])
    key = _store_mp3(r2, 1, timedelta(days=1))
    r2.stored[_FEED] = (_feed([1, 2]), _EXPORTED_AT)

    assert publish("--dry-run", "--allow-drop", _guid(2), "--allow-replace", key) == 0

    assert r2.puts == []
